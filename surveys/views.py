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

from .audience import address_key, valid_email
from .forms import ResponseForm
from .models import Invitation, Preference, Submission, Survey
from .rate_limits import limited
from .sending import token_digest

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
LINK_STATES = (Invitation.Status.ACCEPTED, Invitation.Status.SENDING, Invitation.Status.UNKNOWN)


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
    invitation = Invitation.objects.select_related("campaign__survey", "submission").filter(
        pk=grant["invitation"], token_digest=grant["digest"], status__in=LINK_STATES,
    ).first()
    return invitation, grant["flow"]


def available(invitation, now):
    return (
        invitation is not None and invitation.expires_at is not None and invitation.expires_at > now
        and invitation.campaign.survey.status == Survey.Status.ACTIVE
    )


@private_view
def entry(request, purpose="response"):
    if request.method != "POST":
        return render(request, "surveys/entry.html", {"unsubscribe": purpose == "unsubscribe"})
    if limited(f"entry:{request.META.get('REMOTE_ADDR', '')}", 120):
        return HttpResponse(status=429)
    token = request.POST.get("token", "")
    invitation = None
    if TOKEN.fullmatch(token):
        invitation = Invitation.objects.select_related("campaign__survey").filter(
            token_digest=token_digest(token), status__in=LINK_STATES,
        ).first()
    if invitation is None or (purpose == "response" and not available(invitation, timezone.now())):
        return notice(request, "El enlace no está disponible.", 404)
    if limited(f"{purpose}:{invitation.pk}", 15):
        return HttpResponse(status=429)
    request.session[f"surveys_{purpose}"] = {
        "invitation": invitation.pk, "digest": invitation.token_digest, "flow": secrets.token_urlsafe(16),
    }
    return redirect("surveys:respond" if purpose == "response" else "surveys:confirm_unsubscribe")


@private_view
def respond(request):
    invitation, flow = invitation_for(request, "response")
    if not available(invitation, timezone.now()):
        return notice(request, "El enlace no está disponible.", 404)
    survey = invitation.campaign.survey
    if invitation.submission_id and not survey.allow_edit:
        return notice(request, "Ya recibimos tu respuesta. Gracias por participar.")
    if request.method == "POST" and limited(f"answer:{invitation.pk}", 10):
        return HttpResponse(status=429)
    questions = list(survey.questions.prefetch_related("options"))
    form = ResponseForm(questions, flow, invitation.submission, data=request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        if not compare_digest(form.cleaned_data["flow"].encode(), flow.encode()):
            return notice(request, "Volvé a abrir el enlace original e intentá nuevamente.", 409)
        with transaction.atomic():
            locked = Invitation.objects.select_for_update().get(pk=invitation.pk)
            survey = Survey.objects.select_for_update().get(pk=survey.pk)
            if (
                locked.token_digest != invitation.token_digest or locked.status not in LINK_STATES
                or locked.expires_at <= timezone.now() or survey.status != Survey.Status.ACTIVE
            ):
                return notice(request, "El enlace no está disponible.", 404)
            if locked.submission_id and not survey.allow_edit:
                return notice(request, "Ya recibimos tu respuesta. Gracias por participar.")
            submission = locked.submission
            if submission is None:
                submission = Submission.objects.create(campaign=locked.campaign, segment=locked.segment)
                locked.submission = submission
                locked.save(update_fields=["submission"])
            else:
                submission.save(update_fields=["updated_at"])
            form.write_answers(submission, questions)
        return redirect("surveys:thanks")
    return render(request, "surveys/respond.html", {"survey": survey, "form": form})


@private_view
def thanks(request):
    return notice(request, "Gracias por compartir tu opinión con Gota.")


@private_view
def confirm_unsubscribe(request):
    invitation, flow = invitation_for(request, "unsubscribe")
    if invitation is None:
        return notice(request, "El enlace no está disponible.", 404)
    if request.method == "POST":
        if not compare_digest(request.POST.get("flow", "").encode(), flow.encode()):
            return notice(request, "Volvé a abrir el enlace de baja.", 409)
        Preference.objects.update_or_create(user_id=invitation.user_id, defaults={"allowed": False, "address_digest": ""})
        request.session.pop("surveys_unsubscribe", None)
        return notice(request, "Ya no recibirás invitaciones a encuestas de Gota.")
    return render(request, "surveys/unsubscribe.html", {"flow": flow})


@private_view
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
        Preference.objects.update_or_create(
            user=user, defaults={"allowed": allowed, "address_digest": digest if allowed else ""},
        )
        return redirect("surveys:preferences")
    allowed = Preference.objects.filter(user=user, allowed=True, address_digest=digest).exists()
    return render(request, "surveys/preferences.html", {"allowed": allowed, "verified": verified})
