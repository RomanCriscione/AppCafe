from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from surveys.models import ManualBatch
from surveys.sending import process_manual_batch, process_queue, process_test, recover_stale


class Command(BaseCommand):
    help = "Procesa un lote de invitaciones a encuestas con el backend de correo configurado."

    def add_arguments(self, parser):
        parser.add_argument("--send", action="store_true", help="Autoriza al proceso a solicitar envíos reales.")
        parser.add_argument("--batch-size", type=int, default=10)
        parser.add_argument("--daily-limit", type=int, help="Presupuesto diario UTC disponible para encuestas, de 1 a 200.")
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument("--manual-batch", type=UUID, help="Procesa únicamente el lote manual indicado.")
        scope.add_argument("--test-only", action="store_true", help="Procesa un correo de prueba sin tocar campañas.")

    def handle(self, *args, **options):
        if not options["send"]:
            self.stdout.write("Modo seguro. Sin --send no se solicitan correos.")
            return
        batch, daily = options["batch_size"], options["daily_limit"]
        if not 1 <= batch <= 25 or daily is None or not 1 <= daily <= 200:
            raise CommandError("Indicá un lote de 1 a 25 y un presupuesto diario de 1 a 200.")
        smtp = "django.core.mail.backends.smtp.EmailBackend"
        if settings.EMAIL_BACKEND not in {smtp, "django.core.mail.backends.locmem.EmailBackend"}:
            raise CommandError("Usá SMTP para el envío o el backend en memoria para pruebas.")
        if settings.EMAIL_BACKEND == smtp:
            if settings.DEBUG:
                raise CommandError("El envío SMTP requiere DEBUG=False para proteger el contenido de las invitaciones.")
            if not settings.EMAIL_HOST_USER or not settings.EMAIL_HOST_PASSWORD:
                raise CommandError("El transporte SMTP existente no tiene una cuenta configurada.")
        if options.get("manual_batch") is not None:
            try:
                count = process_manual_batch(options["manual_batch"], batch, daily)
            except ManualBatch.DoesNotExist as exc:
                raise CommandError("El lote manual indicado no existe.") from exc
        elif options.get("test_only"):
            now = timezone.now()
            recover_stale(now, test_only=True)
            count = int(process_test(now, daily))
        else:
            count = process_queue(batch, daily)
        self.stdout.write(f"Registros procesados o revisados en el lote: {count}")
