from django.db import migrations

# Arrancan apagados: Roma los revisa y los prende desde el Admin.
NOTICES = [
    ("coupon_expiring", "☕ Tu cupón vence {vence}",
     "{beneficio} en {cafeteria}. ¡No te lo pierdas!", 3),
    ("reward_pending", "🎁 Tenés un beneficio esperándote",
     "Entrá a Mis Gotas y elegí cuál querés aprovechar.", 5),
    ("gotas_approved", "¡Sumaste {gotas} Gotas!",
     "Aprobamos tu visita a {cafeteria}. Mirá cuánto te falta "
     "para tu próximo beneficio.", None),
    ("owner_reply", "{cafeteria} te respondió",
     "Mirá qué le contestaron a tu reseña.", None),
    ("new_review", "Nueva reseña en {cafeteria}",
     "Le pusieron {estrellas} de 5. Entrá a leerla y respondela.", None),
]


def create(apps, schema_editor):
    AutomaticNotice = apps.get_model("notifications", "AutomaticNotice")
    for kind, title, body, days in NOTICES:
        AutomaticNotice.objects.get_or_create(
            kind=kind, defaults={"title": title, "body": body, "days": days},
        )


class Migration(migrations.Migration):

    dependencies = [("notifications", "0001_initial")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
