import hashlib
import secrets
import smtplib
from datetime import timedelta
from itertools import islice

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives, get_connection
from django.db import transaction
from django.template.loader import render_to_string
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from .audience import active_opt_outs, audience_rows, delivery_exclusion
from .models import Campaign, DeliveryAttempt, Invitation, ManualBatch, ManualSelection, SendingBudget, Survey, TestMessage

PUBLIC_ORIGIN = "https://gogota.ar"
MAX_ATTEMPTS = 3
CLAIM_LIFETIME = timedelta(minutes=15)


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def message_preview(campaign, token=None, *, origin=PUBLIC_ORIGIN):
    if token is None:
        links = ("[Enlace personal para responder]", "[Enlace personal para dejar de recibir invitaciones]")
    else:
        links = tuple(f"{origin}{reverse(route)}#{token}" for route in ("surveys:entry", "surveys:unsubscribe"))
    return (
        f"{campaign.body.strip()}\n\nResponder la encuesta: {links[0]}\n"
        f"Dejar de recibir invitaciones a encuestas: {links[1]}\n"
        f"Política de privacidad: {origin}{reverse('privacy_policy')}\n\nEquipo de Gota"
    )


def survey_subject(campaign):
    return ("Gota ☕ Queremos conocer tu experiencia" if campaign.subject == "Ayudanos a mejorar Gota"
            else campaign.subject)


def survey_email(campaign, token):
    links = {name: f"{PUBLIC_ORIGIN}{reverse(route)}#{token}" for name, route in (
        ("response_url", "surveys:entry"), ("unsubscribe_url", "surveys:unsubscribe"),
    )}
    context = {**links, "message": campaign.body.strip(), "privacy_url": PUBLIC_ORIGIN + reverse("privacy_policy")}
    return (survey_subject(campaign), render_to_string("surveys/mail/invitation.txt", context),
            render_to_string("surveys/mail/invitation.html", context))


def freeze_survey(survey, now):
    questions = list(survey.questions.prefetch_related("options"))
    if not questions or any(question.kind != "text" and len(question.options.all()) < 2 for question in questions):
        return False
    if not survey.frozen_at:
        survey.frozen_at = now
        survey.save(update_fields=["frozen_at"])
    return True


def enqueue(campaign_id, now):
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
        survey = Survey.objects.select_for_update().get(pk=campaign.survey_id)
        if campaign.status != Campaign.Status.DRAFT or survey.status != Survey.Status.ACTIVE:
            return False
        if not freeze_survey(survey, now):
            return False
        campaign.scheduled_for = campaign.scheduled_for or now
        campaign.status = Campaign.Status.QUEUED
        campaign.save(update_fields=["scheduled_for", "status"])
        return True


def prepare_campaign(campaign_id, now):
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
        if (
            campaign.status != Campaign.Status.QUEUED or campaign.survey.status != Survey.Status.ACTIVE
            or campaign.mode != Campaign.Mode.BULK or campaign.scheduled_for > now or campaign.audience_ready_at
        ):
            return
        rows = audience_rows(campaign, now)
        while batch := list(islice(rows, 500)):
            Invitation.objects.bulk_create([
                Invitation(campaign=campaign, user_id=user_id, address_digest=digest, segment=segment,
                           available_at=now)
                for user_id, digest, segment in batch
            ])
        campaign.started_at = campaign.audience_ready_at = now
        campaign.save(update_fields=["started_at", "audience_ready_at"])


def reserve_budget(now, daily_limit):
    # Reserve before crossing the SMTP boundary. Count failures and tests too.
    budget, _ = SendingBudget.objects.select_for_update().get_or_create(day=now.date())
    if budget.count >= daily_limit:
        return False
    budget.count += 1
    budget.save(update_fields=["count"])
    return True


