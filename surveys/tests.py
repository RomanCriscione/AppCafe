import io
import secrets
import smtplib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlparse

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from reviews.models import Cafe, CafeWhisper

from .audience import address_key, audience_rows
from .models import (
    Answer, Campaign, DeliveryAttempt, Invitation, Option, Preference, Question, RateBucket, SendingBudget,
    Submission, Survey, TestMessage,
)
from .rate_limits import limited, purge_expired_buckets
from .sending import enqueue, prepare_campaign, process_queue, token_digest


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class SurveysTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.survey = Survey.objects.create(title="Encuesta de prueba", introduction="Cinco minutos", status=Survey.Status.ACTIVE)
        cls.campaign = Campaign.objects.create(
            survey=cls.survey, name="Campaña", subject="Una encuesta", body="¿Nos contás tu experiencia?",
            audience=Campaign.Audience.NON_OWNERS,
        )
        cls.single = Question.objects.create(survey=cls.survey, position=1, label="¿Usaste Gota?", kind="single")
        cls.multiple = Question.objects.create(survey=cls.survey, position=2, label="Planes", kind="multiple")
        cls.text = Question.objects.create(survey=cls.survey, position=3, label="Ideas", kind="text", required=False)
        cls.first = Option.objects.create(question=cls.single, position=1, label="Sí")
        cls.second = Option.objects.create(question=cls.single, position=2, label="Todavía no")
        cls.multi_one = Option.objects.create(question=cls.multiple, position=1, label="Descubrir")
        cls.multi_two = Option.objects.create(question=cls.multiple, position=2, label="Guardar")
        cls.member = cls.account("member")
        cls.root = cls.account("root", is_superuser=True, is_staff=True)
        cls.staff = cls.account("staff", is_staff=True)

    @staticmethod
    def account(name, *, email=None, allowed=True, verified=True, **fields):
        email = f"{name}@example.test" if email is None else email
        user = get_user_model().objects.create_user(name, email=email, **fields)
        if verified:
            EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
        if allowed is not None:
            Preference.objects.create(user=user, allowed=allowed, address_digest=address_key(email) if allowed else "")
        return user

    def console(self, name="surveys_console"):
        return reverse(f"admin:{name}", args=[self.campaign.pk])

    def response_data(self, client=None):
        browser = client or self.client
        return {
            "flow": browser.session["surveys_response"]["flow"],
            f"question_{self.single.pk}": str(self.first.pk),
            f"question_{self.multiple.pk}": [str(self.multi_one.pk), str(self.multi_two.pk)],
            f"question_{self.text.pk}": "=HYPERLINK(<script>) ficticio@example.test",
        }

    def open_invitation(self, *, client=None, expires=None, state=Invitation.Status.ACCEPTED):
        browser = client or self.client
        token = secrets.token_urlsafe(32)
        invite = Invitation.objects.create(
            campaign=self.campaign, user=self.member, segment=Submission.Segment.UNOBSERVED,
            status=state, address_digest=address_key(self.member.email), token_digest=token_digest(token),
            expires_at=expires or timezone.now() + timedelta(days=1),
        )
        response = browser.post(reverse("surveys:entry"), {"token": token})
        return invite, token, response

    def test_initial_drafts_and_superuser_admin_permissions(self):
        initial = Survey.objects.get(title="Ayudanos a mejorar Gota")
        self.assertEqual(initial.status, Survey.Status.DRAFT)
        self.assertEqual(list(initial.questions.values_list("kind", flat=True)), ["single", "multiple", "single", "single", "text"])
        self.assertFalse(initial.questions.get(position=5).required)
        self.assertEqual(initial.campaigns.get().audience, Campaign.Audience.NON_OWNERS)
        urls = [reverse("admin:surveys_survey_changelist"), reverse("admin:surveys_question_add"),
                self.console(), self.console("surveys_results_csv"), self.console("surveys_operate")]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(self.console("surveys_operate"), {"action": "queue"}).status_code, 403)
        self.client.force_login(self.root)
        self.assertContains(self.client.get(self.console()), "destinatarios elegibles")
        self.assertEqual(self.client.get(self.console("surveys_operate")).status_code, 405)
        self.assertEqual(self.client.get(self.console("surveys_results_csv")).status_code, 200)

    def test_admin_can_create_edit_and_launch_only_after_activation(self):
        self.client.force_login(self.root)
        data = {
            "title": "Creada desde Admin", "introduction": "Texto inicial", "status": Survey.Status.DRAFT,
            "questions-TOTAL_FORMS": "1", "questions-INITIAL_FORMS": "0", "questions-MIN_NUM_FORMS": "0",
            "questions-MAX_NUM_FORMS": "1000", "questions-0-position": "1", "questions-0-label": "Pregunta nueva",
            "questions-0-kind": Question.Kind.TEXT, "questions-0-required": "on",
        }
        self.assertEqual(self.client.post(reverse("admin:surveys_survey_add"), data).status_code, 302)
        created = Survey.objects.get(title=data["title"])
        question = created.questions.get()
        data.update(title="Revisada", status=Survey.Status.ACTIVE)
        data["questions-INITIAL_FORMS"] = "1"
        data["questions-0-id"] = str(question.pk)
        self.assertEqual(self.client.post(reverse("admin:surveys_survey_change", args=[created.pk]), data).status_code, 302)
        created.refresh_from_db()
        self.assertEqual((created.title, created.status), ("Revisada", Survey.Status.ACTIVE))
        self.survey.status = Survey.Status.PAUSED
        self.survey.save()
        self.assertFalse(enqueue(self.campaign.pk, timezone.now()))
        self.survey.status = Survey.Status.ACTIVE
        self.survey.save()
        self.assertEqual(self.client.post(self.console("surveys_operate"), {"action": "queue"}).status_code, 302)
        self.survey.refresh_from_db()
        self.assertIsNotNone(self.survey.frozen_at)
        self.assertEqual(self.client.post(reverse("admin:surveys_question_change", args=[self.single.pk]), {}).status_code, 403)

    def test_audience_uses_consent_verified_email_dates_and_observed_actions(self):
        active = self.account("active")
        owner = self.account("owner", is_owner=True)
        self.account("optedout", allowed=False)
        self.account("nochoice", allowed=None)
        self.account("unverified", verified=False)
        self.account("bad", email="not-an-email", verified=False)
        self.account("inactive-account", is_active=False)
        cafe = Cafe.objects.create(name="Cafetería sintética", location="CABA")
        CafeWhisper.objects.create(user=active, cafe=cafe, text="Una acción comprobable")
        now = timezone.now()
        self.assertEqual({pk for pk, _, _ in audience_rows(self.campaign, now)}, {active.pk, self.member.pk})
        self.campaign.activity = Campaign.Activity.ACTIVE
        self.assertEqual([pk for pk, _, _ in audience_rows(self.campaign, now)], [active.pk])
        self.campaign.activity = Campaign.Activity.INACTIVE
        self.assertEqual([pk for pk, _, _ in audience_rows(self.campaign, now)], [self.member.pk])
        self.campaign.audience = Campaign.Audience.ALL
        self.assertEqual({pk for pk, _, _ in audience_rows(self.campaign, now)}, {owner.pk, self.member.pk})
        self.campaign.registered_to = timezone.localdate() - timedelta(days=1)
        self.assertEqual(list(audience_rows(self.campaign, now)), [])

    def test_preferences_require_explicit_opt_in_and_recheck_changed_address(self):
        url = reverse("surveys:preferences")
        candidate = self.account("candidate", allowed=None, verified=False)
        self.client.force_login(candidate)
        self.assertEqual(self.client.post(url, {"allowed": "yes"}).status_code, 400)
        EmailAddress.objects.create(user=candidate, email=candidate.email, verified=True)
        self.assertEqual(self.client.post(url, {"allowed": "yes"}).status_code, 302)
        self.assertTrue(Preference.objects.get(user=candidate).allowed)
        candidate.email = "new-address@example.test"
        candidate.save(update_fields=["email"])
        EmailAddress.objects.create(user=candidate, email=candidate.email, verified=True)
        self.assertNotIn(candidate.pk, {pk for pk, _, _ in audience_rows(self.campaign, timezone.now())})
        self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.assertFalse(Preference.objects.get(user=candidate).allowed)

    def test_tokens_answer_validation_duplicate_and_private_export(self):
        invitation, raw, response = self.open_invitation()
        self.assertRedirects(response, reverse("surveys:respond"), fetch_redirect_response=False)
        self.assertEqual(len(invitation.token_digest), 64)
        self.assertNotEqual(raw, invitation.token_digest)
        url = reverse("surveys:respond")
        form_page = self.client.get(url)
        self.assertIn("no-store", form_page["Cache-Control"])
        self.assertEqual(form_page["Referrer-Policy"], "no-referrer")
        self.assertContains(form_page, 'name="viewport"')
        self.assertContains(form_page, 'type="checkbox"')
        self.assertNotContains(form_page, raw)
        data = self.response_data()
        invalid = {**data, f"question_{self.single.pk}": str(self.multi_one.pk)}
        self.assertEqual(self.client.post(url, invalid).status_code, 200)
        self.assertEqual(Submission.objects.count(), 0)
        self.assertEqual(self.client.post(url, {**data, "flow": "otra-pestana"}).status_code, 409)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.post(url, data), "Ya recibimos tu respuesta")
        invitation.refresh_from_db()
        self.assertEqual(Submission.objects.count(), 1)
        self.assertEqual(invitation.submission.answers.get(question=self.multiple).options.count(), 2)
        self.client.force_login(self.root)
        report_page = self.client.get(self.console())
        self.assertContains(report_page, "&lt;script&gt;")
        self.assertContains(report_page, "[correo omitido]")
        self.assertNotContains(report_page, "ficticio@example.test")
        export = self.client.get(self.console("surveys_results_csv")).content.decode("utf-8-sig")
        self.assertIn("1,1,total,1", export)
        for value in ("HYPERLINK", "@example.test", raw, "unobserved", "¿Usaste Gota?"):
            self.assertNotIn(value, export)

    def test_edit_requires_permission_and_links_expire(self):
        expired, token, response = self.open_invitation(expires=timezone.now() - timedelta(seconds=1))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.post(reverse("surveys:entry"), {"token": "guess"}).status_code, 404)
        expired.expires_at = timezone.now() + timedelta(days=1)
        expired.save()
        self.survey.allow_edit = True
        self.survey.save()
        self.assertEqual(self.client.post(reverse("surveys:entry"), {"token": token}).status_code, 302)
        data = self.response_data()
        url = reverse("surveys:respond")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, {**data, f"question_{self.single.pk}": str(self.second.pk)}).status_code, 302)
        self.assertEqual(Submission.objects.count(), 1)
        self.assertEqual(Submission.objects.get().answers.get(question=self.single).options.get(), self.second)
        self.survey.status = Survey.Status.CLOSED
        self.survey.save()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_unsubscribe_requires_csrf_and_explicit_confirmation(self):
        _, token, _ = self.open_invitation(expires=timezone.now() - timedelta(days=1))
        browser = Client(enforce_csrf_checks=True)
        entry = reverse("surveys:unsubscribe")
        browser.get(entry)
        self.assertEqual(browser.post(entry, {"token": token}).status_code, 403)
        csrf = browser.cookies["csrftoken"].value
        self.assertEqual(browser.post(entry, {"token": token, "csrfmiddlewaretoken": csrf}).status_code, 302)
        url = reverse("surveys:confirm_unsubscribe")
        self.assertEqual(browser.get(url).status_code, 200)
        self.assertTrue(Preference.objects.get(user=self.member).allowed)
        self.assertEqual(browser.post(url, {"flow": browser.session["surveys_unsubscribe"]["flow"],
                                           "csrfmiddlewaretoken": csrf}).status_code, 200)
        self.assertFalse(Preference.objects.get(user=self.member).allowed)

    def test_rate_limits_request_after_threshold(self):
        now = timezone.now()
        with patch("surveys.views.timezone.now", return_value=now):
            _, token, _ = self.open_invitation()
            statuses = [self.client.post(reverse("surveys:entry"), {"token": token}).status_code for _ in range(15)]
        self.assertEqual(statuses, [302] * 14 + [429])

    def test_cleanup_preserves_live_buckets_and_survey_records(self):
        invitation, _, response = self.open_invitation()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(reverse("surveys:respond"), self.response_data()).status_code, 302)
        now = timezone.now()
        Invitation.objects.create(
            campaign=self.campaign, user=self.root, segment=Submission.Segment.UNOBSERVED,
            address_digest=address_key(self.root.email), expires_at=now - timedelta(days=1),
        )
        DeliveryAttempt.objects.create(invitation=invitation, outcome=DeliveryAttempt.Outcome.ACCEPTED)
        SendingBudget.objects.create(day=now.date(), count=3)
        TestMessage.objects.create(campaign=self.campaign, requested_by=self.root)
        RateBucket.objects.create(key="already-expired", count=10, expires_at=now - timedelta(minutes=1))
        RateBucket.objects.create(key="expires-at-cutoff", count=15, expires_at=now)
        live = list(RateBucket.objects.filter(expires_at__gt=now).order_by("pk").values())
        protected = (Survey, Campaign, Invitation, Submission, Answer, Option, Preference, DeliveryAttempt,
                     SendingBudget, TestMessage)
        before = {model: list(model.objects.order_by("pk").values()) for model in protected}
        with (
            override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST_USER="",
                              EMAIL_HOST_PASSWORD=""),
            patch("surveys.management.commands.cleanup_survey_data.timezone.now", return_value=now),
            patch("surveys.sending.send_message", side_effect=AssertionError("No debe solicitar correo")),
        ):
            call_command("cleanup_survey_data", stdout=io.StringIO())
        self.assertEqual(list(RateBucket.objects.order_by("pk").values()), live)
        self.assertEqual({model: list(model.objects.order_by("pk").values()) for model in protected}, before)

    def test_cleanup_is_bounded_and_rejects_invalid_limits(self):
        expired = timezone.now() - timedelta(minutes=1)
        RateBucket.objects.bulk_create([RateBucket(key=f"expired-{i}", expires_at=expired) for i in range(5)])
        stdout = io.StringIO()
        call_command("cleanup_survey_data", "--batch-size=2", "--max-batches=2", stdout=stdout)
        self.assertIn("eliminados: 4", stdout.getvalue())
        self.assertEqual(RateBucket.objects.count(), 1)
        for argument in ("--batch-size=0", "--batch-size=1001", "--max-batches=0", "--max-batches=51"):
            with self.assertRaises(CommandError):
                call_command("cleanup_survey_data", argument, stdout=io.StringIO())
        self.assertEqual(RateBucket.objects.count(), 1)

    def test_window_rolls_over_without_running_cleanup(self):
        start = timezone.now().replace(second=0, microsecond=0)
        with patch("surveys.rate_limits.timezone.now", return_value=start):
            self.assertFalse(limited("same-client", 1))
            self.assertTrue(limited("same-client", 1))
        with patch("surveys.rate_limits.timezone.now", return_value=start + timedelta(minutes=1)):
            self.assertFalse(limited("same-client", 1))
            self.assertTrue(limited("same-client", 1))
        self.assertEqual(RateBucket.objects.count(), 2)

    def test_admitting_new_keys_reuses_expired_slots_without_a_scheduler(self):
        start = timezone.now().replace(second=0, microsecond=0)
        with patch("surveys.rate_limits.timezone.now", return_value=start):
            for group in range(5):
                self.assertFalse(limited(f"client-{group}", 1))
        for minute in range(1, 31):
            with patch("surveys.rate_limits.timezone.now", return_value=start + timedelta(minutes=minute)):
                for group in range(5):
                    self.assertFalse(limited(f"client-{minute}-{group}", 1))
                    self.assertTrue(limited(f"client-{minute}-{group}", 1))
        self.assertEqual(RateBucket.objects.count(), 10)

    def test_schedule_pause_resume_test_and_deduplicated_sends(self):
        second = self.account("second")
        now = timezone.now()
        self.campaign.scheduled_for = now + timedelta(hours=1)
        self.campaign.save()
        self.assertTrue(enqueue(self.campaign.pk, now))
        self.assertEqual(process_queue(10, 100), 0)
        self.client.force_login(self.root)
        for _ in range(2):
            self.client.post(self.console("surveys_operate"), {"action": "test"})
        self.assertEqual(process_queue(10, 100), 1)
        self.assertEqual(mail.outbox[0].to, [self.root.email])
        self.assertNotIn("/enlace/#", mail.outbox[0].body)
        Campaign.objects.filter(pk=self.campaign.pk).update(scheduled_for=now)
        self.client.post(self.console("surveys_operate"), {"action": "pause"})
        self.assertEqual(process_queue(10, 100), 0)
        self.client.post(self.console("surveys_operate"), {"action": "resume"})
        self.assertEqual(process_queue(1, 100), 1)
        self.assertEqual(process_queue(10, 100), 1)
        self.assertEqual(process_queue(10, 100), 0)
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual({email.to[0] for email in mail.outbox[1:]}, {self.member.email, second.email})
        link = next(line.split()[-1] for line in mail.outbox[1].body.splitlines() if "/enlace/#" in line)
        parsed = urlparse(link)
        self.assertEqual((parsed.hostname, parsed.query, parsed.path), ("gogota.ar", "", reverse("surveys:entry")))
        attempt = DeliveryAttempt.objects.get(invitation__user=self.member)
        self.assertEqual(mail.outbox[1].extra_headers["Message-ID"], f"<{attempt.message_key}@gogota.ar>")
        self.assertEqual(attempt.invitation.token_digest, token_digest(parsed.fragment))
        self.assertIsNone(attempt.invitation.delivered_at)

    def test_retry_only_for_definite_temporary_error_and_daily_budget(self):
        enqueue(self.campaign.pk, timezone.now())
        with patch("django.core.mail.message.EmailMessage.send", side_effect=smtplib.SMTPDataError(451, b"private")):
            process_queue(5, 1)
        invitation = self.campaign.invitations.get()
        self.assertEqual(invitation.status, Invitation.Status.RETRY)
        self.assertIsNone(invitation.token_digest)
        self.assertEqual(invitation.attempts.get().smtp_code, 451)
        Invitation.objects.filter(pk=invitation.pk).update(available_at=timezone.now())
        self.assertEqual(process_queue(5, 1), 0)
        self.assertEqual(SendingBudget.objects.get().count, 1)
        with patch("django.core.mail.message.EmailMessage.send", side_effect=TimeoutError()):
            process_queue(5, 2)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, Invitation.Status.UNKNOWN)
        self.assertIsNotNone(invitation.token_digest)
        self.assertEqual(process_queue(5, 100), 0)
        self.assertEqual(invitation.attempts.count(), 2)

    def test_worker_rechecks_unsubscribe_and_command_defaults_to_no_mail(self):
        enqueue(self.campaign.pk, timezone.now())
        prepare_campaign(self.campaign.pk, timezone.now())
        bucket = RateBucket.objects.create(key="expired", expires_at=timezone.now() - timedelta(minutes=1))
        with patch("surveys.management.commands.process_survey_mail.process_queue") as processor:
            call_command("process_survey_mail", stdout=io.StringIO())
            processor.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)
        Preference.objects.filter(user=self.member).update(allowed=False)
        call_command("process_survey_mail", "--send", "--daily-limit=10", stdout=io.StringIO())
        self.assertEqual(self.campaign.invitations.get().status, Invitation.Status.SKIPPED)
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(RateBucket.objects.filter(pk=bucket.pk).exists())
        with self.assertRaises(CommandError):
            call_command("process_survey_mail", "--send", "--daily-limit=1000", stdout=io.StringIO())
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"):
            with self.assertRaises(CommandError):
                call_command("process_survey_mail", "--send", "--daily-limit=10", stdout=io.StringIO())

    def test_import_verified_delivery_requires_attempt_message_id(self):
        enqueue(self.campaign.pk, timezone.now())
        process_queue(5, 100)
        attempt = DeliveryAttempt.objects.get()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "deliveries.csv"
            path.write_text(f"message_id,delivered_at\n<{attempt.message_key}@gogota.ar>,{timezone.now().isoformat()}\n",
                            encoding="utf-8")
            for _ in range(2):
                call_command("reconcile_survey_deliveries", path, stdout=io.StringIO())
        self.assertIsNotNone(Invitation.objects.get(pk=attempt.invitation_id).delivered_at)


