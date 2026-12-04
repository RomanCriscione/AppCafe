from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from .audience import account_exclusion, address_key, campaign_exclusion, recipient_facts
from .models import Campaign, DeliveryAttempt, Invitation, ManualBatch, ManualSelection, Submission, Survey
from .sending import freeze_survey


MAX_RECIPIENTS = 5
RECENT_DAYS = 30
PENDING_STATES = (Invitation.Status.PENDING, Invitation.Status.SENDING, Invitation.Status.RETRY)
DUPLICATE_REASON = "Ya existe una invitación de esta campaña para la cuenta o dirección"


def selectable_campaigns():
    return Campaign.objects.select_related("survey").exclude(
        status__in=(Campaign.Status.QUEUED, Campaign.Status.FINISHED), mode=Campaign.Mode.BULK,
    ).order_by("survey__title", "name", "pk")


def manual_campaign_exclusion(campaign, now):
    if campaign.status == Campaign.Status.PAUSED or campaign.survey.status == Survey.Status.PAUSED:
        return "La campaña o la encuesta está pausada."
    if campaign.survey.status != Survey.Status.ACTIVE:
        return "Activá la encuesta antes de confirmar un lote."
    if campaign.mode == Campaign.Mode.BULK and campaign.status != Campaign.Status.DRAFT:
        return "Esta campaña utiliza la audiencia completa. Creá otro borrador para envíos manuales."
    if campaign.scheduled_for and campaign.scheduled_for > now:
        return "La campaña está programada para una fecha futura."
    return ""


def invitation_state(invitation):
    if invitation.submission_id:
        return "Respondida"
    if invitation.delivered_at:
        return "Entregada"
    if invitation.status == Invitation.Status.ACCEPTED:
        return "Aceptada por SMTP"
    if invitation.status == Invitation.Status.FAILED:
        return "Fallida"
    if invitation.status == Invitation.Status.UNKNOWN:
        return "Sin confirmar"
    return invitation.get_status_display()


def invitation_history(invitations):
    return invitations.annotate(
        last_event_at=Coalesce("accepted_at", "claimed_at", "delivered_at", "available_at"),
    ).order_by("-last_event_at", "-pk")


def history_facts(users):
    history = invitation_history(Invitation.objects.filter(user_id=OuterRef("pk")))
    return users.annotate(
        latest_invitation=Subquery(history.values("pk")[:1]),
        last_sent=Subquery(history.filter(accepted_at__isnull=False).order_by("-accepted_at", "-pk").values("accepted_at")[:1]),
        last_delivery=Subquery(
            history.filter(delivered_at__isnull=False).order_by("-delivered_at", "-pk").values("delivered_at")[:1],
        ),
        has_send_evidence=Exists(history.filter(
            Q(accepted_at__isnull=False) | Q(delivered_at__isnull=False) | Q(submission__isnull=False),
        )),
        pending_invitation=Exists(history.filter(status__in=PENDING_STATES)),
    )


def manual_facts(users, campaign, now):
    users = recipient_facts(users, campaign, now)
    if campaign is not None:
        duplicates = campaign.invitations.filter(
            Q(user_id=OuterRef("pk")) | Q(address_digest=OuterRef("survey_preference__address_digest")),
        )
        users = users.annotate(campaign_duplicate=Exists(duplicates))
    return users


def preview_exclusion(user, campaign, now):
    reason = selection_exclusion(user, campaign, now)
    if not reason and campaign is not None and user.campaign_duplicate:
        return DUPLICATE_REASON
    return reason


def selection_rows(users, campaign, now):
    users = list(users)
    invitations = {
        item.pk: item for item in invitation_history(
            Invitation.objects.filter(pk__in=[user.latest_invitation for user in users if user.latest_invitation]),
        ).select_related("campaign__survey")
    }
    rows = []
    for user in users:
        invitation = invitations.get(user.latest_invitation)
        reason = preview_exclusion(user, campaign, now)
        threshold = now - timedelta(days=RECENT_DAYS)
        rows.append({
            "user": user, "invitation": invitation, "reason": reason,
            "status": invitation_state(invitation) if invitation else "Nunca",
            "recent": any(timestamp and timestamp >= threshold for timestamp in (user.last_sent, user.last_delivery)),
        })
    return rows