def send_message(subject, body, email, *, message_key=None, timeout=15, html=None):
    if html is not None and active_opt_outs(email).exists():
        return DeliveryAttempt.Outcome.FAILED, None
    try:
        connection = get_connection(timeout=timeout, fail_silently=False)
        headers = {"Message-ID": f"<{message_key}@gogota.ar>"} if message_key else None
        message_class = EmailMessage if html is None else EmailMultiAlternatives
        message = message_class(subject, body, settings.DEFAULT_FROM_EMAIL, [email.strip()],
                                connection=connection, headers=headers)
        if html is not None:
            message.attach_alternative(html, "text/html")
        sent = message.send(fail_silently=False)
    except smtplib.SMTPRecipientsRefused as exc:
        code = next(iter(exc.recipients.values()))[0] if exc.recipients else None
    except (
        smtplib.SMTPDataError, smtplib.SMTPSenderRefused, smtplib.SMTPConnectError,
        smtplib.SMTPAuthenticationError, smtplib.SMTPHeloError,
    ) as exc:
        code = exc.smtp_code
    except Exception:
        # A dropped connection can mean the provider already took the message.
        # Never store exception bodies, recipient addresses or raw tokens.
        return DeliveryAttempt.Outcome.UNKNOWN, None
    else:
        return (DeliveryAttempt.Outcome.ACCEPTED if sent else DeliveryAttempt.Outcome.UNKNOWN), None
    if isinstance(code, int) and 400 <= code < 500:
        return DeliveryAttempt.Outcome.TEMPORARY, code
    if isinstance(code, int) and 500 <= code < 600:
        return DeliveryAttempt.Outcome.FAILED, code
    return DeliveryAttempt.Outcome.UNKNOWN, None


def claim_invitation(campaign_id, now, daily_limit, *, manual_batch=None, target=None):
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
        survey = Survey.objects.select_for_update().get(pk=campaign.survey_id) if target is not None else campaign.survey
        if (
            campaign.status != Campaign.Status.QUEUED or survey.status != Survey.Status.ACTIVE
            or not campaign.audience_ready_at or campaign.scheduled_for > now
            or (campaign.mode == Campaign.Mode.MANUAL) != (manual_batch is not None)
        ):
            return None
        available = campaign.invitations.filter(status__in=(Invitation.Status.PENDING, Invitation.Status.RETRY))
        due = available.filter(available_at__lte=now)
        if manual_batch is not None:
            due = due.filter(manual_selection__batch_id=manual_batch)
        if target is not None:
            invitation_id, version = target
            due = due.filter(pk=invitation_id)
            if campaign.invitations.filter(
                manual_selection__batch_id=manual_batch, status=Invitation.Status.SENDING,
            ).exists():
                return None
        invitation = due.select_related("user").order_by("available_at", "pk").first()
        if target is not None and (invitation is None or invitation_version(invitation) != version):
            return None
        if invitation is None:
            if not campaign.invitations.filter(Q(status=Invitation.Status.SENDING) | Q(pk__in=available)).exists():
                campaign.status = Campaign.Status.FINISHED
                campaign.save(update_fields=["status"])
            return None
        if reason := delivery_exclusion(invitation.user, campaign, invitation.address_digest):
            invitation.status = Invitation.Status.SKIPPED
            invitation.save(update_fields=["status"])
            if manual_batch is not None:
                ManualSelection.objects.filter(invitation=invitation).update(reason=reason)
            return ()
        if not reserve_budget(now, daily_limit):
            return None
        token = secrets.token_urlsafe(32)
        invitation.token_digest = token_digest(token)
        invitation.expires_at = now + timedelta(days=campaign.expires_days)
        invitation.claimed_at = now
        invitation.status = Invitation.Status.SENDING
        invitation.recipient_email = invitation.user.email.strip()
        invitation.save(update_fields=["token_digest", "expires_at", "claimed_at", "status", "recipient_email"])
        attempt = DeliveryAttempt.objects.create(invitation=invitation, requested_at=now)
        return invitation, attempt, token


def invitation_version(invitation):
    return invitation.claimed_at.isoformat() if invitation.claimed_at else "pending"


