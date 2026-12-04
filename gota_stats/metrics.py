from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from itertools import groupby

from django.contrib.auth import get_user_model
from django.db.models import Case, Count, DurationField, Exists, ExpressionWrapper, F, Max, Min, OuterRef, Q, Sum, When
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone

from reviews.models import (
    Cafe, CafeCheckIn, CafeRelationship, CafeReward, CafeStat, CafeWhisper,
    CafeWhisperReport, Review, ReviewLike, ReviewReport, RewardClaim, UserBlock,
    UserCoupon, UserPointTransaction, UserRewardUnlock,
)

from .locations import validated_location


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    model: type
    timestamp: str = "created_at"
    activity: bool = False
    cafe: str | None = "cafe_id"
    detail: str | None = None
    filters: Q = field(default_factory=Q)

    def records(self):
        return self.model.objects.filter(self.filters).order_by()

    def during(self, start, end):
        return self.records().filter(**{
            f"{self.timestamp}__gte": start, f"{self.timestamp}__lt": end,
        })


REGISTRATIONS = Metric("altas", "Altas", get_user_model(), "date_joined", cafe=None)
METRICS = (
    REGISTRATIONS,
    Metric("resenas", "Reseñas", Review, activity=True),
    Metric("huellas", "Huellas", CafeWhisper, activity=True),
    Metric("listas", "Altas en listas", CafeRelationship, activity=True),
    Metric("likes", "Likes", ReviewLike, activity=True, cafe="review__cafe_id"),
    Metric("check_ins", "Intentos de check-in", CafeCheckIn, activity=True, detail="is_valid"),
    Metric("check_ins_validos", "Check-ins válidos", CafeCheckIn, filters=Q(is_valid=True)),
    Metric("reclamos_visita", "Reclamos de visita", RewardClaim, activity=True),
    Metric("reportes_resenas", "Reportes de reseñas", ReviewReport, activity=True, cafe="review__cafe_id"),
    Metric("reportes_huellas", "Reportes de huellas", CafeWhisperReport, activity=True, cafe="whisper__cafe_id"),
    Metric("bloqueos", "Bloqueos", UserBlock, activity=True, cafe=None),
    Metric("movimientos_puntos", "Movimientos de Gotas", UserPointTransaction, detail="points"),
    Metric("desbloqueos", "Desbloqueos", UserRewardUnlock, "unlocked_at", cafe=None, detail="unlock_type"),
    Metric("beneficios_elegidos", "Beneficios elegidos", UserRewardUnlock, "claimed_at", activity=True,
           cafe="coupon__cafe_id", detail="unlock_type"),
    Metric("cupones_emitidos", "Cupones emitidos", UserCoupon, "obtained_at"),
    Metric("cupones_usados", "Cupones usados", UserCoupon, "used_at"),
    Metric("cupones_vencidos", "Cupones vencidos sin uso", UserCoupon, "expires_at",
           filters=Q(status__in=(UserCoupon.Status.AVAILABLE, UserCoupon.Status.EXPIRED),
                     used_at__isnull=True, expires_at__gte=F("obtained_at"))),
    Metric("cafeterias_nuevas", "Altas de cafeterías", Cafe, cafe="pk"),
)
ACTIVITY = tuple(metric for metric in METRICS if metric.activity)
ACTIVITY_COLUMN = ("actividad_observada", "Usuarios con actividad observada")
VIEWS_COLUMNS = (("vistas_agregadas", "Vistas agregadas"), ("filas_cafeteria_dia", "Filas cafetería-día"))
SERIES_COLUMNS = [(metric.key, metric.label) for metric in METRICS] + [
    ACTIVITY_COLUMN, ("puntos_netos", "Gotas netas"), *VIEWS_COLUMNS,
]
ROLLING_DAYS = (7, 30, 90)
# Calendar days after signup, inclusive at both ends.
COHORT_WINDOWS = (
    ("activacion_d0_6", "Activación D0–6", 0, 6),
    ("retencion_d7_29", "Retención D7–29", 7, 29),
    ("retencion_d30_59", "Retención D30–59", 30, 59),
    ("retencion_d60_89", "Retención D60–89", 60, 89),
)


def midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def month_start(day):
    return day.replace(day=1)


def month_end(day):
    return day.replace(day=monthrange(day.year, day.month)[1])


@dataclass(frozen=True)
class Period:
    first: date
    last: date
    now: datetime

    @property
    def start(self):
        return midnight(self.first)

    @property
    def end(self):
        return min(self.now, midnight(self.last + timedelta(days=1)))

    @property
    def complete_through(self):
        return min(self.last, timezone.localdate(self.now) - timedelta(days=1))


def months(period):
    month = month_start(period.first)
    while month <= period.last:
        yield month
        month = month_end(month) + timedelta(days=1)


def month_totals(period):
    rows = {
        month: dict.fromkeys((key for key, _ in SERIES_COLUMNS), 0)
        for month in months(period)
    }
    for row in rows.values():
        row["vistas_agregadas"] = None

    for metric in METRICS:
        counts = {"total": Count("pk")}
        if metric.model is UserPointTransaction:
            counts["net"] = Sum("points")
        records = metric.during(period.start, period.end)
        groups = records.annotate(month=TruncMonth(metric.timestamp)).values("month").annotate(**counts)
        for group in groups:
            row = rows[group["month"].date()]
            row[metric.key] = group["total"]
            if "net" in group:
                row["puntos_netos"] = group["net"]

    views = (
        CafeStat.objects.filter(date__range=(period.first, period.last)).order_by()
        .annotate(month=TruncMonth("date")).values("month")
        .annotate(total=Sum("views"), records=Count("pk"))
    )
    for group in views:
        rows[group["month"]]["vistas_agregadas"] = group["total"]
        rows[group["month"]]["filas_cafeteria_dia"] = group["records"]
    return rows