@skipUnless(connection.vendor == "postgresql", "La prueba requiere bloqueos de fila de PostgreSQL.")
class ConcurrentSurveyMailTests(TransactionTestCase):
    def test_second_worker_does_not_send_an_invitation_in_flight(self):
        survey = Survey.objects.create(title="Concurrencia", introduction="Local", status=Survey.Status.ACTIVE)
        Question.objects.create(survey=survey, position=1, label="Comentario", kind=Question.Kind.TEXT)
        campaign = Campaign.objects.create(survey=survey, name="Concurrencia", subject="Prueba", body="Prueba")
        SurveysTests.account("concurrent")
        self.assertTrue(enqueue(campaign.pk, timezone.now()))
        started = Event()
        release = Event()

        def simulated_transport(*args, **kwargs):
            started.set()
            if not release.wait(10):
                raise TimeoutError
            return DeliveryAttempt.Outcome.ACCEPTED, None

        def worker():
            close_old_connections()
            try:
                return process_queue(5, 10)
            finally:
                close_old_connections()

        with patch("surveys.sending.send_message", side_effect=simulated_transport) as sender:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(worker)
                try:
                    self.assertTrue(started.wait(10))
                    self.assertEqual(process_queue(5, 10), 0)
                finally:
                    release.set()
                self.assertEqual(pending.result(timeout=10), 1)
        self.assertEqual(sender.call_count, 1)
        self.assertEqual(campaign.invitations.get().attempts.count(), 1)


