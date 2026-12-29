from django.db import migrations


def create(apps, schema_editor):
    # Arranca apagado, como los demás.
    apps.get_model("notifications", "AutomaticNotice").objects.get_or_create(
        kind="visit_reminder",
        defaults={
            "title": "¿Ya fuiste a {cafeteria}?",
            "body": "Contanos cómo te fue y para qué plan lo recomendás. "
                    "Le sirve a otros para elegir.",
            "days": 7,
        },
    )


class Migration(migrations.Migration):

    dependencies = [("notifications", "0004_uso")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
