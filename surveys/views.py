import re
import secrets
from functools import partial, wraps
from hmac import compare_digest

from allauth.account.models import EmailAddress
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .audience import active_opt_outs, address_key, valid_email
from .forms import ResponseForm
from .models import DeliveryAttempt, Invitation, Preference, Submission, Survey, SurveyOptOut, TestMessage
from .rate_limits import limited
from .real_test import TEST_CAMPAIGN_STATES, TEST_SURVEY_STATES
from .sending import token_digest

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
LINK_STATES = (Invitation.Status.ACCEPTED, Invitation.Status.SENDING, Invitation.Status.UNKNOWN)
TEST_LINK_OUTCOMES = (DeliveryAttempt.Outcome.ACCEPTED, DeliveryAttempt.Outcome.REQUESTED, DeliveryAttempt.Outcome.UNKNOWN)


def private_view(view=None, *, referrer_policy="no-referrer"):
    if view is None:
        return partial(private_view, referrer_policy=referrer_policy)

    @wraps(view)
    @never_cache
    @sensitive_post_parameters()
    @require_http_methods(["GET", "HEAD", "POST"])
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = referrer_policy
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response
    return wrapped


def notice(request, message, status=200):
    return render(request, "surveys/notice.html", {"message": message}, status=status)


def invitation_for(request, purpose):
    grant = request.session.get(f"surveys_{purpose}")
    if not grant:
        return None, None
    invitation = link_records(grant.get("test", False)).select_related("campaign__survey", "submission").filter(
        pk=grant["invitation"], token_digest=grant["digest"],
    ).first()
    return invitation, grant["flow"]


def link_records(is_test):
    if is_test:
        return TestMessage.objects.filter(is_live=True, outcome__in=TEST_LINK_OUTCOMES)
    return Invitation.objects.filter(status__in=LINK_STATES)


def available(invitation, now, survey=None):
    if invitation is None or not invitation.expires_at or invitation.expires_at <= now:
        return False
    survey = survey if survey is not None else invitation.campaign.survey
    if isinstance(invitation, TestMessage):
        return survey.status in TEST_SURVEY_STATES and invitation.campaign.status in TEST_CAMPAIGN_STATES
    return survey.status == Survey.Status.ACTIVE


@private_view(referrer_policy="same-origin")
def entry(request, purpose="response"):
    if request.method != "POST":
        return render(request, "surveys/entry.html", {"unsubscribe": purpose == "unsubscribe"})
    if limited(f"entry:{request.META.get('REMOTE_ADDR', '')}", 120):
        return HttpResponse(status=429)
    token = request.POST.get("token", "")
    invitation = None
    if TOKEN.fullmatch(token):
        digest = token_digest(token)
        for is_test in (False, True):
            invitation = link_records(is_test).select_related("campaign__survey").filter(token_digest=digest).first()
            if invitation is not None:
                break
    if invitation is None or (purpose == "response" and not available(invitation, timezone.now())):
        return notice(request, "El enlace no está disponible.", 404)
    is_test = isinstance(invitation, TestMessage)
    rate_key = f"test:{invitation.pk}" if is_test else invitation.pk
    if limited(f"{purpose}:{rate_key}", 15):
        return HttpResponse(status=429)
    request.session[f"surveys_{purpose}"] = {
        "invitation": invitation.pk, "digest": invitation.token_digest, "flow": secrets.token_urlsafe(16), "test": is_test,
    }
    return redirect("surveys:respond" if purpose == "response" else "surveys:confirm_unsubscribe")


