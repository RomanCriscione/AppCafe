from django.db import migrations


QUESTIONS = (
    ("¿Usaste Gota después de registrarte?", "single", (
        "Sí, varias veces.", "Sí, una o dos veces.", "Todavía no la usé.", "No me acuerdo.",
    )),
    ("¿Para qué te interesaría usar Gota?", "multiple", (
        "Descubrir nuevas cafeterías.", "Encontrar cafeterías según mis planes.",
        "Guardar lugares para visitar.", "Acceder a beneficios y descuentos.", "Compartir mis experiencias.",
    )),
    ("¿Qué te impide usar Gota más seguido?", "single", (
        "Me olvido de que existe.", "No encuentro suficientes cafeterías.",
        "No entiendo bien cómo aprovecharla.", "Los beneficios no me interesan o no están cerca.",
        "Tuve problemas técnicos.", "Nada en particular.", "Otro motivo.",
    )),
    ("¿Qué haría que volvieras a usar Gota?", "single", (
        "Más cafeterías cerca de mí.", "Mejores recomendaciones.", "Beneficios en más cafeterías.",
        "Una experiencia más simple.", "Recordatorios de lugares que quiero visitar.", "Otra cosa.",
    )),
    ("¿Qué cambiarías o mejorarías de Gota?", "text", ()),
)


def create_initial_survey(apps, schema_editor):
    alias = schema_editor.connection.alias
    Survey = apps.get_model("surveys", "Survey")
    Question = apps.get_model("surveys", "Question")
    Option = apps.get_model("surveys", "Option")
    Campaign = apps.get_model("surveys", "Campaign")
    survey = Survey.objects.using(alias).create(
        title="Ayudanos a mejorar Gota",
        introduction="Queremos que Gota sea realmente útil para descubrir cafeterías y disfrutar nuevas experiencias. "
                     "Nos ayudaría mucho conocer tu opinión. Son cinco preguntas y responderlas lleva menos de dos minutos.",
        status="draft",
    )
    for position, (label, kind, options) in enumerate(QUESTIONS, 1):
        question = Question.objects.using(alias).create(
            survey=survey, label=label, kind=kind, position=position, required=kind != "text",
        )
        Option.objects.using(alias).bulk_create([
            Option(question=question, position=option_position, label=option)
            for option_position, option in enumerate(options, 1)
        ])
    Campaign.objects.using(alias).create(
        survey=survey, name="Primera encuesta de Gota", subject=survey.title,
        body="Queremos conocer tu experiencia con Gota. Si tenés dos minutos, nos ayudaría mucho leer tu opinión.",
        audience="non_owners", status="draft",
    )


class Migration(migrations.Migration):
    dependencies = [("surveys", "0001_initial")]
    operations = [migrations.RunPython(create_initial_survey)]
