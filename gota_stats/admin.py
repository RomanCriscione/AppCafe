from datetime import date, timedelta

from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.db.models import Count
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_safe
from surveys.models import Submission

from .exports import EXPORTS, MAX_EXPORT_BYTES, MAX_EXPORT_ROWS, ExportLimitExceeded, csv_download, rate
from .metrics import (
    COHORT_WINDOWS, SERIES_COLUMNS, Period, REGISTRATIONS, cohort_totals, coverage,
    engagement, location_totals, month_totals,
)
from .usage import last_messages, phones, usage_rows

PANEL_MONTHS = 12
EXPORT_MONTHS = 24
PANEL_LOCATIONS = 100


class DateRangeForm(forms.Form):
    desde = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    hasta = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    def __init__(self, data, now, *, max_months=PANEL_MONTHS, **kwargs):
        super().__init__(data, **kwargs)
        self.now = now
        self.max_months = max_months

    def clean(self):
        cleaned = super().clean()
        today = timezone.localdate(self.now)
        last = cleaned.get("hasta") or today
        # Reserve space for date arithmetic in the 90-day windows.
        if last < date.min + timedelta(days=365) or last > today:
            self.add_error("hasta", "Ingresá una fecha del año 2 en adelante que no sea futura.")
            return cleaned
        month_index = last.year * 12 + last.month - 1
        first_year, first_month = divmod(month_index - (PANEL_MONTHS - 1), 12)
        default_first = date(first_year, first_month + 1, 1)
        first = cleaned.get("desde") or default_first
        if first < date(1, 1, 2) or first > last:
            self.add_error("desde", "Ingresá una fecha válida que sea anterior o igual a Hasta.")
        elif month_index - (first.year * 12 + first.month - 1) >= self.max_months:
            self.add_error("desde", f"Elegí un período que abarque hasta {self.max_months} meses calendario.")
        else:
            cleaned["period"] = Period(first, last, self.now)
        return cleaned


def superuser_view(view):
    view = require_safe(view)

    @admin.site.admin_view
    def protected(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return protected


@superuser_view
def dashboard(request):
    now = timezone.now()
    form = DateRangeForm(request.GET, now)
    context = {
        **admin.site.each_context(request),
        "title": "Estadísticas de Gota",
        "form": form,
        "export_form": DateRangeForm(None, now, prefix="csv", max_months=EXPORT_MONTHS),
        "exports": [(name, label) for name, (label, _) in EXPORTS.items()],
        "panel_months": PANEL_MONTHS,
        "export_months": EXPORT_MONTHS,
    }
    if not form.is_valid():
        return TemplateResponse(request, "gota_stats/dashboard.html", context, status=400)

    period = form.cleaned_data["period"]
    monthly = month_totals(period)
    cohorts = cohort_totals(period)
    rolling = engagement(period, monthly, cohorts, include_rolling=True)
    locations = location_totals(now)
    survey_totals = Submission.objects.filter(created_at__gte=period.start, created_at__lt=period.end).aggregate(
        public=Count("public_survey"), email=Count("campaign"),
    )
    summary_keys = {
        "altas", "resenas", "huellas", "listas", "likes", "check_ins_validos", "desbloqueos",
        "cupones_emitidos", "cupones_usados", "cupones_vencidos",
    }
    context.update({
        "form": DateRangeForm({"desde": period.first.isoformat(), "hasta": period.last.isoformat()}, now),
        "export_form": DateRangeForm(None, now, prefix="csv", max_months=EXPORT_MONTHS,
                                     initial={"desde": period.first, "hasta": period.last}),
        "period": period,
        "survey_totals": survey_totals,
        "accounts": REGISTRATIONS.records().filter(date_joined__lt=period.end).count(),
        "rolling": rolling.items(),
        "period_totals": [
            (label, sum(row[key] for row in monthly.values()))
            for key, label in SERIES_COLUMNS if key in summary_keys
        ],
        "cohort_labels": [label for _, label, _, _ in COHORT_WINDOWS],
        "cohort_rows": [
            (month, cohort["registered"], [
                (observed, eligible, rate(observed, eligible))
                for observed, eligible in cohort["windows"].values()
            ])
            for month, cohort in cohorts.items()
        ],
        "monthly_labels": [label for _, label in SERIES_COLUMNS],
        "monthly_rows": [(month, [values[key] for key, _ in SERIES_COLUMNS]) for month, values in monthly.items()],
        "locations": locations[:PANEL_LOCATIONS],
        "location_count": len(locations),
        "coverage": coverage(period),
    })
    return TemplateResponse(request, "gota_stats/dashboard.html", context)


@superuser_view
def usage(request):
    return TemplateResponse(request, "gota_stats/usage.html", {
        **admin.site.each_context(request),
        "title": "Qué funciona",
        "groups": usage_rows(),
        "phones": phones(),
        "last_messages": last_messages(),
    })


@superuser_view
def export(request, dataset):
    if dataset not in EXPORTS:
        raise Http404
    prefix = "csv" if "csv-desde" in request.GET or "csv-hasta" in request.GET else None
    form = DateRangeForm(request.GET, timezone.now(), max_months=EXPORT_MONTHS, prefix=prefix)
    if not form.is_valid():
        errors = " ".join(message for messages in form.errors.values() for message in messages)
        return HttpResponseBadRequest(errors, content_type="text/plain; charset=utf-8")
    _, rows = EXPORTS[dataset]
    try:
        return csv_download(dataset, rows(form.cleaned_data["period"]))
    except ExportLimitExceeded:
        limit = f"La exportación supera el límite de {MAX_EXPORT_ROWS:,} filas o {MAX_EXPORT_BYTES // (1024 * 1024)} MiB."
        limit = limit.replace(",", ".")
        hint = ("La descarga de catálogo incluye el estado actual y no se filtra por fechas."
                if dataset in {"ubicaciones", "cafeterias"} else "Reducí el período y volvé a intentar.")
        return HttpResponse(f"{limit} {hint}", status=413, content_type="text/plain; charset=utf-8")


urlpatterns = [
    path("", dashboard, name="dashboard"),
    path("uso/", usage, name="usage"),
    path("csv/<slug:dataset>/", export, name="export"),
]
