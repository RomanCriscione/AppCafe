import csv
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from surveys.models import DeliveryAttempt, Invitation


class Command(BaseCommand):
    help = "Registra eventos de entrega ya verificados en el proveedor. No envía correos."

    def add_arguments(self, parser):
        parser.add_argument("file", type=Path)

    def handle(self, *args, **options):
        count = 0
        try:
            with options["file"].open(encoding="utf-8-sig", newline="") as source, transaction.atomic():
                rows = csv.DictReader(source)
                if rows.fieldnames != ["message_id", "delivered_at"]:
                    raise CommandError("El CSV debe contener solo message_id,delivered_at.")
                for number, row in enumerate(rows, 1):
                    if number > 1000:
                        raise CommandError("Usá lotes de hasta 1000 entregas.")
                    identifier, _, domain = (row["message_id"] or "").strip("<>").partition("@")
                    try:
                        key = UUID(identifier)
                        delivered = parse_datetime(row["delivered_at"] or "")
                    except (ValueError, OverflowError):
                        raise CommandError(f"Formato inválido en la fila de datos {number}.") from None
                    if (domain != "gogota.ar" or delivered is None or timezone.is_naive(delivered)
                            or delivered > timezone.now() or None in row):
                        raise CommandError(f"Formato inválido en la fila de datos {number}.")
                    attempt = DeliveryAttempt.objects.filter(message_key=key, invitation__isnull=False).first()
                    if not attempt or attempt.outcome not in (
                        DeliveryAttempt.Outcome.ACCEPTED, DeliveryAttempt.Outcome.UNKNOWN,
                    ) or delivered < attempt.requested_at.replace(microsecond=0):
                        raise CommandError(f"No hay un intento conciliable en la fila de datos {number}.")
                    count += Invitation.objects.filter(pk=attempt.invitation_id, delivered_at__isnull=True).update(
                        delivered_at=delivered,
                    )
        except (OSError, UnicodeError, csv.Error):
            raise CommandError("No se pudo leer el CSV de entregas.") from None
        self.stdout.write(f"Entregas confirmadas nuevas: {count}")
