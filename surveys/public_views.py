import re
import secrets
from datetime import timedelta
from hmac import compare_digest

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .forms import ResponseForm
from .models import PublicSurvey, Question, RateBucket, Submission, Survey
from .rate_limits import limited
from .views import notice, private_view


PUBLIC_SURVEY_SLUG = "mejorar-gota"
COOKIE_NAME = "gota_public_survey"
COOKIE_SECONDS = 7 * 24 * 60 * 60
COOKIE_SALT = "surveys.public-browser.v1"
PUBLIC_POST_LIMIT = 90
BROWSER_TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")


def browser_token(request):
    try:
        token = request.get_signed_cookie(COOKIE_NAME, salt=COOKIE_SALT, max_age=COOKIE_SECONDS)
    except (KeyError, signing.BadSignature):
        return ""
    return token if BROWSER_TOKEN.fullmatch(token) else ""


def response_marker(channel_id, token):
    return salted_hmac("surveys.public-submit.v1", f"{channel_id}:{token}", algorithm="sha256").hexdigest()


def closed_notice(request):
    return notice(request, "La encuesta está cerrada. Gracias por tu interés.", 410)


def thank_you(request):
    return notice(request, "Recibimos tu respuesta. Gracias por ayudar a mejorar Gota.")


def render_form(request, survey, form, status=200):
    return render(request, "surveys/public_form.html", {"survey": survey, "form": form}, status=status)


def load_questions(survey):
    questions = list(survey.questions.prefetch_related("options"))
    if len(questions) != 5 or any(
        question.kind != Question.Kind.TEXT and len(question.options.all()) < 2 for question in questions
    ):
        return None
    return questions


@private_view(referrer_policy="same-origin")
def public_survey(request):
    channel = get_object_or_404(PublicSurvey.objects.select_related("survey"), slug=PUBLIC_SURVEY_SLUG)
    token = browser_token(request)
    marker = response_marker(channel.pk, token) if token else None
    if request.method != "POST":
        if marker and RateBucket.objects.filter(pk=marker, expires_at__gt=timezone.now()).exists():
            return thank_you(request)
        if not channel.is_open:
            return closed_notice(request)
        flow = token or secrets.token_urlsafe(24)
        questions = load_questions(channel.survey)
        if questions is None:
            return notice(request, "La encuesta no está disponible en este momento.", 503)
        response = render_form(request, channel.survey, ResponseForm(questions, flow))
        if not token and request.method == "GET":
            response.set_signed_cookie(
                COOKIE_NAME, flow, salt=COOKIE_SALT, max_age=COOKIE_SECONDS, path=reverse("public_survey"),
                secure=request.is_secure() or not settings.DEBUG, httponly=True, samesite="Lax",
            )
        return response

    if not channel.is_open:
        return closed_notice(request)
    if limited(f"public-post:{request.META.get('REMOTE_ADDR', '')}", PUBLIC_POST_LIMIT):
        response = notice(request, "Hay demasiados intentos. Esperá un minuto y volvé a intentar.", 429)
        response["Retry-After"] = "60"
        return response
    submitted_flow = request.POST.get("flow", "")
    if not token or not BROWSER_TOKEN.fullmatch(submitted_flow) or not compare_digest(token, submitted_flow):
        return notice(request, "Volvé a abrir la encuesta para responder desde este navegador.", 409)

    with transaction.atomic():
        channel = PublicSurvey.objects.select_for_update().get(pk=channel.pk)
        if not channel.is_open:
            return closed_notice(request)
        now = timezone.now()
        if RateBucket.objects.filter(pk=marker, expires_at__gt=now).exists():
            return redirect("public_survey")
        survey = Survey.objects.select_for_update().get(pk=channel.survey_id)
        questions = load_questions(survey)
        if questions is None:
            return notice(request, "La encuesta no está disponible en este momento.", 503)
        form = ResponseForm(questions, token, data=request.POST)
        if not form.is_valid():
            return render_form(request, survey, form, status=400)
        RateBucket.objects.update_or_create(
            pk=marker, defaults={"count": 1, "expires_at": now + timedelta(seconds=COOKIE_SECONDS)},
        )
        submission = Submission.objects.create(public_survey=channel)
        form.write_answers(submission, questions)
    return redirect("public_survey")
