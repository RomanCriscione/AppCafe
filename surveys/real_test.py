import hashlib
import secrets
from datetime import timedelta
from hmac import compare_digest

from django.db import OperationalError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .admin_delivery import admin_delivery_config, admin_delivery_transaction, lock_timed_out, send_bounded
from .audience import active_opt_outs, valid_email
from .models import Campaign, DeliveryAttempt, Question, Survey, TestMessage
from .sending import reserve_budget, survey_email, token_digest


# Exact authorized mailbox, stored as a fingerprint to keep the address out of Git.
AUTHORIZED_TEST_DIGEST = "8d5cceb149859fe8bfee9a5ca7b93572848d8385971138a345e15b3f5878a0c3"
TEST_SURVEY_STATES = {Survey.Status.DRAFT, Survey.Status.ACTIVE}
TEST_CAMPAIGN_STATES = {Campaign.Status.DRAFT, Campaign.Status.QUEUED}


def test_address(value):
    if len(value) > 254:
        return ""
    address = value.strip().casefold()
    digest = hashlib.sha256(address.encode("utf-8")).hexdigest()
    return address if compare_digest(digest, AUTHORIZED_TEST_DIGEST) and valid_email(address) else ""


def test_availability(campaign):
    if campaign.status not in TEST_CAMPAIGN_STATES or campaign.survey.status not in TEST_SURVEY_STATES:
        return "La campaña o la encuesta está pausada o cerrada."
    if campaign.test_messages.filter(is_live=True).exists():
        return "Esta campaña ya tiene una prueba real registrada."
    return ""


@sensitive_variables("recipient", "address", "token", "body", "html")
def deliver_real_test(campaign_id, actor, recipient):
    limit, configuration = admin_delivery_config()
    if not limit:
        return False, configuration
    address = test_address(recipient)
    if not address:
        return False, "Ingresá el correo autorizado para esta prueba."
    now = timezone.now()
    try:
        with admin_delivery_transaction():
            campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
            campaign.survey = Survey.objects.select_for_update().get(pk=campaign.survey_id)
            if active_opt_outs(address).exists():
                return False, "La dirección de prueba está dada de baja de las encuestas."
            if reason := test_availability(campaign):
                return False, reason
            questions = list(campaign.survey.questions.prefetch_related("options"))
            if not questions or any(q.kind != Question.Kind.TEXT and len(q.options.all()) < 2 for q in questions):
                return False, "Completá las preguntas y opciones antes de enviar la prueba."
            if not reserve_budget(now, limit):
                return False, "El cupo diario compartido de encuestas está agotado."
            token = secrets.token_urlsafe(32)
            subject, body, html = survey_email(campaign, token)
            test = TestMessage.objects.create(
                campaign=campaign, requested_by=actor, recipient_email=address, is_live=True,
                claimed_at=now, outcome=DeliveryAttempt.Outcome.REQUESTED, token_digest=token_digest(token),
                expires_at=now + timedelta(days=campaign.expires_days),
            )
    except OperationalError as exc:
        if not lock_timed_out(exc):
            raise
        return False, "La cola se está actualizando. Volvé a revisar la prueba antes de intentar."

    outcome, code = send_bounded(subject, body, address, f"survey-test-{test.pk}", html=html)
    with transaction.atomic():
        fields = {"outcome": outcome, "smtp_code": code}
        if outcome not in (DeliveryAttempt.Outcome.ACCEPTED, DeliveryAttempt.Outcome.UNKNOWN):
            fields["token_digest"] = None
        TestMessage.objects.filter(pk=test.pk, outcome=DeliveryAttempt.Outcome.REQUESTED).update(**fields)
    return True, "Se registró el intento. Consultá el resultado de la prueba real."
