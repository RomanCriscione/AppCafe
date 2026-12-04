import smtplib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from runpy import run_path
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from allauth.account.models import EmailAddress
from django.db import close_old_connections, connection, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import smtp_dispatch
from .admin_delivery import SMTP_BACKEND, admin_delivery_config, process_admin_invitation, send_bounded
from .manual import create_manual_batch
from .models import Campaign, DeliveryAttempt, Invitation, Preference, SendingBudget, Survey
from .sending import CLAIM_LIFETIME, invitation_version, send_message
from .test_manual import account, active_campaign


def post_invitation(client, batch, invitation, version=None):
    url = reverse("admin:surveys_manual_send", args=(batch.pk, invitation.pk))
    return client.post(url, {"version": invitation_version(invitation) if version is None else version})


def create_campaign(actor, *recipients, name="Campaña manual de prueba"):
    campaign = active_campaign(name)
    return create_manual_batch(uuid4(), actor, campaign.pk, [recipient.pk for recipient in recipients])


@override_settings(
    DEBUG=False, EMAIL_BACKEND=SMTP_BACKEND, EMAIL_HOST_USER="mock-user", EMAIL_HOST_PASSWORD="mock-password",
    SURVEYS_ADMIN_DAILY_LIMIT=20,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class AdminDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = account("actor", is_superuser=True, is_staff=True)
        cls.member = account("member")
        cls.second = account("second")
        cls.batch = create_campaign(cls.actor, cls.member, cls.second)

    def setUp(self):
        self.client.force_login(self.actor)
        self.invitation = Invitation.objects.get(user=self.member)
        self.result_url = reverse("admin:surveys_manual_batch", args=(self.batch.pk,))
        self.send_url = reverse("admin:surveys_manual_send", args=(self.batch.pk, self.invitation.pk))
        worker = patch.object(smtp_dispatch, "web_worker_timeout", 30)
        worker.start()
        self.addCleanup(worker.stop)
        transport = patch("surveys.admin_delivery.send_bounded", return_value=(DeliveryAttempt.Outcome.ACCEPTED, None))
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    def test_superuser_csrf_post_configuration_and_scope(self):
        self.assertEqual(self.client.get(self.send_url).status_code, 405)
        staff = account("staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.actor)
        self.assertEqual(post_invitation(csrf_client, self.batch, self.invitation).status_code, 403)
        self.client.force_login(self.actor)
        other = create_campaign(self.actor, self.member, name="Otra campaña")
        foreign = Invitation.objects.get(campaign_id=other.campaign_id)
        self.assertEqual(post_invitation(self.client, self.batch, foreign).status_code, 404)
        with self.settings(SURVEYS_ADMIN_DAILY_LIMIT=0):
            self.assertContains(self.client.get(self.result_url), "un timeout de 30 segundos")
            self.assertEqual(post_invitation(self.client, self.batch, self.invitation).status_code, 409)
        self.assertEqual(DeliveryAttempt.objects.count(), 0)
        self.transport.assert_not_called()

    def test_one_per_post_reload_and_replay_preserve_progress_and_history(self):
        self.assertContains(self.client.get(self.result_url), self.member.email)
        self.transport.assert_not_called()
        data = post_invitation(self.client, self.batch, self.invitation).json()
        self.assertEqual(data["result"], "processed")
        self.assertEqual(data["totals"]["Aceptados por SMTP"], 1)
        self.assertEqual(data["totals"]["Aún en cola"], 1)
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "blocked")
        self.assertContains(self.client.get(self.result_url), "Aceptada por SMTP")
        self.assertContains(self.client.get(reverse("admin:surveys_recipient_history", args=(self.member.pk,))),
                            "Aceptada por SMTP")
        self.transport.assert_called_once()
        self.assertEqual(Invitation.objects.get(user=self.second).status, Invitation.Status.PENDING)
        self.assertEqual(SendingBudget.objects.get().count, 1)
        self.assertNotIn(self.member.email, str(data))

    def test_rechecks_pauses_bajas_verification_and_budget(self):
        for model, pk, status in ((Campaign, self.batch.campaign_id, Campaign.Status.QUEUED),
                                  (Survey, self.batch.campaign.survey_id, Survey.Status.ACTIVE)):
            model.objects.filter(pk=pk).update(status="paused")
            self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "blocked")
            model.objects.filter(pk=pk).update(status=status)
        now = timezone.now()
        SendingBudget.objects.create(day=now.date(), count=20)
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "blocked")
        Preference.objects.filter(user=self.member).update(allowed=False)
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "skipped")
        EmailAddress.objects.filter(user=self.second).update(verified=False)
        second = Invitation.objects.get(user=self.second)
        self.assertEqual(post_invitation(self.client, self.batch, second).json()["result"], "skipped")
        self.assertEqual(SendingBudget.objects.get().count, 20)
        self.transport.assert_not_called()

    def test_temporary_rejection_requires_due_and_new_explicit_request(self):
        self.transport.side_effect = [(DeliveryAttempt.Outcome.TEMPORARY, 450), (DeliveryAttempt.Outcome.FAILED, 550)]
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "processed")
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, Invitation.Status.RETRY)
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "blocked")
        Invitation.objects.filter(pk=self.invitation.pk).update(available_at=timezone.now())
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation, "pending").json()["result"], "blocked")
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "processed")
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, Invitation.Status.FAILED)
        self.assertEqual(list(self.invitation.attempts.order_by("pk").values_list("smtp_code", flat=True)), [450, 550])

    def test_unknown_and_worker_interruption_are_never_retried(self):
        self.transport.return_value = DeliveryAttempt.Outcome.UNKNOWN, None
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "stop")
        self.assertEqual(post_invitation(self.client, self.batch, self.invitation).json()["result"], "blocked")
        second = Invitation.objects.get(user=self.second)
        with patch("surveys.admin_delivery.send_bounded", side_effect=SystemExit), self.assertRaises(SystemExit):
            process_admin_invitation(self.batch, second.pk, "pending", 20)
        second.refresh_from_db()
        attempt = second.attempts.get()
        self.assertEqual((second.status, attempt.outcome), (Invitation.Status.SENDING, DeliveryAttempt.Outcome.REQUESTED))
        self.assertEqual(post_invitation(self.client, self.batch, second).json()["result"], "blocked")
        Invitation.objects.filter(pk=second.pk).update(claimed_at=timezone.now() - CLAIM_LIFETIME - timedelta(seconds=1))
        self.assertContains(self.client.get(self.result_url), "Intento interrumpido, aceptación sin confirmar")
        self.assertEqual(post_invitation(self.client, self.batch, second).json()["result"], "recovered")
        second.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual((second.status, attempt.outcome), (Invitation.Status.UNKNOWN, DeliveryAttempt.Outcome.UNKNOWN))
        self.assertEqual(post_invitation(self.client, self.batch, second).json()["result"], "blocked")
        self.transport.assert_called_once()


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos de fila de PostgreSQL.")
@override_settings(DEBUG=False, EMAIL_BACKEND=SMTP_BACKEND, EMAIL_HOST_USER="test", EMAIL_HOST_PASSWORD="test",
                   SURVEYS_ADMIN_DAILY_LIMIT=1)
