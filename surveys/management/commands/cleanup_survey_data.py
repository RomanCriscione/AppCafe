from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from surveys.rate_limits import purge_expired_buckets


class Command(BaseCommand):
    help = "Elimina únicamente contadores técnicos vencidos del límite de solicitudes de encuestas."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--max-batches", type=int, default=10)

    def handle(self, *args, **options):
        batch_size, max_batches = options["batch_size"], options["max_batches"]
        if not 1 <= batch_size <= 1000 or not 1 <= max_batches <= 50:
            raise CommandError("Indicá un lote de 1 a 1000 y un máximo de 1 a 50 lotes.")

        cutoff = timezone.now()
        deleted = 0
        for _ in range(max_batches):
            count = purge_expired_buckets(cutoff, batch_size)
            deleted += count
            if count < batch_size:
                break
        self.stdout.write(f"Contadores técnicos vencidos eliminados: {deleted}")
