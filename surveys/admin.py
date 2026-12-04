from functools import wraps

from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.core import signing
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .audience import audience_rows
from .admin_delivery import admin_delivery_config
from .manual_admin import ManualCampaignAdmin
from .models import Answer, Campaign, DeliveryAttempt, Option, PublicSurvey, Question, Survey, SurveyOptOut
from .real_test import deliver_real_test, test_address, test_availability
from .reporting import csv_export, display_response, public_question_totals, report
from .sending import enqueue, message_preview, survey_subject


class SuperuserAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SurveyOptOut)
class SurveyOptOutAdmin(SuperuserAdmin):
    list_display = ("email", "blocked", "unsubscribed_at", "resubscribed_at")
    list_filter = ("blocked",)
    ordering = ("-unsubscribed_at",)
    fields = ("email", "address_digest", "blocked", "unsubscribed_at", "resubscribed_at")
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PublicSurvey)
class PublicSurveyAdmin(SuperuserAdmin):
    list_display = ("survey", "is_open")
    list_select_related = ("survey",)
    fields = ("survey", "is_open")
    readonly_fields = ("survey",)
    change_form_template = "surveys/admin_public_survey.html"

    def has_add_permission(self, request):
        return False

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if request.method == "GET" and request.user.is_superuser:
            channel = self.get_object(request, unquote(object_id))
            if channel:
                text_answers = Answer.objects.filter(submission__public_survey=channel).exclude(text="")
                page = Paginator(text_answers.select_related("question").order_by("-pk"), 25).get_page(
                    request.GET.get("pagina"),
                )
                extra_context = {
                    **(extra_context or {}), "public_total": channel.submissions.count(),
                    "public_questions": public_question_totals(channel), "text_page": page,
                    "public_texts": [(answer.question.label, display_response(answer.text)) for answer in page],
                }
        return super().change_view(request, object_id, form_url, extra_context)


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 0
    show_change_link = True

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and (obj is None or not obj.questions_locked)

    has_add_permission = has_change_permission
    has_delete_permission = has_change_permission

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Survey)
class SurveyAdmin(SuperuserAdmin):
    list_display = ("title", "status", "allow_edit", "campaigns_link")
    inlines = (QuestionInline,)

    @admin.display(description="Campañas y resultados")
    def campaigns_link(self, obj):
        return format_html('<a href="{}?survey__id__exact={}">Ver campañas</a>',
                           reverse("admin:surveys_campaign_changelist"), obj.pk)

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.frozen_at:
            return ("title", "introduction", "allow_edit")
        return ()

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id and request.user.is_superuser:
            with transaction.atomic():
                if obj := self.get_object(request, unquote(object_id)):
                    Survey.objects.select_for_update().filter(pk=obj.pk).exists()
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)