def selection_exclusion(user, campaign, now):
    if user.is_owner:
        return "Cuenta de dueño de cafetería"
    if campaign is None:
        return account_exclusion(user)
    return campaign_exclusion(user, campaign, now)


def validate_recipient_ids(ids):
    if not 1 <= len(ids) <= MAX_RECIPIENTS or len(set(ids)) != len(ids):
        raise ValidationError("Seleccioná entre uno y cinco usuarios distintos.")


@transaction.atomic
def create_manual_batch(batch_id, actor, campaign_id, user_ids):
    validate_recipient_ids(user_ids)
    campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
    prior = ManualBatch.objects.filter(pk=batch_id, campaign=campaign, created_by=actor).first()
    if prior is not None:
        return prior

    survey = Survey.objects.select_for_update().get(pk=campaign.survey_id)
    campaign.survey = survey
    now = timezone.now()
    if reason := manual_campaign_exclusion(campaign, now):
        raise ValidationError(reason)
    users = recipient_facts(get_user_model().objects.filter(pk__in=user_ids), campaign, now).in_bulk()
    batch = ManualBatch.objects.create(pk=batch_id, campaign=campaign, created_by=actor)
    enqueued = False
    for user_id in user_ids:
        user = users.get(user_id)
        reason = selection_exclusion(user, campaign, now) if user else "La cuenta ya no existe"
        if reason:
            ManualSelection.objects.create(batch=batch, user=user, outcome=ManualSelection.Outcome.EXCLUDED, reason=reason)
            continue
        digest = address_key(user.email)
        if campaign.invitations.filter(Q(user=user) | Q(address_digest=digest)).exists():
            ManualSelection.objects.create(
                batch=batch, user=user, outcome=ManualSelection.Outcome.DUPLICATE, reason=DUPLICATE_REASON,
            )
            continue
        if not enqueued and not freeze_survey(survey, now):
            raise ValidationError("Completá las preguntas y opciones de la encuesta antes de encolar.")
        invitation = Invitation.objects.create(
            campaign=campaign, user=user, address_digest=digest, available_at=now,
            segment=Submission.Segment.ACTIVE if user.observed else Submission.Segment.UNOBSERVED,
        )
        ManualSelection.objects.create(
            batch=batch, user=user, invitation=invitation, outcome=ManualSelection.Outcome.QUEUED,
        )
        enqueued = True
    if enqueued:
        campaign.mode = Campaign.Mode.MANUAL
        campaign.status = Campaign.Status.QUEUED
        campaign.scheduled_for = campaign.scheduled_for or now
        campaign.started_at = campaign.started_at or now
        campaign.audience_ready_at = campaign.audience_ready_at or now
        campaign.save(update_fields=["mode", "status", "scheduled_for", "started_at", "audience_ready_at"])
    return batch


def manual_batch_summary(batch):
    latest = DeliveryAttempt.objects.filter(invitation_id=OuterRef("invitation_id")).order_by("-pk")
    rows = list(batch.selections.select_related("user", "invitation").annotate(
        attempt_outcome=Subquery(latest.values("outcome")[:1]),
        attempt_code=Subquery(latest.values("smtp_code")[:1]),
    ).order_by("pk"))
    invitations = [row.invitation for row in rows if row.invitation_id]
    return rows, {
        "Seleccionados": len(rows),
        "Invitaciones creadas": sum(row.outcome == ManualSelection.Outcome.QUEUED for row in rows),
        "Aún en cola": sum(item.status in PENDING_STATES for item in invitations),
        "Aceptados por SMTP": sum(item.accepted_at is not None for item in invitations),
        "Entregados": sum(item.delivered_at is not None for item in invitations),
        "Respondidos": sum(item.submission_id is not None for item in invitations),
        "Fallidos": sum(item.status == Invitation.Status.FAILED for item in invitations),
        "Excluidos": sum(row.outcome == ManualSelection.Outcome.EXCLUDED for row in rows)
                     + sum(item.status == Invitation.Status.SKIPPED for item in invitations),
        "Duplicados evitados": sum(row.outcome == ManualSelection.Outcome.DUPLICATE for row in rows),
        "Pendientes de revisión": sum(item.status == Invitation.Status.UNKNOWN for item in invitations),
    }
