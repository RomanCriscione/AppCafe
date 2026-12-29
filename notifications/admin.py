from django import forms
from django.contrib import admin, messages
from django.contrib.admin.widgets import AdminDateWidget
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse

from . import firebase, services
from .models import AutomaticNotice, Delivery, Device, Message

NOT_READY = (
    "Falta conectar Firebase: por ahora podés preparar los textos, "
    "pero no sale ninguna notificación."
)


def people(devices):
    """Cuántas personas son: una con dos celulares cuenta una vez."""
    totals = devices.aggregate(
        users=Count("user", distinct=True),
        anonymous=Count("id", filter=Q(user__isnull=True), distinct=True),
    )
    return totals["users"] + totals["anonymous"]


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


TEXT_WIDGETS = {
    "title": forms.TextInput(attrs={"size": 60}),
    "body": forms.Textarea(attrs={"rows": 3, "cols": 60}),
}


class AutomaticNoticeForm(forms.ModelForm):
    class Meta:
        model = AutomaticNotice
        fields = ("title", "body", "days", "is_active")
        widgets = TEXT_WIDGETS


@admin.register(AutomaticNotice)
class AutomaticNoticeAdmin(admin.ModelAdmin):
    form = AutomaticNoticeForm
    list_display = ("__str__", "title", "body", "is_active", "due_now")
    list_editable = ("is_active",)
    fields = ("kind", "title", "body", "available", "days", "is_active")
    readonly_fields = ("kind", "available")
    actions = ("send_now",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_fields(self, request, obj=None):
        scheduled = obj and obj.kind in obj.SCHEDULED
        return [
            name for name in self.fields if name != "days" or scheduled
        ]

    def changelist_view(self, request, extra_context=None):
        if not firebase.is_configured():
            messages.warning(request, NOT_READY)
        return super().changelist_view(request, extra_context)

    @admin.display(description="Datos que podés usar")
    def available(self, obj):
        names = obj.PLACEHOLDERS.get(obj.kind, ())
        return ", ".join("{%s}" % name for name in names) or "Ninguno"

    @admin.display(description="Para avisar ahora")
    def due_now(self, obj):
        if obj.kind not in obj.SCHEDULED:
            return "Sale en el momento"
        return f"{len({item[0] for item in services.due(obj)})} persona(s)"

    @admin.action(description="Enviar ahora los que corresponden")
    def send_now(self, request, queryset):
        if not firebase.is_configured():
            self.message_user(request, NOT_READY, messages.ERROR)
            return
        for notice in queryset:
            if notice.kind not in notice.SCHEDULED:
                self.message_user(
                    request,
                    f"«{notice}» sale solo, en el momento en que pasa.",
                    messages.WARNING,
                )
                continue
            self.message_user(
                request, f"«{notice}»: {services.send_due(notice)} aviso(s).",
            )


class MessageForm(forms.ModelForm):
    zone = forms.ChoiceField(label="Zona", required=False)

    class Meta:
        model = Message
        fields = (
            "title", "body", "audience", "zone", "user", "destination", "cafe",
            "push", "show_until",
        )
        widgets = {**TEXT_WIDGETS, "show_until": AdminDateWidget}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "zone" not in self.fields:
            return
        zones = (
            Device.objects.filter(news=True).exclude(zone="")
            .values_list("zone").annotate(total=Count("id")).order_by("zone")
        )
        choices = [("", "---------")]
        choices += [(zone, f"{zone} ({total})") for zone, total in zones]
        current = self.instance.zone
        if current and current not in dict(choices):
            choices.append((current, f"{current} (0)"))
        self.fields["zone"].choices = choices
        self.fields["zone"].help_text = "Entre paréntesis, los celulares."


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    form = MessageForm
    change_form_template = "admin/notifications/message_form.html"
    list_display = (
        "title", "audience", "state", "result", "opens", "created_at",
    )
    list_filter = ("audience",)
    search_fields = ("title", "body")
    autocomplete_fields = ("user", "cafe")
    actions = ("remove_from_app", "return_to_app")

    @admin.action(description="Quitar de la app")
    def remove_from_app(self, request, queryset):
        total = queryset.update(hidden=True)
        self.message_user(request, f"{total} mensaje(s) quitados de la app.")

    @admin.action(description="Volver a mostrar en la app")
    def return_to_app(self, request, queryset):
        total = queryset.update(hidden=False)
        self.message_user(request, f"{total} mensaje(s) visibles en la app.")

    def get_queryset(self, request):
        status = Delivery.Status
        return super().get_queryset(request).annotate(
            total=Count("deliveries"),
            ok=Count("deliveries", filter=Q(deliveries__status=status.SENT)),
            waiting=Count(
                "deliveries", filter=Q(deliveries__status=status.PENDING),
            ),
        )

    # Lo enviado queda como historial: ni se edita ni se borra.
    def has_change_permission(self, request, obj=None):
        if obj and obj.sent_at:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.sent_at:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        # El borrado en grupo se saltea la protección de los enviados.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def changelist_view(self, request, extra_context=None):
        if not firebase.is_configured():
            messages.warning(request, NOT_READY)
        return super().changelist_view(request, extra_context)

    @admin.display(description="Estado")
    def state(self, obj):
        if not obj.sent_at:
            return "Borrador"
        return "Quitado de la app" if obj.hidden else "Enviado"

    @admin.display(description="Al celular")
    def result(self, obj):
        if not obj.sent_at:
            return "—"
        if not obj.push:
            return "Solo en la app"
        text = f"{obj.ok} de {obj.total}"
        return f"{text} (faltan {obj.waiting})" if obj.waiting else text

    def get_urls(self):
        return [
            path(
                "<int:pk>/enviar/",
                self.admin_site.admin_view(self.send_view),
                name="notifications_message_send",
            ),
        ] + super().get_urls()

    def _next(self, request, obj):
        if "_review" not in request.POST:
            return None
        return HttpResponseRedirect(
            reverse("admin:notifications_message_send", args=[obj.pk])
        )

    def response_add(self, request, obj, post_url_continue=None):
        return self._next(request, obj) or super().response_add(
            request, obj, post_url_continue,
        )

    def response_change(self, request, obj):
        return self._next(request, obj) or super().response_change(
            request, obj,
        )

    def send_view(self, request, pk):
        message = get_object_or_404(Message, pk=pk)
        change_list = "admin:notifications_message_changelist"

        # Un mensaje enviado ya no se puede cambiar, pero sí continuar.
        if not super().has_change_permission(request):
            return redirect(change_list)

        needs_firebase = message.push or "test" in request.POST

        if request.method == "POST":
            if needs_firebase and not firebase.is_configured():
                messages.error(request, NOT_READY)
            elif "continue" in request.POST and message.sent_at:
                services.start(Q(message=message))
                messages.success(request, "Sigue el envío de los que faltaban.")
                return redirect(change_list)
            elif message.sent_at:
                messages.warning(request, "Este mensaje ya se había enviado.")
                return redirect(change_list)
            elif "test" in request.POST:
                if services.send_test(message, request.user):
                    messages.success(
                        request, "Listo: te tiene que llegar en unos segundos.",
                    )
                else:
                    messages.warning(
                        request,
                        "No encontré tu celular. Abrí la app con la cuenta "
                        f"{request.user.email or request.user} y aceptá las "
                        "notificaciones.",
                    )
            elif "send" in request.POST:
                count = services.send_message(message, request.user)
                if count is not None:
                    text = "Ya se ve en la app."
                    if message.push:
                        text += f" Enviando a {count} celular(es)."
                    messages.success(request, text)
                return redirect(change_list)
            return redirect("admin:notifications_message_send", pk=pk)

        devices = services.recipients(message)
        return render(
            request, "admin/notifications/message_send.html",
            {
                **self.admin_site.each_context(request),
                "title": "Revisar y enviar",
                "opts": self.opts,
                "message": message,
                "people": people(devices),
                "devices": devices.count(),
                "ready": firebase.is_configured() or not message.push,
                "not_ready": NOT_READY,
                "waiting": message.deliveries.filter(
                    status=Delivery.Status.PENDING,
                ).count(),
            },
        )


@admin.register(Delivery)
class DeliveryAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "kind_name", "title", "user", "status")
    list_filter = ("status", "kind", "created_at")
    search_fields = ("title", "user__email")
    fields = ("created_at", "kind_name", "title", "body", "user", "status")
    list_select_related = ("user",)

    @admin.display(description="Tipo", ordering="kind")
    def kind_name(self, obj):
        names = dict(AutomaticNotice.Kind.choices)
        names.update(message="Mensaje", test="Prueba")
        return names.get(obj.kind, obj.kind)


@admin.register(Device)
class DeviceAdmin(ReadOnlyAdmin):
    list_display = (
        "platform", "user", "zone", "personal", "news", "last_seen_at",
    )
    list_filter = ("platform", "personal", "news", "zone")
    search_fields = ("user__email", "zone")
    # El identificador permite enviarle avisos: no se muestra.
    fields = list_display + ("created_at",)
    list_select_related = ("user",)
