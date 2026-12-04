from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Informa que el correo de encuestas se envía mediante una acción manual en Django Admin."

    def add_arguments(self, parser):
        # Accept the old options so existing jobs can report their retirement without sending.
        parser.add_argument("--send", action="store_true")
        parser.add_argument("--batch-size", type=int)
        parser.add_argument("--daily-limit", type=int)
        parser.add_argument("--manual-batch")
        parser.add_argument("--test-only", action="store_true")

    def handle(self, *args, **options):
        self.stdout.write("Envío por comando deshabilitado. Usá un lote manual desde Django Admin.")
