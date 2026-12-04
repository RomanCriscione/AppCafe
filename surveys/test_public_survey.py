import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Campaign, Invitation, Preference, PublicSurvey, Question, RateBucket, Submission, Survey
from .public_views import COOKIE_NAME, PUBLIC_SURVEY_SLUG, response_marker
from .sending import token_digest


TEST_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=TEST_STORAGES, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PublicSurveyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.channel = PublicSurvey.objects.select_related("survey").get(slug=PUBLIC_SURVEY_SLUG)
        cls.campaign = cls.channel.survey.campaigns.get()
        cls.questions = list(cls.channel.survey.questions.prefetch_related("options"))
        cls.root = get_user_model().objects.create_user("superuser", is_staff=True, is_superuser=True)
        cls.staff = get_user_model().objects.create_user("staff", is_staff=True)

    def setUp(self):
        self.url = reverse("public_survey")
        self.browser = Client(enforce_csrf_checks=True)

    def open_form(self, browser=None):
        browser = browser or self.browser
        return browser.get(self.url, secure=True, headers={"User-Agent": "Instagram Mobile"})

    def answers(self, response, text="Mejoraría la búsqueda."):
        data = {"flow": response.context["form"]["flow"].value()}
        for question in self.questions:
            options = [str(item.pk) for item in question.options.all()]
            data[f"question_{question.pk}"] = {
                Question.Kind.SINGLE: options[0] if options else "",
                Question.Kind.MULTIPLE: options[:2], Question.Kind.TEXT: text,
            }[question.kind]
        return data

    def submit(self, data, browser=None, *, csrf=True):
        browser = browser or self.browser
        headers = {"Origin": "https://testserver"}
        if csrf:
            headers["X-CSRFToken"] = browser.cookies["csrftoken"].value
        return browser.post(self.url, data, secure=True, headers=headers)

    def test_initial_public_form_uses_five_questions_and_no_account_or_shared_data(self):
        page = self.open_form()
        self.assertEqual(self.url, "/encuesta/")
        self.assertContains(page, "Ayudanos a mejorar Gota")
        self.assertContains(page, 'name="viewport"')
        self.assertContains(page, '<meta name="referrer" content="same-origin">')
        self.assertContains(page, "Podés responder sin cuenta")
        for question in self.questions:
            self.assertContains(page, question.label)
        self.assertEqual(len(self.questions), 5)
        self.assertNotContains(page, 'name="email"')
        self.assertNotContains(page, 'name="username"')
        self.assertNotIn("sessionid", self.browser.cookies)
        cookie = page.cookies[COOKIE_NAME]
        self.assertEqual(cookie["path"], self.url)
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertEqual(RateBucket.objects.count(), 0)
        data = self.answers(page)
        self.assertRedirects(self.submit(data), self.url, fetch_redirect_response=False)
        self.assertContains(self.open_form(), "Recibimos tu respuesta")
        response = Submission.objects.get()
        self.assertEqual(response.public_survey_id, self.channel.pk)
        self.assertIsNone(response.campaign_id)
        self.assertEqual(response.segment, "")
        self.assertEqual(response.answers.count(), 5)
        self.assertEqual(response.answers.get(question=self.questions[1]).options.count(), 2)
        self.assertFalse(Invitation.objects.exists())
        self.assertFalse(Preference.objects.exists())
        self.campaign.refresh_from_db()
        self.channel.survey.refresh_from_db()
        self.assertEqual(self.campaign.status, Campaign.Status.DRAFT)
        self.assertEqual(self.channel.survey.status, Survey.Status.DRAFT)
        self.assertIsNone(self.channel.survey.frozen_at)
        self.assertTrue(self.channel.survey.questions_locked)

    def test_validation_csrf_and_signed_browser_token(self):
        page = self.open_form()
        data = self.answers(page)
        self.assertEqual(self.submit(data, csrf=False).status_code, 403)
        csrf = self.browser.cookies["csrftoken"].value
        self.assertEqual(self.browser.post(self.url, data, secure=True, headers={
            "Origin": "https://unrelated.example.test", "X-CSRFToken": csrf,
        }).status_code, 403)
        self.assertEqual(self.submit({**data, "flow": "a" * 32}).status_code, 409)
        self.assertEqual(self.browser.put(self.url, secure=True, headers={
            "Origin": "https://testserver", "X-CSRFToken": csrf,
        }).status_code, 405)
        key = f"question_{self.questions[0].pk}"
        foreign = str(self.questions[1].options.first().pk)
        invalid = self.submit({**data, key: foreign})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(key, invalid.context["form"].errors)
        self.assertEqual(self.submit({**data, key: ""}).status_code, 400)
        self.assertFalse(Submission.objects.exists())
        self.assertFalse(RateBucket.objects.filter(pk=response_marker(self.channel.pk, data["flow"])).exists())
        signed_cookie = self.browser.cookies[COOKIE_NAME].value
        self.browser.cookies[COOKIE_NAME] = signed_cookie + "forged"
        self.assertEqual(self.submit(data).status_code, 409)
        self.browser.cookies[COOKIE_NAME] = signed_cookie
        self.assertEqual(self.submit(data).status_code, 302)

    def test_retries_are_idempotent_and_distinct_browsers_are_allowed(self):
        data = self.answers(self.open_form())
        for _ in range(2):
            self.assertEqual(self.submit(data).status_code, 302)
        self.assertEqual(Submission.objects.count(), 1)
        other = Client(enforce_csrf_checks=True)
        self.assertEqual(self.submit(self.answers(self.open_form(other), text=""), other).status_code, 302)
        self.assertEqual(Submission.objects.count(), 2)
        self.assertEqual(Submission.objects.filter(answers__question=self.questions[4]).count(), 1)

    def test_network_limit_uses_short_lived_counters_and_never_stores_raw_data(self):
        data = self.answers(self.open_form())
        with patch("surveys.public_views.PUBLIC_POST_LIMIT", 1):
            self.assertEqual(self.submit({**data, "flow": ""}).status_code, 409)
            rejection = self.submit(data)
        self.assertEqual(rejection.status_code, 429)
        self.assertEqual(rejection["Retry-After"], "60")
        bucket = RateBucket.objects.get()
        self.assertEqual(len(bucket.pk), 64)
        self.assertNotIn("127.0.0.1", bucket.pk)
        self.assertNotIn(data["flow"], bucket.pk)
        self.assertLessEqual(bucket.expires_at, timezone.now() + timedelta(minutes=2))
        self.assertFalse(Submission.objects.exists())

    def test_admin_can_close_while_a_form_is_open(self):
        data = self.answers(self.open_form())
        panel = reverse("admin:surveys_publicsurvey_change", args=[self.channel.pk])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(panel).status_code, 403)
        self.assertEqual(self.client.post(panel, {"_save": "Guardar"}).status_code, 403)
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(panel, {"_save": "Guardar"}).status_code, 302)
        self.assertContains(self.open_form(), "La encuesta está cerrada", status_code=410)
        self.assertEqual(self.submit(data).status_code, 410)
        self.assertFalse(Submission.objects.exists())
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, Campaign.Status.DRAFT)

    def test_closing_public_channel_does_not_close_email_invitation(self):
        PublicSurvey.objects.filter(pk=self.channel.pk).update(is_open=False)
        Survey.objects.filter(pk=self.channel.survey_id).update(status=Survey.Status.ACTIVE)
        token = secrets.token_urlsafe(32)
        invitation = Invitation.objects.create(
            campaign=self.campaign, user=self.staff, segment=Submission.Segment.UNOBSERVED,
            status=Invitation.Status.ACCEPTED, token_digest=token_digest(token),
            expires_at=timezone.now() + timedelta(days=1),
        )
        self.assertRedirects(self.client.post(reverse("surveys:entry"), {"token": token}), reverse("surveys:respond"))
        email_form = self.client.get(reverse("surveys:respond"))
        self.assertContains(email_form, "enlace individual")
        self.assertEqual(email_form["Referrer-Policy"], "same-origin")
        self.assertRedirects(self.client.post(reverse("surveys:respond"), self.answers(email_form)),
                             reverse("surveys:thanks"))
        invitation.refresh_from_db()
        self.assertEqual(invitation.submission.campaign_id, self.campaign.pk)
        self.assertIsNone(invitation.submission.public_survey_id)

    def test_statistics_separate_channels_and_respect_period(self):
        public_data = self.answers(self.open_form(), text="<script>alert(1)</script>")
        self.assertEqual(self.submit(public_data).status_code, 302)
        mail = Submission.objects.create(campaign=self.campaign, segment=Submission.Segment.ACTIVE)
        old = Submission.objects.create(public_survey=self.channel)
        Submission.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))
        self.client.force_login(self.root)
        today = timezone.localdate().isoformat()
        stats = self.client.get(reverse("gota_stats:dashboard"), {"desde": today, "hasta": today})
        self.assertEqual(stats.context["survey_totals"], {"public": 1, "email": 1})
        self.assertContains(stats, "Invitación por correo")
        self.assertContains(stats, "Enlace público")
        results = self.client.get(reverse("admin:surveys_publicsurvey_change", args=[self.channel.pk]))
        self.assertEqual(results.context["public_total"], 2)
        self.assertEqual(results.context["public_questions"][0][1], 1)
        self.assertContains(results, "&lt;script&gt;alert(1)&lt;/script&gt;")
        email_results = self.client.get(reverse("admin:surveys_console", args=[self.campaign.pk]))
        self.assertEqual(email_results.context["totals"]["Respuestas recibidas"], 1)
        self.assertFalse(mail.answers.exists())

    def test_database_prevents_ambiguous_or_unattributed_submissions(self):
        for fields in ({}, {"public_survey": self.channel, "campaign": self.campaign},
                       {"public_survey": self.channel, "segment": Submission.Segment.ACTIVE}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Submission.objects.create(**fields)


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos de fila de PostgreSQL.")
@override_settings(STORAGES=TEST_STORAGES)
class ConcurrentPublicSurveyTests(TransactionTestCase):
    def test_two_posts_from_the_same_browser_create_one_response(self):
        survey = Survey.objects.create(title="Prueba pública")
        Question.objects.bulk_create([
            Question(survey=survey, position=position, kind=Question.Kind.TEXT, label=f"Idea {position}", required=False)
            for position in range(1, 6)
        ])
        PublicSurvey.objects.update_or_create(slug=PUBLIC_SURVEY_SLUG, defaults={"survey": survey, "is_open": True})
        url = reverse("public_survey")
        first = Client()
        flow = first.get(url, secure=True).context["form"]["flow"].value()
        second = Client()
        second.cookies = first.cookies.copy()
        barrier = Barrier(2)

        def submit(browser):
            close_old_connections()
            try:
                barrier.wait(timeout=8)
                return browser.post(url, {"flow": flow}, secure=True).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(submit, (first, second))), [302, 302])
        self.assertEqual(Submission.objects.count(), 1)
