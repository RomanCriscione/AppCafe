from datetime import datetime, time, timedelta
from functools import reduce
from operator import or_

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Lower, Trim
from django.utils import timezone
from django.utils.crypto import salted_hmac

from gota_stats.metrics import ACTIVITY

from .models import Campaign, Submission, SurveyOptOut


def address_key(email):
    return salted_hmac("surveys.address.v1", email.strip().casefold(), algorithm="sha256").hexdigest()


def active_opt_outs(email):
    return SurveyOptOut.objects.filter(blocked=True).filter(
        Q(pk=address_key(email)) | Q(email=email.strip().casefold()),
    )


def valid_email(email):
    try:
        validate_email(email.strip())
    except ValidationError:
        return False
    return not any(character in email for character in "\r\n")


def account_exclusion(user, *, non_owners=False, expected_digest=None):
    if user.is_staff or user.is_superuser:
        return "Cuenta administrativa"
    if not user.is_active:
        return "Cuenta inactiva"
    if non_owners and user.is_owner:
        return "Cuenta de dueño de cafetería"
    if not valid_email(user.email):
        return "Correo ausente o inválido"
    if user.survey_opted_out:
        return "Dirección dada de baja de encuestas"
    if not user.survey_email_verified:
        return "Correo actual sin verificar"
    preference = getattr(user, "survey_preference", None)
    if preference is None:
        return "Sin consentimiento para encuestas"
    if not preference.allowed:
        return "Preferencia de encuestas desactivada"
    digest = address_key(user.email)
    if digest != preference.address_digest or (expected_digest and digest != expected_digest):
        return "Cambió el correo autorizado"
    return ""


def recipient_facts(users, campaign=None, end=None):
    verified = EmailAddress.objects.filter(
        user_id=OuterRef("pk"), verified=True,
    ).annotate(normalized_email=Lower("email")).filter(normalized_email=OuterRef("normalized_email"))
    blocked = SurveyOptOut.objects.filter(blocked=True).filter(
        Q(email=OuterRef("normalized_email")) | Q(pk=OuterRef("survey_preference__address_digest")),
    )
    users = users.select_related("survey_preference").annotate(
        normalized_email=Lower(Trim("email")), survey_email_verified=Exists(verified), survey_opted_out=Exists(blocked),
    )
    if campaign is None:
        return users
    observations = [
        Q(Exists(metric.during(end - timedelta(days=campaign.activity_days), end).filter(
            user_id=OuterRef("pk"), **{f"{metric.timestamp}__gte": OuterRef("date_joined")},
        )))
        for metric in ACTIVITY
    ]
    return users.annotate(observed=reduce(or_, observations))


def campaign_exclusion(user, campaign, end):
    reason = account_exclusion(user, non_owners=campaign.audience == Campaign.Audience.NON_OWNERS)
    if reason:
        return reason
    joined = timezone.localdate(user.date_joined)
    if (user.date_joined >= end or (campaign.registered_from and joined < campaign.registered_from)
            or (campaign.registered_to and joined > campaign.registered_to)):
        return "Alta fuera del período de la campaña"
    if campaign.activity == Campaign.Activity.ACTIVE and not user.observed:
        return "Sin actividad observada en el período"
    if campaign.activity == Campaign.Activity.INACTIVE and user.observed:
        return "Con actividad observada en el período"
    return ""


def delivery_exclusion(user, campaign, expected_digest):
    current = recipient_facts(get_user_model().objects.filter(pk=user.pk)).first()
    if current is None:
        return "La cuenta ya no existe"
    if address_key(current.email) != address_key(user.email):
        return "Cambió el correo autorizado"
    return account_exclusion(
        current, non_owners=campaign.mode == Campaign.Mode.MANUAL or campaign.audience == Campaign.Audience.NON_OWNERS,
        expected_digest=expected_digest,
    )


def audience_rows(campaign, end):
    users = get_user_model().objects.filter(
        is_active=True, is_staff=False, is_superuser=False, date_joined__lt=end,
        survey_preference__allowed=True,
    ).exclude(email="")
    if campaign.audience == Campaign.Audience.NON_OWNERS:
        users = users.filter(is_owner=False)
    if campaign.registered_from:
        start = timezone.make_aware(datetime.combine(campaign.registered_from, time.min))
        users = users.filter(date_joined__gte=start)
    if campaign.registered_to:
        stop = timezone.make_aware(datetime.combine(campaign.registered_to + timedelta(days=1), time.min))
        users = users.filter(date_joined__lt=stop)
    seen = set()
    values = recipient_facts(users, campaign, end).filter(survey_email_verified=True, survey_opted_out=False).order_by("pk").values_list(
        "pk", "email", "survey_preference__address_digest", "observed",
    )
    for user_id, email, digest, observed in values.iterator():
        if not valid_email(email) or digest != address_key(email) or digest in seen:
            continue
        if campaign.activity == Campaign.Activity.ACTIVE and not observed:
            continue
        if campaign.activity == Campaign.Activity.INACTIVE and observed:
            continue
        seen.add(digest)
        segment = Submission.Segment.ACTIVE if observed else Submission.Segment.UNOBSERVED
        yield user_id, digest, segment
