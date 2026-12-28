from django.core.management.base import BaseCommand
from django.db import transaction

from reviews.models import Cafe
from reviews.utils.localities import SAN_NICOLAS, canonical_locality


class Command(BaseCommand):
    help = "Unifica las localidades. Sin --aplicar solo muestra los cambios."

    def add_arguments(self, parser):
        parser.add_argument(
            "--aplicar",
            action="store_true",
            help="Guarda los cambios. Sin esta opción no modifica nada.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        total = 0

        for cafe in Cafe.objects.order_by("location", "id"):
            location = canonical_locality(
                cafe.location, cafe.province, cafe.latitude, cafe.longitude,
            )
            # El barrio de San Nicolás siempre es de CABA.
            province = "CABA" if location == SAN_NICOLAS else cafe.province

            if (location, province) == (cafe.location, cafe.province):
                continue

            total += 1
            self.stdout.write(
                f"#{cafe.id} {cafe.name}: "
                f"{cafe.location} ({cafe.province or 'sin provincia'}) -> "
                f"{location} ({province or 'sin provincia'})"
            )

            if options["aplicar"]:
                Cafe.objects.filter(pk=cafe.pk).update(
                    location=location, province=province,
                )

        if options["aplicar"]:
            self.stdout.write(f"Listo: {total} cafeterías corregidas.")
        else:
            self.stdout.write(
                f"{total} cafeterías para corregir. No se guardó nada. "
                "Para aplicarlo: python manage.py unificar_zonas --aplicar"
            )
