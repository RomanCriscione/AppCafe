import json
import subprocess
import sys
from contextlib import contextmanager

from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from . import smtp_dispatch
from .models import DeliveryAttempt
from .sending import claim_invitation, finish_attempt, recover_stale_invitations, survey_email


MIN_WORKER_TIMEOUT = 20
SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
AUTH_FAILURES = {530, 534, 535}


def delivery_diagnostic(outcome, code):
    if code in AUTH_FAILURES:
        return f"El servidor de correo rechazó la autenticación (SMTP {code})."
    if outcome == DeliveryAttempt.Outcome.TEMPORARY:
        return f"El servidor de correo rechazó el intento temporalmente (SMTP {code})."
    if outcome == DeliveryAttempt.Outcome.FAILED:
        if code is None:
            return "La dirección estaba dada de baja al iniciar el envío."
        return f"El servidor de correo rechazó el intento de forma definitiva (SMTP {code})."
    if outcome == DeliveryAttempt.Outcome.UNKNOWN:
        return "Se perdió la confirmación del envío. La invitación queda fuera de los reintentos."
    return ""


def admin_delivery_config():
    limit = settings.SURVEYS_ADMIN_DAILY_LIMIT
    if not 1 <= limit <= 200:
        return 0, "El envío desde Admin requiere un cupo diario configurado entre 1 y 200."
    if settings.DEBUG or settings.EMAIL_BACKEND != SMTP_BACKEND or not (
        settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD
    ):
        return 0, "El envío desde Admin requiere SMTP configurado y DEBUG desactivado."
    timeout = smtp_dispatch.web_worker_timeout
    if timeout is None or timeout < MIN_WORKER_TIMEOUT:
        return 0, "El worker web debe informar un timeout de Gunicorn de al menos 20 segundos."
    return limit, f"El cupo diario compartido es de {limit} intentos."


@sensitive_variables()
def send_bounded(subject, body, email, message_key, *, html=None):
    # Keep the recipient and token off the command line and discard child diagnostics.
    unknown = DeliveryAttempt.Outcome.UNKNOWN, None
    payload = json.dumps({"subject": subject, "body": body, "email": email, "message_key": str(message_key), "html": html})
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "surveys.smtp_dispatch"], input=payload, encoding="utf-8",
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=smtp_dispatch.SMTP_DEADLINE, check=True,
        )
        outcome, code = json.loads(completed.stdout)
    except (subprocess.SubprocessError, OSError, ValueError, TypeError):
        return unknown
    if outcome == DeliveryAttempt.Outcome.ACCEPTED and code is None:
        return outcome, code
    if outcome == DeliveryAttempt.Outcome.FAILED and code is None:
        return outcome, code
    if type(code) is int and (
        (outcome == DeliveryAttempt.Outcome.TEMPORARY and 400 <= code < 500)
        or (outcome == DeliveryAttempt.Outcome.FAILED and 500 <= code < 600)
    ):
        return outcome, code
    return unknown


@contextmanager
def admin_delivery_transaction():
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1500ms'")
        yield


def lock_timed_out(error):
    return getattr(error.__cause__, "pgcode", None) == "55P03"


@sensitive_variables("invitation", "token")
def process_admin_invitation(batch, invitation_id, version, limit):
    now = timezone.now()
    try:
        with admin_delivery_transaction():
            if invitation_id in recover_stale_invitations(now, manual_batch=batch.pk):
                return "recovered"
            claim = claim_invitation(batch.campaign_id, now, limit, manual_batch=batch.pk, target=(invitation_id, version))
    except OperationalError as exc:
        if not lock_timed_out(exc):
            raise
        return "busy"
    if claim is None:
        return "blocked"
    if not claim:
        return "skipped"
    invitation, attempt, token = claim
    subject, body, html = survey_email(invitation.campaign, token)
    outcome, code = send_bounded(subject, body, invitation.recipient_email, attempt.message_key, html=html)
    try:
        with admin_delivery_transaction():
            finish_attempt(invitation, attempt, outcome, code, timezone.now())
    except OperationalError as exc:
        if not lock_timed_out(exc):
            raise
        # The reservation remains SENDING. Recovery must assume SMTP may have accepted it.
        return "stop"
    return "stop" if outcome == DeliveryAttempt.Outcome.UNKNOWN or code in AUTH_FAILURES else "processed"