class OptionInline(admin.TabularInline):
    model = Option
    extra = 0

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and obj is not None and not obj.survey.questions_locked

    has_add_permission = has_change_permission
    has_delete_permission = has_change_permission

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Question)
class QuestionAdmin(SuperuserAdmin):
    list_display = ("__str__", "survey", "kind", "required")
    list_filter = ("survey",)
    list_select_related = ("survey",)
    inlines = (OptionInline,)

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and (obj is None or not obj.survey.questions_locked)

    def has_add_permission(self, request):
        # Questions are created from their survey. This also prevents moving
        # a draft question into a survey that has already been used.
        return False

    def get_readonly_fields(self, request, obj=None):
        return ("survey", "position")

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id and request.user.is_superuser:
            with transaction.atomic():
                if obj := self.get_object(request, unquote(object_id)):
                    Survey.objects.select_for_update().filter(pk=obj.survey_id).exists()
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(Campaign)
class CampaignAdmin(ManualCampaignAdmin, SuperuserAdmin):
    list_display = ("name", "survey", "status", "scheduled_for", "console_link")
    list_filter = ("survey", "status", "audience", "activity")
    list_select_related = ("survey",)
    fields = ("survey", "name", "subject", "body", "audience", "activity", "activity_days",
              "registered_from", "registered_to", "scheduled_for", "expires_days", "status")
    change_form_template = "surveys/admin_campaign_change.html"
    change_list_template = "surveys/admin_campaign_list.html"

    def get_readonly_fields(self, request, obj=None):
        return self.fields if obj and obj.status != Campaign.Status.DRAFT else ("status",)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id and request.user.is_superuser:
            with transaction.atomic():
                if obj := self.get_object(request, unquote(object_id)):
                    Campaign.objects.select_for_update().filter(pk=obj.pk).exists()
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)

    @admin.display(description="Operación")
    def console_link(self, obj):
        return format_html('<a href="{}">Vista previa y resultados</a>', reverse("admin:surveys_console", args=[obj.pk]))

    def get_urls(self):
        def protect(view):
            @self.admin_site.admin_view
            @wraps(view)
            def superuser_only(request, *args, **kwargs):
                if not request.user.is_superuser:
                    raise PermissionDenied
                return view(request, *args, **kwargs)

            return superuser_only

        urls = [
            path("destinatarios/", protect(self.recipients), name="surveys_manual_recipients"),
            path("destinatarios/revisar/", protect(self.review_manual), name="surveys_manual_review"),
            path("destinatarios/confirmar/", protect(self.confirm_manual), name="surveys_manual_confirm"),
            path("destinatarios/historial/<int:pk>/", protect(self.recipient_history), name="surveys_recipient_history"),
            path("lotes/<uuid:pk>/", protect(self.manual_batch), name="surveys_manual_batch"),
            path("lotes/<uuid:pk>/invitaciones/<int:invitation_id>/",
                 transaction.non_atomic_requests(protect(self.send_manual_invitation)),
                 name="surveys_manual_send"),
            path("<int:pk>/operacion/", protect(self.console), name="surveys_console"),
            path("<int:pk>/prueba-real/", transaction.non_atomic_requests(protect(self.real_test)),
                 name="surveys_real_test"),
            path("<int:pk>/accion/", protect(self.operate), name="surveys_operate"),
            path("<int:pk>/resultados.csv", protect(self.download), name="surveys_results_csv"),
        ]
        return urls + super().get_urls()

    def campaign_for(self, pk):
        try:
            return Campaign.objects.select_related("survey").get(pk=pk)
        except Campaign.DoesNotExist as exc:
            raise Http404 from exc

    @method_decorator(require_safe)
    def console(self, request, pk):
        campaign = self.campaign_for(pk)
        totals, segments, questions = report(campaign)
        eligible = (
            campaign.invitations.count() if campaign.audience_ready_at
            else sum(1 for _ in audience_rows(campaign, timezone.now()))
        )
        free_text = Answer.objects.filter(submission__campaign=campaign).exclude(text="").select_related("question")
        page = Paginator(free_text.order_by("-pk"), 25).get_page(request.GET.get("pagina"))
        attempts = dict(DeliveryAttempt.objects.filter(invitation__campaign=campaign).order_by()
                        .values_list("outcome").annotate(total=Count("pk")))
        return TemplateResponse(request, "surveys/admin_console.html", {
            **self.admin_site.each_context(request), "title": campaign.name,
            "campaign": campaign, "eligible": eligible, "preview": message_preview(campaign),
            "preview_subject": survey_subject(campaign),
            "totals": totals, "segments": segments, "questions": questions, "texts": [
                (answer.question.label, display_response(answer.text)) for answer in page
            ],
            "text_page": page,
            "real_test": campaign.test_messages.filter(is_live=True).first(),
            "last_preview": campaign.test_messages.filter(is_live=False, claimed_at__isnull=False).order_by("-pk").first(),
            "manual_batches": campaign.manual_batches.order_by("-created_at")[:20] if campaign.mode == Campaign.Mode.MANUAL else (),
            "attempts": [(label, attempts[key]) for key, label in DeliveryAttempt.Outcome.choices if key in attempts],
        })

    @method_decorator(require_http_methods(["GET", "POST"]))
    def real_test(self, request, pk):
        campaign = self.campaign_for(pk)
        payload = {"campaign": pk, "actor": request.user.pk}
        salt = "surveys.real-test.confirmation"
        if request.method == "POST":
            try:
                confirmed = signing.loads(request.POST.get("confirmation", ""), salt=salt, max_age=900)
            except signing.BadSignature:
                confirmed = None
            if confirmed != payload:
                self.message_user(request, "Volvé a abrir la confirmación de la prueba.", messages.ERROR)
            else:
                sent, message = deliver_real_test(pk, request.user)
                self.message_user(request, message, messages.INFO if sent else messages.ERROR)
            return redirect("admin:surveys_console", pk=pk)

        address = test_address()
        limit, configuration = admin_delivery_config()
        reason = test_availability(campaign, address) or ("" if limit else configuration)
        return TemplateResponse(request, "surveys/admin_real_test.html", {
            **self.admin_site.each_context(request), "title": "Enviar encuesta real de prueba",
            "campaign": campaign, "address": address, "reason": reason,
            "confirmation": signing.dumps(payload, salt=salt), "configuration": configuration,
        })

    @method_decorator(require_POST)
    def operate(self, request, pk):
        campaign = self.campaign_for(pk)
        action = request.POST.get("action")
        if action == "queue":
            if enqueue(pk, timezone.now()):
                self.message_user(request, "Campaña en cola. El procesador la tomará cuando corresponda.")
            else:
                self.message_user(request, "La encuesta debe estar activa y tener preguntas con opciones válidas.",
                                  messages.ERROR)
        elif action == "pause":
            Campaign.objects.filter(pk=pk, status=Campaign.Status.QUEUED).update(status=Campaign.Status.PAUSED)
        elif action == "resume":
            Campaign.objects.filter(pk=pk, status=Campaign.Status.PAUSED).update(status=Campaign.Status.QUEUED)
        else:
            raise Http404
        return redirect("admin:surveys_console", pk=pk)

    @method_decorator(require_safe)
    def download(self, request, pk):
        return csv_export(self.campaign_for(pk))
