"""Notificaciones al celular: quién las recibe, qué dicen y qué se envió."""
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Destination(models.TextChoices):
    HOME = "home", "Inicio de la app"
    GOTAS = "gotas", "Mis Gotas"
    CAFE = "cafe", "Una cafetería"


class Device(models.Model):
    """Un celular con la app instalada y permiso para recibir avisos."""

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iPhone"

    token = models.CharField("Identificador", max_length=512, unique=True)
    platform = models.CharField(
        "Sistema", max_length=10, choices=Platform.choices,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        null=True, blank=True, related_name="devices", verbose_name="Usuario",
    )
    # Solo el nombre de la zona: la ubicación exacta no se guarda.
    zone = models.CharField("Zona", max_length=100, blank=True, db_index=True)
    personal = models.BooleanField(
        "Avisos de su cuenta", default=True,
        help_text="Cupones, Gotas y respuestas a reseñas.",
    )
    news = models.BooleanField(
        "Novedades", default=True, help_text="Mensajes que escribís vos.",
    )
    created_at = models.DateTimeField("Registrado", auto_now_add=True)
    last_seen_at = models.DateTimeField("Última vez que abrió", auto_now=True)

    class Meta:
        verbose_name = "Celular"
        verbose_name_plural = "Celulares"
        ordering = ["-last_seen_at"]

    def __str__(self):
        return f"{self.get_platform_display()} · {self.user or 'Sin cuenta'}"


class AutomaticNotice(models.Model):
    """Aviso que sale solo cuando pasa algo. El texto se edita en el Admin."""

    class Kind(models.TextChoices):
        COUPON_EXPIRING = "coupon_expiring", "Cupón por vencer"
        REWARD_PENDING = "reward_pending", "Beneficio sin elegir"
        GOTAS_APPROVED = "gotas_approved", "Gotas aprobadas"
        OWNER_REPLY = "owner_reply", "La cafetería respondió tu reseña"
        NEW_REVIEW = "new_review", "Reseña nueva (para dueños)"
        VISIT_REMINDER = "visit_reminder", "¿Ya fuiste? (guardó en Quiero ir)"

    # Datos que se pueden usar en el texto de cada aviso.
    PLACEHOLDERS = {
        Kind.COUPON_EXPIRING: ("cafeteria", "beneficio", "vence"),
        Kind.REWARD_PENDING: (),
        Kind.GOTAS_APPROVED: ("cafeteria", "gotas"),
        Kind.OWNER_REPLY: ("cafeteria",),
        Kind.NEW_REVIEW: ("cafeteria", "estrellas"),
        Kind.VISIT_REMINDER: ("cafeteria",),
    }
    # Los que dependen de una fecha y no de algo que acaba de pasar.
    SCHEDULED = (
        Kind.COUPON_EXPIRING, Kind.REWARD_PENDING, Kind.VISIT_REMINDER,
    )

    kind = models.CharField(
        "Aviso", max_length=30, choices=Kind.choices, unique=True,
    )
    title = models.CharField("Título", max_length=65)
    body = models.CharField("Texto", max_length=180)
    is_active = models.BooleanField(
        "Automático", default=False,
        help_text="Prendido: sale solo. Apagado: no sale.",
    )
    days = models.PositiveSmallIntegerField(
        "Días", null=True, blank=True,
        help_text=(
            "Cupón por vencer: cuántos días antes avisar. "
            "Beneficio sin elegir y ¿Ya fuiste?: cuántos días esperar."
        ),
    )
    last_run_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "Aviso automático"
        verbose_name_plural = "Avisos automáticos"
        ordering = ["id"]

    def __str__(self):
        return self.get_kind_display()

    def clean(self):
        allowed = self.PLACEHOLDERS.get(self.kind, ())
        used = re.findall(r"{(.*?)}", f"{self.title} {self.body}")
        wrong = [name for name in used if name not in allowed]

        if wrong:
            options = ", ".join("{%s}" % name for name in allowed)
            raise ValidationError(
                f"No conozco {{{wrong[0]}}}. "
                + (f"Podés usar: {options}." if options
                   else "Este aviso no lleva datos entre llaves.")
            )
        if self.kind in self.SCHEDULED and not self.days:
            raise ValidationError({"days": "Poné al menos 1 día."})

    def render(self, **data):
        title, body = self.title, self.body
        for name, value in data.items():
            title = title.replace("{%s}" % name, str(value))
            body = body.replace("{%s}" % name, str(value))
        return title, body


