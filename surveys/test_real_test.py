import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.core import mail
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin_delivery import process_admin_invitation
from .audience import address_key, audience_rows, delivery_exclusion
from .manual import create_manual_batch
from .models import Campaign, DeliveryAttempt, Invitation, Preference, SendingBudget, Submission, Survey, SurveyOptOut
from .models import TestMessage as SurveyTestMessage
from .real_test import deliver_real_test
from .sending import send_message, token_digest
from .test_manual import account, active_campaign
from .test_public_survey import TEST_STORAGES


TEST_EMAIL = "pilot@example.test"


@override_settings(STORAGES=TEST_STORAGES, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class RealSurveyTestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.campaign = Campaign.objects.get(name="Primera encuesta de Gota")
        cls.actor = account("operator", is_superuser=True, is_staff=True)

    def setUp(self):
        self.client.force_login(self.actor)
        self.url = reverse("admin:surveys_real_test", args=[self.campaign.pk])
        digest = patch("surveys.real_test.AUTHORIZED_TEST_DIGEST", hashlib.sha256(TEST_EMAIL.encode()).hexdigest())
        digest.start()
        self.addCleanup(digest.stop)
        configuration = patch("surveys.real_test.admin_delivery_config", return_value=(1, "Cupo diario de 1."))
        configuration.start()
        self.addCleanup(configuration.stop)
        console_configuration = patch("surveys.admin.admin_delivery_config", return_value=(1, "Cupo diario de 1."))
        console_configuration.start()
        self.addCleanup(console_configuration.stop)
        transport = patch("surveys.real_test.send_bounded", side_effect=self.locmem_send)
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    @staticmethod
    def locmem_send(subject, body, email, message_key, *, html):
        return send_message(subject, body, email, message_key=message_key, html=html)

    def confirm(self, url=None, **data):
        url = url or self.url
        proof = self.client.get(url).context["confirmation"]
        return self.client.post(url, {"confirmation": proof, "recipient": TEST_EMAIL, **data})

    def token(self):
        return urlsplit(re.search(r"https://gogota\.ar/encuestas/enlace/#\S+", mail.outbox[0].body)[0]).fragment

    def test_fixed_destination_and_single_confirmed_attempt_without_consent(self):
        self.campaign.body = "Café <script>alert(1)</script>"
        self.campaign.save(update_fields=["body"])
        self.assertContains(self.client.get(self.url), "Correo autorizado para la prueba")
        self.assertContains(self.client.get(self.url), "Confirmar y enviar una prueba real")
        self.assertFalse(SurveyTestMessage.objects.exists())
        self.client.post(self.url, {})
        self.assertFalse(SurveyTestMessage.objects.exists())
        self.confirm(recipient="someone-else@example.test")
        self.assertFalse(SurveyTestMessage.objects.exists())
        self.confirm()
        self.transport.assert_called_once()
        message = mail.outbox[0]
        self.assertEqual(message.to, [TEST_EMAIL])
        self.assertIn("Queremos conocer tu experiencia", message.subject)
        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("Café <script>", message.body)
        self.assertNotIn("[Enlace personal", message.body + html)
        for route in ("surveys:entry", "surveys:unsubscribe"):
            link = "https://gogota.ar" + reverse(route) + "#" + self.token()
            self.assertIn(link, html)
            self.assertIn(link, message.body)
        trial = SurveyTestMessage.objects.get(is_live=True)
        self.assertEqual((trial.token_digest, trial.outcome), (token_digest(self.token()), DeliveryAttempt.Outcome.ACCEPTED))
        self.assertEqual(SendingBudget.objects.get().count, 1)
        self.assertFalse(Invitation.objects.exists())
        self.assertEqual(Preference.objects.count(), 1)  # Only the operator's pre-existing preference.
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, Campaign.Status.DRAFT)

    def test_manual_and_test_email_have_the_same_subject_and_content(self):
        self.confirm()
        recipient = account("regular-recipient")
        Survey.objects.filter(pk=self.campaign.survey_id).update(status=Survey.Status.ACTIVE)
        batch = create_manual_batch(uuid4(), self.actor, self.campaign.pk, [recipient.pk])
        invitation = batch.selections.get().invitation
        with patch("surveys.admin_delivery.send_bounded", side_effect=self.locmem_send):
            self.assertEqual(process_admin_invitation(batch, invitation.pk, "pending", 6), "processed")
        trial, ordinary = mail.outbox

        def without_tokens(content):
            return re.sub(r"(https://gogota\.ar/encuestas/(?:enlace|baja)/#)[A-Za-z0-9_-]{43}", r"\1TOKEN", content)

        self.assertEqual(trial.subject, ordinary.subject)
        self.assertEqual(without_tokens(trial.body), without_tokens(ordinary.body))
        self.assertEqual(without_tokens(trial.alternatives[0].content), without_tokens(ordinary.alternatives[0].content))

    def test_same_links_work_without_login_and_test_response_is_separate(self):
        self.confirm()
        browser = Client(enforce_csrf_checks=True)
        entry = reverse("surveys:entry")
        browser.get(entry)
        csrf = browser.cookies["csrftoken"].value
        self.assertEqual(browser.post(entry, {"token": self.token(), "csrfmiddlewaretoken": csrf}).status_code, 302)
        response_url = reverse("surveys:respond")
        data = {"flow": browser.session["surveys_response"]["flow"], "csrfmiddlewaretoken": csrf}
        for question in self.campaign.survey.questions.exclude(kind="text"):
            data[f"question_{question.pk}"] = str(question.options.first().pk)
        self.assertContains(browser.get(response_url), "fuera de los resultados")
        self.assertEqual(browser.post(response_url, data).status_code, 302)
        submission = Submission.objects.get()
        self.assertIsNone(submission.campaign_id)
        self.assertIsNone(submission.public_survey_id)
        self.assertIsNotNone(submission.test_message_id)
        self.assertContains(browser.post(response_url, data), "Ya recibimos tu respuesta")
        SurveyTestMessage.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(browser.get(response_url).status_code, 404)

    def test_unsubscribe_requires_confirmation_and_blocks_both_send_paths(self):
        self.confirm()
        recipient = account("recipient", email=TEST_EMAIL)
        browser = Client(enforce_csrf_checks=True)
        entry = reverse("surveys:unsubscribe")
        url = reverse("surveys:confirm_unsubscribe")
        browser.get(entry)
        csrf = browser.cookies["csrftoken"].value
        data = {"token": self.token(), "csrfmiddlewaretoken": csrf}
        self.assertEqual(browser.post(entry, data).status_code, 302)
        self.assertFalse(SurveyOptOut.objects.exists())
        self.assertEqual(browser.get(url).status_code, 200)
        flow = browser.session["surveys_unsubscribe"]["flow"]
        self.assertEqual(browser.post(url, {"flow": flow}).status_code, 403)
        self.assertEqual(browser.post(url, {"flow": "wrong", "csrfmiddlewaretoken": csrf}).status_code, 409)
        self.assertEqual(browser.post(url, {"flow": flow, "csrfmiddlewaretoken": csrf}).status_code, 200)
        blocked = SurveyOptOut.objects.get(pk=address_key(TEST_EMAIL))
        self.assertTrue(blocked.blocked)
        self.assertEqual(blocked.email, TEST_EMAIL)
        self.assertIsNotNone(blocked.unsubscribed_at)
        self.assertTrue(Preference.objects.get(user=recipient).allowed)
        self.assertNotIn(recipient.pk, [row[0] for row in audience_rows(self.campaign, timezone.now())])
        self.assertEqual(delivery_exclusion(recipient, self.campaign, address_key(TEST_EMAIL)),
                         "Dirección dada de baja de encuestas")
        next_campaign = Campaign.objects.create(survey=self.campaign.survey, name="Otra", subject="Otra", body="Otra")
        new_url = reverse("admin:surveys_real_test", args=[next_campaign.pk])
        SendingBudget.objects.all().delete()
        self.assertContains(self.client.get(self.confirm(new_url).url), "dirección de prueba está dada de baja")
        self.transport.assert_called_once()

        browser.force_login(recipient)
        browser.get(reverse("surveys:preferences"))
        self.assertEqual(browser.post(reverse("surveys:preferences"), {
            "allowed": "yes", "csrfmiddlewaretoken": browser.cookies["csrftoken"].value,
        }).status_code, 302)
        blocked.refresh_from_db()
        self.assertFalse(blocked.blocked)
        self.assertIsNotNone(blocked.resubscribed_at)

    def test_restricts_admin_configuration_and_daily_budget(self):
        staff = account("staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.actor)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.actor)
        proof = csrf_client.get(self.url).context["confirmation"]
        self.assertEqual(csrf_client.post(self.url, {"confirmation": proof}).status_code, 403)
        result = self.confirm(recipient="anyone@example.test")
        self.assertContains(self.client.get(result.url), "Ingresá el correo autorizado")
        SendingBudget.objects.create(day=timezone.now().date(), count=1)
        self.confirm()
        self.transport.assert_not_called()
        self.assertFalse(SurveyTestMessage.objects.exists())

    def test_opt_out_does_not_follow_account_to_another_address(self):
        recipient = account("changing")
        original = recipient.email
        raw = "A" * 43
        Invitation.objects.create(
            campaign=self.campaign, user=recipient, segment=Submission.Segment.UNOBSERVED,
            address_digest=address_key(original), recipient_email=original,
            status=Invitation.Status.ACCEPTED, token_digest=token_digest(raw),
        )
        recipient.email = "new@example.test"
        recipient.save(update_fields=["email"])
        Preference.objects.filter(user=recipient).update(address_digest=address_key(recipient.email))
        browser = Client()
        self.assertEqual(browser.post(reverse("surveys:unsubscribe"), {"token": raw}).status_code, 302)
        flow = browser.session["surveys_unsubscribe"]["flow"]
        self.assertEqual(browser.post(reverse("surveys:confirm_unsubscribe"), {"flow": flow}).status_code, 200)
        self.assertEqual(SurveyOptOut.objects.get().email, original)
        self.assertTrue(Preference.objects.get(user=recipient).allowed)


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos de fila de PostgreSQL.")
class ConcurrentRealSurveyTest(TransactionTestCase):
    def test_two_confirmations_share_one_reservation_and_one_smtp_attempt(self):
        actor = account("operator", is_staff=True, is_superuser=True)
        campaign = active_campaign()
        barrier = Barrier(2)

        def send_trial():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return deliver_real_test(campaign.pk, actor, TEST_EMAIL)[0]
            finally:
                connection.close()

        with (
            patch("surveys.real_test.AUTHORIZED_TEST_DIGEST", hashlib.sha256(TEST_EMAIL.encode()).hexdigest()),
            patch("surveys.real_test.admin_delivery_config", return_value=(1, "Cupo diario de 1.")),
            patch("surveys.real_test.send_bounded", return_value=(DeliveryAttempt.Outcome.ACCEPTED, None)) as smtp,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            self.assertEqual(sorted(pool.map(lambda _: send_trial(), range(2))), [False, True])
        smtp.assert_called_once()
        self.assertEqual(SurveyTestMessage.objects.filter(is_live=True).count(), 1)
        self.assertEqual(SendingBudget.objects.get().count, 1)