class ConcurrentAdminDeliveryTests(TransactionTestCase):
    def test_request_replay_and_other_requests_while_smtp_in_flight(self):
        actor = account("operator", is_superuser=True, is_staff=True)
        first, second, third = (account(name) for name in ("first", "second", "third"))
        batch = create_campaign(actor, first, second)
        other = create_campaign(actor, third, name="Otra campaña")
        invitations = Invitation.objects.in_bulk(field_name="pk")
        by_user = {item.user_id: item for item in invitations.values()}
        left, right = Client(), Client()
        for client in (left, right):
            client.force_login(actor)
        entered, released = Event(), Event()

        def slow_transport(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            entered.set()
            if not released.wait(10):
                raise AssertionError("La solicitud concurrente quedó bloqueada por SMTP.")
            return DeliveryAttempt.Outcome.ACCEPTED, None

        def first_request():
            close_old_connections()
            try:
                return post_invitation(left, batch, by_user[first.pk]).json()["result"]
            finally:
                connection.close()

        with patch.object(smtp_dispatch, "web_worker_timeout", 30), patch(
            "surveys.admin_delivery.send_bounded", side_effect=slow_transport,
        ) as transport, ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(first_request)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(post_invitation(right, batch, by_user[first.pk]).json()["result"], "blocked")
                self.assertEqual(post_invitation(right, batch, by_user[second.pk]).json()["result"], "blocked")
                self.assertEqual(post_invitation(right, other, by_user[third.pk]).json()["result"], "blocked")
            finally:
                released.set()
            self.assertEqual(request.result(timeout=10), "processed")
            transport.assert_called_once()
        self.assertEqual(DeliveryAttempt.objects.count(), 1)
        self.assertEqual(SendingBudget.objects.get().count, 1)

    def test_database_lock_timeout_leaves_invitation_pending_and_budget_unused(self):
        actor, member = account("operator", is_superuser=True, is_staff=True), account("member")
        batch = create_campaign(actor, member)
        invitation = Invitation.objects.get(user=member)
        client = Client()
        client.force_login(actor)

        def dispatch():
            try:
                return post_invitation(client, batch, invitation).json()["result"]
            finally:
                connection.close()

        with patch.object(smtp_dispatch, "web_worker_timeout", 30), patch(
            "surveys.admin_delivery.send_bounded",
        ) as transport, ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Campaign.objects.select_for_update().get(pk=batch.campaign_id)
                self.assertEqual(pool.submit(dispatch).result(timeout=5), "busy")
            transport.assert_not_called()
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, Invitation.Status.PENDING)
        self.assertFalse(SendingBudget.objects.exists())