def finish_attempt(invitation, attempt, outcome, code, now):
    with transaction.atomic():
        current = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if current.status != Invitation.Status.SENDING or current.claimed_at != invitation.claimed_at:
            return
        attempt.outcome, attempt.smtp_code = outcome, code
        attempt.save(update_fields=["outcome", "smtp_code"])
        if outcome == DeliveryAttempt.Outcome.ACCEPTED:
            current.status, current.accepted_at = Invitation.Status.ACCEPTED, now
        elif outcome == DeliveryAttempt.Outcome.UNKNOWN:
            current.status = Invitation.Status.UNKNOWN
        else:
            current.token_digest = None
            attempts = current.attempts.count()
            if outcome == DeliveryAttempt.Outcome.TEMPORARY and attempts < MAX_ATTEMPTS:
                current.status = Invitation.Status.RETRY
                current.available_at = now + timedelta(minutes=15 * 2 ** (attempts - 1))
            else:
                current.status = Invitation.Status.FAILED
        current.save(update_fields=["status", "accepted_at", "token_digest", "available_at"])


def recover_stale(now, *, manual_batch=None):
    recover_stale_invitations(now, manual_batch=manual_batch)
    if manual_batch is None:
        TestMessage.objects.filter(
            outcome=DeliveryAttempt.Outcome.REQUESTED, claimed_at__lt=now - CLAIM_LIFETIME,
        ).update(outcome=DeliveryAttempt.Outcome.UNKNOWN)


def recover_stale_invitations(now, *, manual_batch):
    with transaction.atomic():
        stale = Invitation.objects.filter(status=Invitation.Status.SENDING, claimed_at__lt=now - CLAIM_LIFETIME)
        if manual_batch is None:
            stale = stale.filter(campaign__mode=Campaign.Mode.BULK)
        else:
            stale = stale.filter(manual_selection__batch_id=manual_batch)
        ids = list(stale.select_for_update(of=("self",)).values_list("pk", flat=True))
        Invitation.objects.filter(pk__in=ids).update(status=Invitation.Status.UNKNOWN)
        DeliveryAttempt.objects.filter(invitation_id__in=ids, outcome=DeliveryAttempt.Outcome.REQUESTED).update(
            outcome=DeliveryAttempt.Outcome.UNKNOWN,
        )
        return ids


def process_queue(batch_size, daily_limit):
    now = timezone.now()
    recover_stale(now)
    campaigns = Campaign.objects.filter(
        status=Campaign.Status.QUEUED, mode=Campaign.Mode.BULK, scheduled_for__lte=now,
        survey__status=Survey.Status.ACTIVE,
    ).order_by("scheduled_for", "pk").values_list("pk", flat=True)
    used = 0
    for campaign_id in list(campaigns[:batch_size]):
        if used >= batch_size:
            break
        prepare_campaign(campaign_id, timezone.now())
        count, interrupted = process_campaign(campaign_id, batch_size - used, daily_limit)
        used += count
        if interrupted:
            break
    return used


def process_campaign(campaign_id, batch_size, daily_limit, *, manual_batch=None):
    used = 0
    while used < batch_size:
        claim = claim_invitation(campaign_id, timezone.now(), daily_limit, manual_batch=manual_batch)
        if claim is None:
            break
        used += 1
        if not claim:
            continue
        invitation, attempt, token = claim
        subject, body, html = survey_email(invitation.campaign, token)
        outcome, code = send_message(
            subject, body, invitation.recipient_email, message_key=attempt.message_key, html=html,
        )
        finish_attempt(invitation, attempt, outcome, code, timezone.now())
        if outcome == DeliveryAttempt.Outcome.UNKNOWN or code in {530, 534, 535}:
            return used, True
    return used, False


def process_manual_batch(batch_id, batch_size, daily_limit):
    batch = ManualBatch.objects.get(pk=batch_id)
    recover_stale(timezone.now(), manual_batch=batch.pk)
    used, _ = process_campaign(batch.campaign_id, min(batch_size, 5), daily_limit, manual_batch=batch.pk)
    return used