class Message(models.Model):
    """Mensaje que escribe y envía Roma desde el Admin."""

    class Audience(models.TextChoices):
        ALL = "all", "Todos"
        ZONE = "zone", "Una zona"
        OWNERS = "owners", "Dueños de cafeterías"
        ONE = "one", "Una persona"

    title = models.CharField("Título", max_length=65)
    body = models.CharField("Texto", max_length=180)
    audience = models.CharField(
        "¿Para quién?", max_length=10, choices=Audience.choices,
        default=Audience.ALL,
    )
    zone = models.CharField("Zona", max_length=100, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name="Persona",
    )
    destination = models.CharField(
        "Al tocarla, abre", max_length=10, choices=Destination.choices,
        default=Destination.HOME,
    )
    cafe = models.ForeignKey(
        "reviews.Cafe", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name="Cafetería",
    )
    push = models.BooleanField(
        "Avisar también en el celular", default=True,
        help_text="Sin tildar, aparece solo en la campanita de la app.",
    )
    show_until = models.DateField(
        "Mostrar en la app hasta", null=True, blank=True,
        help_text="Para promociones que vencen. Vacío: 60 días.",
    )
    hidden = models.BooleanField(
        "Quitado de la app", default=False, editable=False,
    )
    opens = models.PositiveIntegerField(
        "Lo tocaron", default=0, editable=False,
    )
    created_at = models.DateTimeField("Creado", auto_now_add=True)
    sent_at = models.DateTimeField(
        "Enviado", null=True, blank=True, editable=False,
    )
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, editable=False, related_name="+",
        verbose_name="Enviado por",
    )

    class Meta:
        verbose_name = "Mensaje"
        verbose_name_plural = "Mensajes (los escribís vos)"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def clean(self):
        errors = {}
        if self.audience == self.Audience.ZONE and not self.zone:
            errors["zone"] = "Elegí la zona."
        if self.audience == self.Audience.ONE and not self.user_id:
            errors["user"] = "Elegí la persona."
        if self.destination == Destination.CAFE and not self.cafe_id:
            errors["cafe"] = "Elegí la cafetería."
        if errors:
            raise ValidationError(errors)


class InboxItem(models.Model):
    """
    Aviso personal guardado en la campanita de la app. Existe aunque la
    persona no reciba notificaciones en el celular.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="inbox", verbose_name="Usuario",
    )
    kind = models.CharField(max_length=30)
    event = models.CharField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=400)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "-created_at"])]


class Delivery(models.Model):
    """Una notificación a un celular. Es el historial."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        SENDING = "sending", "Sin confirmar"
        SENT = "sent", "Enviada"
        FAILED = "failed", "No se pudo"

    device = models.ForeignKey(
        Device, on_delete=models.SET_NULL, null=True,
        related_name="deliveries", verbose_name="Celular",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        null=True, related_name="+", verbose_name="Usuario",
    )
    message = models.ForeignKey(
        Message, on_delete=models.CASCADE, null=True,
        related_name="deliveries", verbose_name="Mensaje",
    )
    kind = models.CharField("Tipo", max_length=30)
    # Identifica el hecho avisado, para no avisar dos veces lo mismo.
    event = models.CharField(max_length=80)
    title = models.CharField("Título", max_length=200)
    body = models.CharField("Texto", max_length=400)
    data = models.JSONField(default=dict)
    status = models.CharField(
        "Estado", max_length=10, choices=Status.choices,
        default=Status.PENDING,
    )
    created_at = models.DateTimeField("Fecha", auto_now_add=True)

    class Meta:
        verbose_name = "Envío"
        verbose_name_plural = "Historial de envíos"
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["event", "device"], name="unique_event_per_device",
            ),
        ]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return self.title