def activity_groups(period, *, by_month, include_cohorts, include_rolling):
    first = period.first
    if include_rolling:
        first = min(first, period.last - timedelta(days=max(ROLLING_DAYS) - 1))

    groups = ["user_id"]
    if include_cohorts:
        groups.append("joined_day")
    if by_month:
        groups.append("action_month")
    counts = {"last_day": Max("action_day")}
    if include_cohorts:
        counts.update({
            key: Count("pk", filter=Q(action_age__range=(
                timedelta(days=first_day), timedelta(days=last_day),
            )))
            for key, _, first_day, last_day in COHORT_WINDOWS
        })

    queries = []
    for metric in ACTIVITY:
        records = (
            metric.during(midnight(first), period.end)
            .filter(**{f"{metric.timestamp}__gte": F("user__date_joined")})
            .annotate(action_day=TruncDate(metric.timestamp))
        )
        if by_month:
            records = records.annotate(action_month=TruncMonth("action_day"))
        if include_cohorts:
            age = ExpressionWrapper(F("action_day") - F("joined_day"), output_field=DurationField())
            records = records.annotate(
                joined_day=TruncDate("user__date_joined"),
                action_age=Case(When(user__date_joined__gte=period.start, then=age), output_field=DurationField()),
            )
            if not by_month and not include_rolling:
                records = records.filter(user__date_joined__gte=period.start)
        queries.append(records.values(*groups).annotate(**counts).values_list(*groups, *counts))
    # Each source sends one row per user/month (or per user for the cohort
    # export). Ordering the combined rows lets Python handle one user at a time.
    return queries[0].union(*queries[1:], all=True).order_by("user_id").iterator()


def cohort_totals(period):
    counts = {"registered": Count("pk")}
    counts.update({
        key: Count("pk", filter=Q(date_joined__lt=midnight(
            period.complete_through - timedelta(days=last) + timedelta(days=1)
        )))
        for key, _, _, last in COHORT_WINDOWS
    })
    records = REGISTRATIONS.during(period.start, period.end)
    groups = records.annotate(month=TruncMonth("date_joined")).values("month").annotate(**counts).order_by("month")
    return {
        group["month"].date(): {
            "registered": group["registered"],
            "windows": {key: [0, group[key]] for key, _, _, _ in COHORT_WINDOWS},
        }
        for group in groups
    }


def engagement(period, monthly=None, cohorts=None, *, include_rolling=False):
    rolling = dict.fromkeys(ROLLING_DAYS, 0) if include_rolling else {}
    rolling_first = {days: period.last - timedelta(days=days - 1) for days in rolling}
    complete_through = period.complete_through
    include_cohorts = bool(cohorts)
    by_month = monthly is not None
    if not (by_month or include_cohorts or include_rolling):
        return rolling
    groups = activity_groups(
        period, by_month=by_month, include_cohorts=include_cohorts, include_rolling=include_rolling,
    )
    month_column = 2 if include_cohorts else 1
    last_day_column = month_column + by_month
    for _, records in groupby(groups, key=lambda row: row[0]):
        observed_months = set()
        observed_windows = set()
        latest = date.min
        for record in records:
            last_day = record[last_day_column]
            if last_day > latest:
                latest = last_day
            if by_month and last_day >= period.first:
                observed_months.add(record[month_column])
            if include_cohorts and period.first <= (joined := record[1]) <= period.last:
                window_counts = record[last_day_column + 1:]
                observed_windows.update(
                    key for (key, _, _, last), count in zip(COHORT_WINDOWS, window_counts)
                    if count and joined + timedelta(days=last) <= complete_through
                )
        for month in observed_months:
            monthly[month]["actividad_observada"] += 1
        if observed_windows and (cohort := cohorts.get(month_start(joined))):
            for key in observed_windows:
                cohort["windows"][key][0] += 1
        for days, first in rolling_first.items():
            rolling[days] += latest >= first
    return rolling


def cafe_snapshot(now):
    active_rewards = CafeReward.objects.filter(cafe_id=OuterRef("pk"), is_active=True).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=now),
        Q(valid_until__isnull=True) | Q(valid_until__gte=now),
    )
    return Cafe.objects.annotate(has_active_reward=Exists(active_rewards))


def location_totals(now):
    records = (
        cafe_snapshot(now).values("province", "location")
        .annotate(total=Count("pk"), active=Count("pk", filter=Q(has_active_reward=True)))
        .order_by()
    )
    totals = {}
    for row in records.iterator():
        province, location = validated_location(row["province"], row["location"])
        group = totals.setdefault((province, location), {
            "province": province, "location": location, "total": 0, "active": 0,
        })
        group["total"] += row["total"]
        group["active"] += row["active"]
    return sorted(totals.values(), key=lambda row: (-row["total"], row["province"], row["location"]))


def coverage(period):
    for metric in METRICS:
        first = metric.records().filter(
            **{f"{metric.timestamp}__lt": period.end}
        ).aggregate(first=Min(metric.timestamp))["first"]
        yield metric.label, timezone.localdate(first) if first else None
    yield "Vistas agregadas", CafeStat.objects.filter(date__lte=period.last).aggregate(first=Min("date"))["first"]