@private_view(referrer_policy="same-origin")
def respond(request):
    invitation, flow = invitation_for(request, "response")
    if not available(invitation, timezone.now()):
        return notice(request, "El enlace no está disponible.", 404)
    survey = invitation.campaign.survey
    is_test = isinstance(invitation, TestMessage)
    submission = getattr(invitation, "submission", None)
    if submission is not None and not survey.allow_edit:
        return notice(request, "Ya recibimos tu respuesta. Gracias por participar.")
    if request.method == "POST" and limited(f"answer:{'test:' if is_test else ''}{invitation.pk}", 10):
        return HttpResponse(status=429)
    questions = list(survey.questions.prefetch_related("options"))
    form = ResponseForm(questions, flow, submission, data=request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        if not compare_digest(form.cleaned_data["flow"].encode(), flow.encode()):
            return notice(request, "Volvé a abrir el enlace original e intentá nuevamente.", 409)
        with transaction.atomic():
            locked = link_records(is_test).select_for_update().filter(
                pk=invitation.pk, token_digest=invitation.token_digest,
            ).first()
            survey = Survey.objects.select_for_update().get(pk=survey.pk)
            if not available(locked, timezone.now(), survey):
                return notice(request, "El enlace no está disponible.", 404)
            submission = getattr(locked, "submission", None)
            if submission is not None and not survey.allow_edit:
                return notice(request, "Ya recibimos tu respuesta. Gracias por participar.")
            if submission is None:
                if is_test:
                    submission = Submission.objects.create(test_message=locked)
                else:
                    submission = Submission.objects.create(campaign=locked.campaign, segment=locked.segment)
                    locked.submission = submission
                    locked.save(update_fields=["submission"])
            else:
                submission.save(update_fields=["updated_at"])
            form.write_answers(submission, questions)
        return redirect("surveys:thanks")
    return render(request, "surveys/respond.html", {"survey": survey, "form": form, "is_test": is_test})


@private_view
def thanks(request):
    return notice(request, "Gracias por compartir tu opinión con Gota.")


def record_opt_out(digest, email):
    now = timezone.now()
    record, _ = SurveyOptOut.objects.select_for_update().get_or_create(
        pk=digest, defaults={"email": email, "unsubscribed_at": now},
    )
    changes = []
    if email and not record.email:
        record.email = email
        changes.append("email")
    if not record.blocked:
        record.blocked, record.unsubscribed_at = True, now
        changes.extend(("blocked", "unsubscribed_at"))
    if changes:
        record.save(update_fields=changes)


@private_view(referrer_policy="same-origin")
def confirm_unsubscribe(request):
    invitation, flow = invitation_for(request, "unsubscribe")
    if invitation is None:
        return notice(request, "El enlace no está disponible.", 404)
    if request.method == "POST":
        if not compare_digest(request.POST.get("flow", "").encode(), flow.encode()):
            return notice(request, "Volvé a abrir el enlace de baja.", 409)
        with transaction.atomic():
            if isinstance(invitation, TestMessage):
                email = invitation.recipient_email.strip().casefold()
                record_opt_out(address_key(email), email)
            else:
                email = invitation.recipient_email.strip().casefold()
                user = invitation.user
                current_matches = address_key(user.email) == invitation.address_digest
                if not email and current_matches:
                    email = user.email.strip().casefold()
                record_opt_out(invitation.address_digest, email)
                if current_matches:
                    Preference.objects.update_or_create(user=user, defaults={
                        "allowed": False, "address_digest": invitation.address_digest,
                    })
        request.session.pop("surveys_unsubscribe", None)
        return notice(request, "Ya no recibirás invitaciones a encuestas de Gota.")
    return render(request, "surveys/unsubscribe.html", {"flow": flow})


@private_view(referrer_policy="same-origin")
@login_required
def preferences(request):
    user = request.user
    verified = valid_email(user.email) and EmailAddress.objects.filter(
        user=user, verified=True, email__iexact=user.email.strip(),
    ).exists()
    digest = address_key(user.email)
    if request.method == "POST":
        allowed = request.POST.get("allowed") == "yes"
        if allowed and not verified:
            return notice(request, "Verificá primero el correo principal de tu cuenta.", 400)
        with transaction.atomic():
            if allowed:
                active_opt_outs(user.email).update(
                    blocked=False, resubscribed_at=timezone.now(),
                )
            elif verified:
                record_opt_out(digest, user.email.strip().casefold())
            Preference.objects.update_or_create(
                user=user, defaults={"allowed": allowed, "address_digest": digest if verified else ""},
            )
        return redirect("surveys:preferences")
    allowed = (Preference.objects.filter(user=user, allowed=True, address_digest=digest).exists()
               and not active_opt_outs(user.email).exists())
    return render(request, "surveys/preferences.html", {"allowed": allowed, "verified": verified})
