import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone
from django.utils.functional import cached_property


class Survey(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Borrador"
        ACTIVE = "active", "Activa"
        PAUSED = "paused", "Pausada"
        CLOSED = "closed", "Cerrada"

    title = models.CharField("Título", max_length=180)
    introduction = models.TextField("Introducción")
    status = models.CharField("Estado", max_length=10, choices=Status.choices, default=Status.DRAFT)
    allow_edit = models.BooleanField("Permitir editar la respuesta", default=False)
    frozen_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        verbose_name = "encuesta"
        verbose_name_plural = "encuestas"

    def __str__(self):
        return self.title

    @cached_property
    def questions_locked(self):
        return self.frozen_at is not None or Submission.objects.filter(public_survey__survey_id=self.pk).exists()


class Question(models.Model):
    class Kind(models.TextChoices):
        SINGLE = "single", "Opción única"
        MULTIPLE = "multiple", "Selección múltiple"
        TEXT = "text", "Texto libre"

    survey = models.ForeignKey(Survey, on_delete=models.CASCADE, related_name="questions")
    position = models.PositiveSmallIntegerField("Posición", validators=[MinValueValidator(1)])
    label = models.CharField("Pregunta", max_length=300)
    kind = models.CharField("Tipo", max_length=10, choices=Kind.choices)
    required = models.BooleanField("Obligatoria", default=True)

    class Meta:
        ordering = ("position", "pk")
        constraints = [models.UniqueConstraint(fields=("survey", "position"), name="surveys_question_position")]
        verbose_name = "pregunta"

    def __str__(self):
        return f"{self.position}. {self.label}"


class Option(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="options")
    position = models.PositiveSmallIntegerField("Posición", validators=[MinValueValidator(1)])
    label = models.CharField("Opción", max_length=180)

    class Meta:
        ordering = ("position", "pk")
        constraints = [models.UniqueConstraint(fields=("question", "position"), name="surveys_option_position")]
        verbose_name = "opción"
        verbose_name_plural = "opciones"


class Preference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="survey_preference")
    allowed = models.BooleanField(default=False)
    # A change of address requires the user to opt in again.
    address_digest = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class Campaign(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Borrador"
        QUEUED = "queued", "Programada / en cola"
        PAUSED = "paused", "Pausada"
        FINISHED = "finished", "Cola finalizada"

    class Audience(models.TextChoices):
        ALL = "all", "Cuentas elegibles"
        NON_OWNERS = "non_owners", "Cuentas que no son dueñas"

    class Mode(models.TextChoices):
        BULK = "bulk", "Audiencia completa"
        MANUAL = "manual", "Lotes manuales"

    class Activity(models.TextChoices):
        ANY = "any", "Cualquier actividad"
        ACTIVE = "active", "Con actividad observada"
        INACTIVE = "inactive", "Sin actividad observada"

    survey = models.ForeignKey(Survey, on_delete=models.PROTECT, related_name="campaigns")
    name = models.CharField("Nombre interno", max_length=140)
    subject = models.CharField("Asunto", max_length=180, validators=[RegexValidator(r"^[^\r\n]+\Z")])
    body = models.TextField("Mensaje", max_length=8000)
    status = models.CharField("Estado", max_length=10, choices=Status.choices, default=Status.DRAFT)
    mode = models.CharField("Modo de envío", max_length=10, choices=Mode.choices, default=Mode.BULK, editable=False)
    audience = models.CharField("Destinatarios", max_length=15, choices=Audience.choices, default=Audience.ALL)
    activity = models.CharField("Actividad", max_length=10, choices=Activity.choices, default=Activity.ANY)
    activity_days = models.PositiveSmallIntegerField("Ventana de actividad (días)", default=30,
                                                     validators=[MinValueValidator(1), MaxValueValidator(365)])
    registered_from = models.DateField("Altas desde", blank=True, null=True)
    registered_to = models.DateField("Altas hasta", blank=True, null=True)
    scheduled_for = models.DateTimeField("Programada para", null=True, blank=True)
    expires_days = models.PositiveSmallIntegerField("Vigencia de invitación (días)", default=14,
                                                   validators=[MinValueValidator(1), MaxValueValidator(90)])
    started_at = models.DateTimeField(editable=False, null=True)
    audience_ready_at = models.DateTimeField(editable=False, null=True)

    class Meta:
        verbose_name = "campaña"
        verbose_name_plural = "campañas"

    def clean(self):
        if self.registered_from and self.registered_to and self.registered_from > self.registered_to:
            raise ValidationError({"registered_to": "Elegí una fecha igual o posterior a Altas desde."})
        if self.registered_to and self.registered_to.year == 9999:
            raise ValidationError({"registered_to": "Elegí una fecha de alta válida."})

    def __str__(self):
        return self.name


class PublicSurvey(models.Model):
    survey = models.OneToOneField(Survey, on_delete=models.PROTECT, related_name="public_channel")
    slug = models.SlugField(max_length=32, unique=True)
    is_open = models.BooleanField("Aceptar respuestas públicas", default=False)

    class Meta:
        verbose_name = "encuesta pública"
        verbose_name_plural = "encuestas públicas"

    def __str__(self):
        return self.survey.title


class SurveyOptOut(models.Model):
    address_digest = models.CharField(max_length=64, primary_key=True)
    email = models.EmailField("Dirección", blank=True, db_index=True)
    blocked = models.BooleanField("Baja vigente", default=True)
    unsubscribed_at = models.DateTimeField("Fecha de baja")
    resubscribed_at = models.DateTimeField("Fecha de nueva suscripción", null=True, blank=True)

    class Meta:
        verbose_name = "baja de encuestas"
        verbose_name_plural = "bajas de encuestas"


class Submission(models.Model):
    class Segment(models.TextChoices):
        ACTIVE = "active", "Con actividad observada"
        UNOBSERVED = "unobserved", "Sin actividad observada"

    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="submissions", null=True, blank=True)
    public_survey = models.ForeignKey(
        PublicSurvey, on_delete=models.PROTECT, related_name="submissions", null=True, blank=True,
    )
    test_message = models.OneToOneField(
        "TestMessage", on_delete=models.CASCADE, related_name="submission", null=True, blank=True,
    )
    segment = models.CharField(max_length=12, choices=Segment.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(campaign__isnull=False, public_survey__isnull=True, test_message__isnull=True)
                       | models.Q(campaign__isnull=True, public_survey__isnull=False, test_message__isnull=True, segment="")
                       | models.Q(campaign__isnull=True, public_survey__isnull=True, test_message__isnull=False, segment="")),
            name="surveys_submission_has_one_channel",
        )]
        indexes = [models.Index(fields=("created_at",), name="surveys_submission_date_idx")]