@skipUnless(connection.vendor == "postgresql", "La prueba requiere bloqueos de fila de PostgreSQL.")
class ConcurrentRateLimitTests(TransactionTestCase):
    def test_locked_expired_bucket_does_not_delay_the_command_or_admission(self):
        now = timezone.now()
        bucket = RateBucket.objects.create(key="locked", expires_at=now - timedelta(minutes=1))

        def maintain_and_admit():
            close_old_connections()
            try:
                return purge_expired_buckets(now, 1), limited("new-key", 1)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                RateBucket.objects.select_for_update().get(pk=bucket.pk)
                result = pool.submit(maintain_and_admit).result(timeout=5)
                self.assertEqual(result, (0, False))
        self.assertEqual(purge_expired_buckets(now, 1), 1)
        self.assertEqual(RateBucket.objects.count(), 1)

    def test_concurrent_admissions_charge_the_same_bucket_without_resetting_it(self):
        now = timezone.now()
        for index in range(4):
            RateBucket.objects.create(key=f"stale-{index}", expires_at=now - timedelta(minutes=1))
        barrier = Barrier(4)

        def admit():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return limited("same-key", 2)
            finally:
                connection.close()

        with patch("surveys.rate_limits.timezone.now", return_value=now), ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(lambda _: admit(), range(4))), [False, False, True, True])
        self.assertEqual(RateBucket.objects.filter(expires_at__gt=now).get().count, 2)