class AdminTransportTests(SimpleTestCase):
    @override_settings(DEBUG=False, EMAIL_BACKEND=SMTP_BACKEND, EMAIL_HOST_USER="test", EMAIL_HOST_PASSWORD="test",
                       SURVEYS_ADMIN_DAILY_LIMIT=1)
    def test_gunicorn_effective_timeout_gate(self):
        hook = run_path(str(Path(__file__).resolve().parents[1] / "gunicorn.conf.py"))["post_worker_init"]
        with patch.object(smtp_dispatch, "web_worker_timeout", None):
            self.assertEqual(admin_delivery_config()[0], 0)
            hook(SimpleNamespace(cfg=SimpleNamespace(timeout=19)))
            self.assertEqual(admin_delivery_config()[0], 0)
            hook(SimpleNamespace(cfg=SimpleNamespace(timeout=30)))
            self.assertEqual(admin_delivery_config()[0], 1)

    def test_subprocess_deadline_and_sanitized_output(self):
        values = ("asunto", "private-link#token", "person@example.test", uuid4())
        with patch("surveys.admin_delivery.subprocess.run", side_effect=subprocess.TimeoutExpired("child", 8)) as spawn:
            self.assertEqual(send_bounded(*values), (DeliveryAttempt.Outcome.UNKNOWN, None))
        self.assertEqual(spawn.call_args.kwargs["timeout"], 8)
        self.assertNotIn(values[2], spawn.call_args.args[0])
        self.assertNotIn(values[1], spawn.call_args.args[0])
        self.assertEqual(spawn.call_args.kwargs["stderr"], subprocess.DEVNULL)
        with patch("surveys.admin_delivery.subprocess.run", return_value=SimpleNamespace(stdout='["failed", 250]')):
            self.assertEqual(send_bounded(*values), (DeliveryAttempt.Outcome.UNKNOWN, None))

    def test_deadline_with_real_child_and_no_network(self):
        run = subprocess.run

        def hang(args, **kwargs):
            return run([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)

        with patch.object(smtp_dispatch, "SMTP_DEADLINE", 0.25), patch(
            "surveys.admin_delivery.subprocess.run", side_effect=hang,
        ):
            self.assertEqual(send_bounded("subject", "body", "person@example.test", uuid4()),
                             (DeliveryAttempt.Outcome.UNKNOWN, None))

    def test_smtp_error_classes_and_socket_bound(self):
        with patch("surveys.sending.get_connection") as connect, patch("surveys.sending.EmailMessage") as message:
            for exception, expected in (
                (smtplib.SMTPServerDisconnected("details"), (DeliveryAttempt.Outcome.UNKNOWN, None)),
                (TimeoutError(), (DeliveryAttempt.Outcome.UNKNOWN, None)),
                (smtplib.SMTPDataError(450, b"temporary"), (DeliveryAttempt.Outcome.TEMPORARY, 450)),
                (smtplib.SMTPAuthenticationError(535, b"permanent"), (DeliveryAttempt.Outcome.FAILED, 535)),
            ):
                message.return_value.send.side_effect = exception
                self.assertEqual(send_message("asunto", "contenido", "person@example.test", timeout=3), expected)
            connect.assert_called_with(timeout=3, fail_silently=False)
