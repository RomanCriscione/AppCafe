from django.core.management.base import BaseCommand

from notifications.models import AutomaticNotice
from notifications.services import due, send_due


class Command(BaseCommand):
    help = "Avisos con fecha (cupones por vencer y beneficios sin elegir)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--enviar", action="store_true",
            help="Sin esto, solo muestra cuántos saldrían.",
        )

    def handle(self, *args, **options):
        for notice in AutomaticNotice.objects.filter(
            is_active=True, kind__in=AutomaticNotice.SCHEDULED,
        ):
            total = send_due(notice) if options["enviar"] else len(due(notice))
            self.stdout.write(f"{notice}: {total}")
