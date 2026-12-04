from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import smtp_dispatch
from .admin_delivery import admin_delivery_config, delivery_diagnostic, process_admin_invitation
from .manual import (
    create_manual_batch, history_facts, invitation_history, invitation_state, manual_batch_summary,
    manual_campaign_exclusion, manual_facts, preview_exclusion, selectable_campaigns, selection_rows,
    validate_recipient_ids,
)
from .models import Campaign, Invitation, ManualBatch
from .sending import CLAIM_LIFETIME, invitation_version


CONFIRMATION_SALT = "surveys.manual-batch.v1"
CONFIRMATION_SECONDS = 900
PAGE_SIZE = 35


def batch_progress(batch):
    selections, totals = manual_batch_summary(batch)
    now = timezone.now()
    active = any(
        row.invitation_id and row.invitation.status == Invitation.Status.SENDING
        and row.invitation.claimed_at >= now - CLAIM_LIFETIME for row in selections
    )
    campaign_ready = batch.campaign.status == Campaign.Status.QUEUED and not manual_campaign_exclusion(
        batch.campaign, now,
    )
    rows = []
    for row in selections:
        invitation = row.invitation
        action, version = "", ""
        status = row.get_outcome_display()
        reason = row.reason or delivery_diagnostic(row.attempt_outcome, row.attempt_code)
        if invitation:
            status = invitation_state(invitation)
            version = invitation_version(invitation)
            if invitation.status == Invitation.Status.SENDING and invitation.claimed_at < now - CLAIM_LIFETIME:
                status = "Intento interrumpido, aceptación sin confirmar"
                reason = "El intento anterior quedó interrumpido. Registralo antes de continuar."
                action = "recover"
                totals["Aún en cola"] -= 1
                totals["Pendientes de revisión"] += 1
            elif campaign_ready and not active and invitation.available_at <= now:
                if invitation.status == Invitation.Status.PENDING:
                    action = "pending"
                if invitation.status == Invitation.Status.RETRY:
                    action = "retry"
        elif row.outcome == "queued":
            status = "Registro de invitación eliminado"
        rows.append({"id": str(row.pk), "selection": row, "status": status, "action": action, "version": version,
                     "reason": reason})
    return rows, totals


def parsed_ids(values):
    ids = []
    for value in values:
        if not value.isascii() or not value.isdecimal() or len(value) > 19:
            raise ValidationError("La selección contiene una cuenta inválida.")
        number = int(value)
        if not 0 < number <= 2**63 - 1:
            raise ValidationError("La selección contiene una cuenta inválida.")
        ids.append(number)
    validate_recipient_ids(ids)
    return ids


def recipient_filters(data):
    filters = {}
    campaign_id = data.get("campaign", "")
    if campaign_id.isascii() and campaign_id.isdecimal() and len(campaign_id) <= 18:
        filters["campaign"] = campaign_id
    for param, valid in {
        "history": {"never", "pending"}, "order": {"newest", "oldest"}, "eligible": {"yes", "no"},
    }.items():
        if data.get(param) in valid:
            filters[param] = data[param]
    return filters


