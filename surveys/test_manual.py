import io
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail, signing
from django.core.management import call_command
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from reviews.models import Cafe, CafeWhisper

from .audience import address_key
from .manual import create_manual_batch
from .manual_admin import CONFIRMATION_SALT
from .models import (
    Campaign, Invitation, ManualBatch, ManualSelection, Preference, Question, SendingBudget, Submission, Survey,
    TestMessage,
)
from .sending import enqueue, process_manual_batch


def account(name, *, eligible=True, verified=True, email=None, **kwargs):
    email = email or f"{name}@example.test"
    user = get_user_model().objects.create_user(name, email=email, **kwargs)
    if verified:
        EmailAddress.objects.get_or_create(email=email, verified=True, defaults={"user": user})
    if eligible:
        Preference.objects.create(user=user, allowed=True, address_digest=address_key(email))
    return user


def active_campaign(name="Campaña manual de prueba"):
    survey = Survey.objects.create(title=name, status=Survey.Status.ACTIVE)
    Question.objects.create(survey=survey, label="¿Qué podríamos mejorar?", kind=Question.Kind.TEXT, position=1)
    return Campaign.objects.create(survey=survey, name=name, subject=name, body="Invitación de prueba.")


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class ManualSurveyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.campaign = Campaign.objects.get(name="Primera encuesta de Gota")
        cls.survey = cls.campaign.survey
        cls.admin = account("operator", is_superuser=True, is_staff=True)
        cls.staff = account("staff", is_staff=True)
        cls.member = account("member", first_name="Nerea", last_name="Prueba")

    def setUp(self):
        self.recipients = reverse("admin:surveys_manual_recipients")
        self.review_url = reverse("admin:surveys_manual_review")
        self.confirm_url = reverse("admin:surveys_manual_confirm")
        self.client.force_login(self.admin)

    def activate(self):
        Survey.objects.filter(pk=self.survey.pk).update(status=Survey.Status.ACTIVE)

    def review(self, users, campaign=None):
        return self.client.post(self.review_url, {"campaign": (campaign or self.campaign).pk,
                                                  "users": [user.pk for user in users]})

    def confirm(self, review):
        return self.client.post(self.confirm_url, {"confirmation": review.context["confirmation"]})

    def test_only_superusers_can_access_and_confirmation_requires_post_and_csrf(self):
        batch = ManualBatch.objects.create(
            pk=uuid4(), campaign=self.campaign, created_by=self.admin,
        )
        urls = [self.recipients, self.review_url, self.confirm_url,
                reverse("admin:surveys_manual_batch", args=[batch.pk]),
                reverse("admin:surveys_recipient_history", args=[self.member.pk])]
        self.client.logout()
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(self.confirm_url, {}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.confirm_url).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(csrf_client.post(self.confirm_url, {}).status_code, 403)
        self.assertEqual(Invitation.objects.count(), 0)

    def test_search_nonowners_and_exact_eligibility_filters(self):
        account("owner", is_owner=True, first_name="Propietario")
        account("unchecked", verified=False)
        for term in ("NeReA", "member@EXAMPLE.test", "MEMBER", "Prueba"):
            redirect = self.client.post(self.recipients, {"q": term})
            self.assertNotIn(term, redirect.url)
            response = self.client.get(redirect.url)
            self.assertEqual([row["user"].pk for row in response.context["rows"]], [self.member.pk])
        self.client.post(self.recipients, {"q": ""})
        response = self.client.get(self.recipients, {"eligible": "yes", "campaign": self.campaign.pk})
        self.assertEqual([row["user"].pk for row in response.context["rows"]], [self.member.pk])
        response = self.client.get(self.recipients, {"eligible": "no", "campaign": self.campaign.pk})
        self.assertContains(response, "Cuenta administrativa")
        self.assertContains(response, "Correo actual sin verificar")
        self.assertNotContains(response, "owner@example.test")

    def test_confirmation_deduplicates_replays_uses_only_selected_and_leaves_drafts_dormant(self):
        review = self.review([self.member])
        self.assertContains(review, "Activá la encuesta")
        self.assertEqual(self.confirm(review).status_code, 400)
        self.activate()
        selected = [self.member, *(account(f"selected-{index}") for index in range(4))]
        account("not-selected")
        review = self.review(selected)
        self.assertContains(review, "Confirmar y encolar")
        self.assertEqual(Invitation.objects.count(), 0)
        first = self.confirm(review)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(self.confirm(review).url, first.url)
        self.assertEqual(ManualBatch.objects.count(), 1)
        self.assertEqual(list(self.campaign.invitations.order_by("user_id").values_list("user_id", flat=True)),
                         sorted(user.pk for user in selected))
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.mode, Campaign.Mode.MANUAL)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.get(first.url).context["totals"]["Aún en cola"], 5)
        repeat = self.confirm(self.review([self.member]))
        self.assertEqual(self.client.get(repeat.url).context["totals"]["Duplicados evitados"], 1)
        self.assertEqual(Invitation.objects.count(), 5)

    def test_rejects_invalid_selections_signatures_and_other_admins(self):
        self.activate()
        users = [account(f"extra-{index}") for index in range(6)]
        for ids in ([], users, [self.member, self.member]):
            self.assertEqual(self.review(ids).status_code, 400)
        self.assertEqual(self.client.post(self.confirm_url, {"confirmation": "invalid"}).status_code, 400)
        response = self.review([self.member])
        data = signing.loads(response.context["confirmation"], salt=CONFIRMATION_SALT)
        with patch("django.core.signing.time.time", return_value=timezone.now().timestamp() + 901):
            self.assertEqual(self.confirm(response).status_code, 400)
        self.client.force_login(account("other-admin", is_superuser=True, is_staff=True))
        self.assertEqual(self.confirm(response).status_code, 404)
        self.assertEqual(data["actor"], self.admin.pk)
        self.assertFalse(Invitation.objects.exists())

    def test_confirmation_and_send_recheck_consent_and_exclusions(self):
        self.activate()
        owner = account("owner", is_owner=True)
        no_consent = account("no-consent", eligible=False)
        receivable = account("receivable")
        preview = self.review([owner, self.staff, no_consent, self.member, receivable])
        Preference.objects.filter(user=self.member).update(allowed=False)
        confirmed = self.confirm(preview)
        self.assertEqual(confirmed.status_code, 302)
        result = self.client.get(confirmed.url)
        self.assertContains(result, "Cuenta de dueño de cafetería")
        self.assertContains(result, "Cuenta administrativa")
        self.assertContains(result, "Sin consentimiento")
        self.assertContains(result, "Preferencia de encuestas desactivada")
        batch = result.context["batch"]
        self.assertEqual(batch.selections.filter(invitation__isnull=False).get().user, receivable)
        Preference.objects.filter(user=receivable).update(allowed=False)
        self.assertEqual(process_manual_batch(batch.pk, 5, 10), 1)
        skipped = batch.selections.get(user=receivable)
        self.assertEqual(skipped.invitation.status, Invitation.Status.SKIPPED)
        self.assertEqual(skipped.reason, "Preferencia de encuestas desactivada")
        self.assertEqual(len(mail.outbox), 0)

    def test_confirmation_respects_campaign_activity_and_date_filters(self):
        self.activate()
        active = account("with-activity")
        cafe = Cafe.objects.create(name="Cafetería de prueba", location="CABA")
        CafeWhisper.objects.create(user=active, cafe=cafe, text="Actividad observada")
        self.campaign.activity = Campaign.Activity.ACTIVE
        self.campaign.registered_from = timezone.localdate()
        self.campaign.save()
        result = self.client.get(self.confirm(self.review([self.member, active])).url)
        self.assertContains(result, "Sin actividad observada en el período")
        self.assertEqual(result.context["batch"].selections.filter(invitation__isnull=False).get().user, active)

    def test_history_uses_logged_dates_and_all_campaigns_in_argentina(self):
        now = datetime(2026, 12, 4, 15, tzinfo=UTC)
        older = account("older")
        pending = account("pending")
        never = account("never")
        secondary = Campaign.objects.create(survey=self.survey, name="Otra campaña", subject="Otro", body="Otro")
        for user, campaign, status, accepted, delivered in (
            (self.member, secondary, Invitation.Status.ACCEPTED, now - timedelta(hours=1), None),
            (self.member, self.campaign, Invitation.Status.PENDING, None, None),
            (older, secondary, Invitation.Status.ACCEPTED, now - timedelta(days=90), now - timedelta(days=90)),
            (pending, secondary, Invitation.Status.PENDING, None, None),
        ):
            Invitation.objects.create(
                user=user, campaign=campaign, status=status, address_digest=address_key(user.email),
                segment=Submission.Segment.UNOBSERVED, accepted_at=accepted, delivered_at=delivered,
                available_at=accepted or now,
            )
        with patch("surveys.manual_admin.timezone.now", return_value=now):
            response = self.client.get(self.recipients, {"order": "newest"})
        self.assertEqual([row["user"].pk for row in response.context["rows"][:2]], [self.member.pk, older.pk])
        rows = {row["user"].pk: row for row in response.context["rows"]}
        self.assertEqual(rows[self.member.pk]["status"], "Pendiente")
        self.assertIsNone(rows[self.member.pk]["invitation"].accepted_at)
        self.assertTrue(rows[self.member.pk]["recent"])
        self.assertEqual(rows[older.pk]["status"], "Entregada")
        self.assertEqual(rows[never.pk]["status"], "Nunca")
        history = self.client.get(reverse("admin:surveys_recipient_history", args=[self.member.pk]))
        self.assertContains(history, "04/12/2026 11:00")
        self.assertContains(history, "Aceptada por SMTP")
        self.assertNotContains(history, "Entregada")
        pending_page = self.client.get(self.recipients, {"history": "pending"})
        self.assertEqual({row["user"].pk for row in pending_page.context["rows"]}, {self.member.pk, pending.pk})
        never_page = self.client.get(self.recipients, {"history": "never"})
        never_ids = {row["user"].pk for row in never_page.context["rows"]}
        self.assertTrue({never.pk, pending.pk} <= never_ids)
        self.assertNotIn(self.member.pk, never_ids)
        oldest_page = self.client.get(self.recipients, {"order": "oldest"})
        self.assertEqual(oldest_page.context["rows"][0]["user"].pk, older.pk)

    def test_shared_address_is_only_enqueued_once(self):
        self.activate()
        alias = account("shared-address")
        # A second spelling of the verified address can appear in older data.
        alias.email = self.member.email.upper()
        alias.save(update_fields=["email"])
        Preference.objects.filter(user=alias).update(address_digest=address_key(alias.email))
        EmailAddress.objects.create(user=alias, email=alias.email, verified=True)
        result = self.client.get(self.confirm(self.review([self.member, alias])).url)
        self.assertEqual(result.context["totals"]["Duplicados evitados"], 1)
        self.assertEqual(Invitation.objects.count(), 1)

    def test_directory_queries_do_not_grow_per_user(self):
        def add_invitation(user):
            Invitation.objects.create(campaign=self.campaign, user=user, address_digest=address_key(user.email),
                                      segment=Submission.Segment.UNOBSERVED)

        add_invitation(self.member)
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(self.client.get(self.recipients, {"campaign": self.campaign.pk}).status_code, 200)
        for index in range(12):
            add_invitation(account(f"listed-{index}"))
        with CaptureQueriesContext(connection) as large:
            response = self.client.get(self.recipients, {"campaign": self.campaign.pk})
            self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(len(response.context["rows"]), 13)
        self.assertEqual(len(small), len(large))

    def test_worker_runs_only_requested_batch_respects_budget_and_pause(self):
        self.activate()
        first = self.client.get(self.confirm(self.review([self.member])).url).context["batch"]
        other = account("other")
        second = self.client.get(self.confirm(self.review([other])).url).context["batch"]
        TestMessage.objects.create(campaign=self.campaign, requested_by=self.admin)
        bulk = Campaign.objects.create(survey=self.survey, name="Automática", subject="Otra", body="Otro mensaje")
        self.assertTrue(enqueue(bulk.pk, timezone.now()))
        args = ["--send", "--manual-batch", str(first.pk), "--daily-limit=1"]
        Campaign.objects.filter(pk=self.campaign.pk).update(status=Campaign.Status.PAUSED)
        call_command("process_survey_mail", *args, stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 0)
        Campaign.objects.filter(pk=self.campaign.pk).update(status=Campaign.Status.QUEUED)
        call_command("process_survey_mail", *args, stdout=io.StringIO())
        call_command("process_survey_mail", *args, stdout=io.StringIO())
        call_command("process_survey_mail", "--send", "--manual-batch", str(second.pk), "--daily-limit=1",
                     stdout=io.StringIO())
        self.assertEqual([message.to for message in mail.outbox], [[self.member.email]])
        self.assertEqual(SendingBudget.objects.get().count, 1)
        self.assertEqual(second.selections.get().invitation.status, Invitation.Status.PENDING)
        self.assertIsNone(TestMessage.objects.get().claimed_at)
        self.assertFalse(bulk.invitations.exists())
        call_command("process_survey_mail", "--send", "--test-only", "--daily-limit=3", stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIsNone(TestMessage.objects.get().claimed_at)
        call_command("process_survey_mail", "--send", "--daily-limit=3", stdout=io.StringIO())
        self.assertEqual(second.selections.get().invitation.status, Invitation.Status.PENDING)


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos de fila de PostgreSQL.")
class ConcurrentManualConfirmationTests(TransactionTestCase):
    def test_two_confirmations_cannot_enqueue_the_same_recipient(self):
        campaign = active_campaign()
        user = account("member")
        actor = account("operator", is_superuser=True, is_staff=True)
        barrier = Barrier(2)

        def submit(marker):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                batch = create_manual_batch(marker, actor, campaign.pk, [user.pk])
                return batch.selections.get().outcome
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, [uuid4(), uuid4()])), ["duplicate", "queued"])
        self.assertEqual(campaign.invitations.count(), 1)
