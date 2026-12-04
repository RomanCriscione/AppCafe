import csv
import re
from collections import Counter

from django.db.models import Count
from django.http import HttpResponse

from .models import Answer, Invitation, Submission

MIN_SEGMENT_RESPONSES = 5
EMAIL_IN_TEXT = re.compile(r"""[^\s<>()\[\],;:"'@]+@[^\s<>()\[\],;:"'@]+""")


def display_response(text):
    return EMAIL_IN_TEXT.sub("[correo omitido]", text)


def public_question_totals(channel):
    answers = Answer.objects.filter(submission__public_survey=channel).order_by()
    questions = dict(answers.values_list("question_id").annotate(total=Count("pk")))
    options = dict(answers.filter(options__isnull=False).values_list("options").annotate(total=Count("pk")))
    return [
        (question, questions.get(question.pk, 0), [(option, options.get(option.pk, 0)) for option in question.options.all()])
        for question in channel.survey.questions.prefetch_related("options")
    ]


def report(campaign):
    status = Counter({
        row["status"]: row["count"]
        for row in campaign.invitations.values("status").annotate(count=Count("pk"))
    })
    segments = Counter({
        row["segment"]: row["count"]
        for row in campaign.submissions.values("segment").annotate(count=Count("pk"))
    })
    responses = sum(segments.values())
    attempted = campaign.invitations.filter(attempts__isnull=False).distinct().count()
    delivered = campaign.invitations.filter(delivered_at__isnull=False).count()
    totals = {
        "Elegibles en la audiencia preparada": sum(status.values()),
        "Invitaciones con solicitud de envío": attempted,
        "Aceptadas por el transporte": status[Invitation.Status.ACCEPTED],
        "Entregas confirmadas": delivered or "Sin datos",
        "Errores definitivos": status[Invitation.Status.FAILED],
        "Aceptación sin confirmar": status[Invitation.Status.UNKNOWN],
        "Reintentos pendientes": status[Invitation.Status.RETRY],
        "Excluidas antes de enviar": status[Invitation.Status.SKIPPED],
        "Pendientes": status[Invitation.Status.PENDING],
        "Solicitudes en curso": status[Invitation.Status.SENDING],
        "Respuestas recibidas": responses,
        "Tasa sobre invitaciones solicitadas": f"{100 * responses / attempted:.1f} %" if attempted else "Sin datos",
    }
    answers = Answer.objects.filter(submission__campaign=campaign).order_by()
    counts = {
        (row["question_id"], row["submission__segment"]): row["count"]
        for row in answers.values("question_id", "submission__segment").annotate(count=Count("pk"))
    }
    choices = {
        (row["options"], row["submission__segment"]): row["count"]
        for row in answers.filter(options__isnull=False).values("options", "submission__segment").annotate(count=Count("pk"))
    }
    visible_segments = (
        list(Submission.Segment.choices)
        if all(segments[key] >= MIN_SEGMENT_RESPONSES for key in Submission.Segment.values) else []
    )

    def group_values(source, resource_id):
        values = [source.get((resource_id, key), 0) for key in Submission.Segment.values]
        return sum(values), values if visible_segments else []

    questions = []
    for question in campaign.survey.questions.prefetch_related("options"):
        total, split = group_values(counts, question.pk)
        options = [(option, *group_values(choices, option.pk)) for option in question.options.all()]
        questions.append((question, total, split, options))
    return totals, visible_segments, questions


def csv_export(campaign):
    _, segments, questions = report(campaign)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="gota-encuesta-resultados.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    response.write("\ufeff")
    writer = csv.writer(response)
    # Only fixed labels, positions and counts cross this boundary. User
    # responses and editable strings cannot become cells or formulas.
    writer.writerow(["pregunta_posicion", "opcion_posicion", "segmento", "cantidad"])
    for question, total, split, options in questions:
        writer.writerow([question.position, "", "total", total])
        for (key, _), count in zip(segments, split):
            writer.writerow([question.position, "", key, count])
        for option, option_total, option_split in options:
            writer.writerow([question.position, option.position, "total", option_total])
            for (key, _), count in zip(segments, option_split):
                writer.writerow([question.position, option.position, key, count])
    return response