class Answer(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="answers")
    question = models.ForeignKey(Question, on_delete=models.PROTECT)
    options = models.ManyToManyField(Option, blank=True, related_name="answers")
    text = models.CharField(max_length=2000, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("submission", "question"), name="surveys_unique_answer")]


class Invitation(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        SENDING = "sending", "Solicitado"
        RETRY = "retry", "Reintento pendiente"
        ACCEPTED = "accepted", "Aceptado por correo"
        FAILED = "failed", "Error definitivo"
        UNKNOWN = "unknown", "Aceptación sin confirmar"
        SKIPPED = "skipped", "Excluido antes de enviar"

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="invitations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    submission = models.OneToOneField(Submission, on_delete=models.SET_NULL, null=True, blank=True)
    segment = models.CharField(max_length=12, choices=Submission.Segment.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    address_digest = models.CharField(max_length=64)
    recipient_email = models.EmailField(blank=True, editable=False)
    token_digest = models.CharField(max_length=64, unique=True, null=True)
    expires_at = models.DateTimeField(null=True)
    available_at = models.DateTimeField(default=timezone.now)
    claimed_at = models.DateTimeField(null=True)
    accepted_at = models.DateTimeField(null=True)
    delivered_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("campaign", "user"), name="surveys_unique_invitation"),
            models.UniqueConstraint(fields=("campaign", "address_digest"), name="surveys_unique_destination"),
        ]
        indexes = [models.Index(fields=("campaign", "status", "available_at"))]


class ManualBatch(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="manual_batches")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ManualSelection(models.Model):
    class Outcome(models.TextChoices):
        QUEUED = "queued", "Encolada"
        EXCLUDED = "excluded", "Excluida"
        DUPLICATE = "duplicate", "Duplicado evitado"

    batch = models.ForeignKey(ManualBatch, on_delete=models.CASCADE, related_name="selections")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    invitation = models.OneToOneField(
        Invitation, on_delete=models.SET_NULL, null=True, related_name="manual_selection",
    )
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    reason = models.CharField(max_length=120, blank=True)


class DeliveryAttempt(models.Model):
    class Outcome(models.TextChoices):
        REQUESTED = "requested", "Solicitado"
        ACCEPTED = "accepted", "Aceptado"
        TEMPORARY = "temporary", "Rechazo temporal"
        FAILED = "failed", "Rechazo definitivo"
        UNKNOWN = "unknown", "Aceptación sin confirmar"

    invitation = models.ForeignKey(Invitation, null=True, on_delete=models.SET_NULL, related_name="attempts")
    requested_at = models.DateTimeField(default=timezone.now, db_index=True)
    message_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    outcome = models.CharField(max_length=10, choices=Outcome.choices, default=Outcome.REQUESTED)
    smtp_code = models.PositiveSmallIntegerField(null=True)


class RateBucket(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    expires_at = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)


class SendingBudget(models.Model):
    day = models.DateField(primary_key=True)
    count = models.PositiveIntegerField(default=0)


class TestMessage(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="test_messages")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    requested_at = models.DateTimeField(default=timezone.now)
    claimed_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=10, choices=DeliveryAttempt.Outcome.choices, blank=True)
    is_live = models.BooleanField(default=False)
    recipient_email = models.EmailField(blank=True)
    token_digest = models.CharField(max_length=64, unique=True, null=True)
    expires_at = models.DateTimeField(null=True)
    smtp_code = models.PositiveSmallIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("campaign", "requested_by"), condition=models.Q(claimed_at__isnull=True),
                                    name="surveys_one_queued_test"),
            models.UniqueConstraint(fields=("campaign",), condition=models.Q(is_live=True),
                                    name="surveys_one_live_test"),
        ]