class ManualCampaignAdmin:
    def manual_context(self, request, title, **context):
        return {**self.admin_site.each_context(request), "title": title, **context}

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def recipients(self, request):
        now = timezone.now()
        if request.method == "POST":
            search = request.POST.get("q", "").strip()[:180]
            if search:
                request.session["surveys_recipient_search"] = {
                    "value": search, "until": int(now.timestamp()) + CONFIRMATION_SECONDS,
                }
            else:
                request.session.pop("surveys_recipient_search", None)
            query = urlencode(recipient_filters(request.POST))
            return redirect(f"{reverse('admin:surveys_manual_recipients')}?{query}")
        search_state = request.session.get("surveys_recipient_search", {})
        search = search_state.get("value", "") if search_state.get("until", 0) > now.timestamp() else ""
        if search_state and not search and request.method == "GET":
            request.session.pop("surveys_recipient_search", None)
        filters = recipient_filters(request.GET)
        campaigns = selectable_campaigns()
        campaign = campaigns.filter(pk=filters["campaign"]).first() if "campaign" in filters else None
        users = get_user_model().objects.filter(is_owner=False)
        if search:
            users = users.filter(
                Q(email__icontains=search) | Q(first_name__icontains=search) |
                Q(last_name__icontains=search) | Q(username__icontains=search),
            )
        users = history_facts(manual_facts(users, campaign, now))
        history_filter = filters.get("history", "")
        if history_filter == "never":
            users = users.filter(has_send_evidence=False)
        elif history_filter == "pending":
            users = users.filter(pending_invitation=True)
        order = filters.get("order", "")
        if order == "newest":
            users = users.order_by(F("last_sent").desc(nulls_last=True), "pk")
        elif order == "oldest":
            users = users.order_by(F("last_sent").asc(nulls_last=True), "pk")
        else:
            users = users.order_by("username", "pk")
        eligible = filters.get("eligible", "")
        if eligible in {"yes", "no"}:
            # Email syntax and the consent digest have to be checked in Python.
            # Stream the candidates and paginate IDs, then fetch only this page.
            ids = [
                user.pk for user in users.iterator()
                if (not preview_exclusion(user, campaign, now)) == (eligible == "yes")
            ]
            page = Paginator(ids, PAGE_SIZE).get_page(request.GET.get("page"))
            users_on_page = users.filter(pk__in=page.object_list)
        else:
            page = Paginator(users, PAGE_SIZE).get_page(request.GET.get("page"))
            users_on_page = page.object_list
        context = self.manual_context(
            request, "Destinatarios de encuestas", rows=selection_rows(users_on_page, campaign, now),
            page=page, filters=urlencode(filters), q=search, campaign=campaign, campaigns=campaigns,
            history_filter=history_filter, order=order, eligible=eligible,
        )
        return TemplateResponse(request, "surveys/manual_recipients.html", context)

    @method_decorator(require_POST)
    def review_manual(self, request):
        try:
            ids = parsed_ids(request.POST.getlist("users"))
            campaign_ids = parsed_ids([request.POST.get("campaign", "")])
        except ValidationError as exc:
            return self.manual_error(request, exc)
        now = timezone.now()
        campaign = get_object_or_404(selectable_campaigns(), pk=campaign_ids[0])
        users = history_facts(manual_facts(get_user_model().objects.filter(pk__in=ids), campaign, now)).in_bulk()
        if len(users) != len(ids):
            return self.manual_error(request, ValidationError("Alguna cuenta ya no existe. Revisá la selección."))
        confirmation = signing.dumps(
            {"batch": str(uuid4()), "actor": request.user.pk, "campaign": campaign.pk, "users": ids},
            salt=CONFIRMATION_SALT,
        )
        context = self.manual_context(
            request, "Confirmar envío manual", campaign=campaign, confirmation=confirmation,
            rows=selection_rows((users[pk] for pk in ids), campaign, now),
            campaign_reason=manual_campaign_exclusion(campaign, now),
        )
        return TemplateResponse(request, "surveys/manual_review.html", context)

    @method_decorator(require_POST)
    def confirm_manual(self, request):
        try:
            data = signing.loads(request.POST.get("confirmation", ""), salt=CONFIRMATION_SALT,
                                 max_age=CONFIRMATION_SECONDS)
        except signing.BadSignature:
            return self.manual_error(request, ValidationError("La confirmación es inválida o venció. Revisá el lote."))
        if data["actor"] != request.user.pk:
            raise Http404
        try:
            batch = create_manual_batch(UUID(data["batch"]), request.user, data["campaign"], data["users"])
        except Campaign.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            return self.manual_error(request, exc)
        return redirect("admin:surveys_manual_batch", pk=batch.pk)

    def manual_error(self, request, error):
        return TemplateResponse(request, "surveys/manual_error.html",
                                self.manual_context(request, "No se confirmó el lote", error=error.messages[0]),
                                status=400)

    @method_decorator(require_safe)
    def manual_batch(self, request, pk):
        batch = get_object_or_404(ManualBatch.objects.select_related("campaign__survey"), pk=pk)
        rows, totals = batch_progress(batch)
        limit, configuration = admin_delivery_config()
        context = self.manual_context(
            request, "Resultado del lote manual", batch=batch, totals=totals, rows=rows,
            delivery_enabled=bool(limit), configuration=configuration,
            worker_timeout=smtp_dispatch.web_worker_timeout,
        )
        return TemplateResponse(request, "surveys/manual_batch.html", context)

    @method_decorator(require_POST)
    def send_manual_invitation(self, request, pk, invitation_id):
        batch = get_object_or_404(ManualBatch, pk=pk)
        get_object_or_404(Invitation.objects.filter(manual_selection__batch=batch, campaign_id=batch.campaign_id),
                          pk=invitation_id)
        limit, configuration = admin_delivery_config()
        if not limit:
            return JsonResponse({"message": configuration}, status=409)
        version = request.POST.get("version", "")
        if not version or len(version) > 40:
            return JsonResponse({"message": "La versión de la invitación es inválida."}, status=400)
        result = process_admin_invitation(batch, invitation_id, version, limit)
        rows, totals = batch_progress(batch)
        messages = {
            "blocked": "No se reclamó la invitación. Revisá su estado, la pausa y el cupo diario antes de continuar.",
            "busy": "La cola se está actualizando. Actualizá el resultado del lote antes de continuar.",
            "stop": "Se detuvo el lote. Revisá el resultado antes de continuar con las invitaciones pendientes.",
            "recovered": "Se registró la interrupción. La invitación queda pendiente de revisión y no se reenvió.",
            "skipped": "Se excluyó una invitación tras volver a verificar la elegibilidad.",
            "processed": "Se registró el resultado del intento.",
        }
        return JsonResponse({
            "result": result, "message": messages[result], "totals": totals,
            "rows": [{key: value for key, value in row.items() if key != "selection"} for row in rows],
        })

    @method_decorator(require_safe)
    def recipient_history(self, request, pk):
        user = get_object_or_404(get_user_model(), pk=pk)
        history = invitation_history(Invitation.objects.filter(user=user).select_related("campaign__survey"))
        page = Paginator(history, PAGE_SIZE).get_page(request.GET.get("page"))
        context = self.manual_context(
            request, "Historial de encuestas", user_record=user, page=page,
            history=[(invitation, invitation_state(invitation)) for invitation in page],
        )
        return TemplateResponse(request, "surveys/manual_history.html", context)
