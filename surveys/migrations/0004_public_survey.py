import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def open_initial_public_survey(apps, schema_editor):
    alias = schema_editor.connection.alias
    Survey = apps.get_model("surveys", "Survey")
    PublicSurvey = apps.get_model("surveys", "PublicSurvey")
    survey = Survey.objects.using(alias).get(
        title="Ayudanos a mejorar Gota", campaigns__name="Primera encuesta de Gota",
    )
    PublicSurvey.objects.using(alias).create(survey=survey, slug="mejorar-gota", is_open=True)


def remove_initial_public_survey(apps, schema_editor):
    alias = schema_editor.connection.alias
    Submission = apps.get_model("surveys", "Submission")
    if Submission.objects.using(alias).filter(public_survey__isnull=False).exists():
        raise IrreversibleError("Ya existen respuestas públicas. Cerrá el canal y conservá el esquema.")
    apps.get_model("surveys", "PublicSurvey").objects.using(alias).filter(slug="mejorar-gota").delete()


class Migration(migrations.Migration):
    dependencies = [("surveys", "0003_manual_batches")]

    operations = [
        migrations.CreateModel(
            name="PublicSurvey",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("slug", models.SlugField(max_length=32, unique=True)),
                ("is_open", models.BooleanField(default=False, verbose_name="Aceptar respuestas públicas")),
                ("survey", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                               related_name="public_channel", to="surveys.survey")),
            ],
            options={"verbose_name": "encuesta pública", "verbose_name_plural": "encuestas públicas"},
        ),
        migrations.AlterField(
            model_name="submission", name="campaign",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="submissions", to="surveys.campaign"),
        ),
        migrations.AlterField(
            model_name="submission", name="segment",
            field=models.CharField(blank=True, max_length=12, choices=[
                ("active", "Con actividad observada"), ("unobserved", "Sin actividad observada"),
            ]),
        ),
        migrations.AddField(
            model_name="submission", name="public_survey",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="submissions", to="surveys.publicsurvey"),
        ),
        migrations.AddConstraint(
            model_name="submission",
            constraint=models.CheckConstraint(
                condition=(models.Q(campaign__isnull=False, public_survey__isnull=True)
                           | models.Q(campaign__isnull=True, public_survey__isnull=False, segment="")),
                name="surveys_submission_has_one_channel",
            ),
        ),
        migrations.AddIndex(
            model_name="submission",
            index=models.Index(fields=["created_at"], name="surveys_submission_date_idx"),
        ),
        migrations.RunPython(open_initial_public_survey, remove_initial_public_survey),
    ]
