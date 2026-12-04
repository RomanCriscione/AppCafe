import csv
from contextlib import closing
from tempfile import SpooledTemporaryFile

from django.http import FileResponse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from reviews.models import Cafe, UserCoupon, UserRewardUnlock

from .locations import validated_location
from .metrics import (
    COHORT_WINDOWS, METRICS, REGISTRATIONS, SERIES_COLUMNS, cafe_snapshot,
    cohort_totals, engagement, location_totals, month_end, month_totals,
)

MAX_EXPORT_ROWS = 50_000
MAX_EXPORT_BYTES = 8 * 1024 * 1024
EVENT_METRICS = tuple(metric for metric in METRICS if metric is not REGISTRATIONS and metric.key != "check_ins_validos")


class ExportLimitExceeded(Exception):
    pass


def pseudonym(entity, pk):
    if pk is None:
        return ""
    digest = salted_hmac(f"gota.stats.v1.{entity}", str(pk), algorithm="sha256").hexdigest()
    return f"{entity}_{digest}"


def safe_cell(value):
    if not isinstance(value, str):
        return value
    candidate = value.lstrip("\ufeff \t\r\n\v\f")
    if value.startswith(("\t", "\r", "\n")) or candidate.startswith(tuple("=+-@＝＋－＠")):
        return "'" + value
    return value


class CsvBuffer:
    def write(self, value):
        return value


def csv_download(filename, rows):
    # Finish validation before sending any download headers. Large results
    # use a temporary file and are never held in application memory.
    contents = SpooledTemporaryFile(max_size=256 * 1024, mode="w+b")
    writer = csv.writer(CsvBuffer())
    try:
        contents.write(b"\xef\xbb\xbf")
        with closing(rows):
            for index, row in enumerate(rows):
                if index > MAX_EXPORT_ROWS:
                    raise ExportLimitExceeded
                line = writer.writerow(safe_cell(value) for value in row).encode("utf-8")
                if contents.tell() + len(line) > MAX_EXPORT_BYTES:
                    raise ExportLimitExceeded
                contents.write(line)
        contents.seek(0)
        response = FileResponse(contents, as_attachment=True, filename=f"gota-{filename}.csv",
                                content_type="text/csv; charset=utf-8")
    except BaseException:
        contents.close()
        raise
    response["X-Content-Type-Options"] = "nosniff"
    return response


def local_timestamp(value):
    return timezone.localtime(value).isoformat(timespec="seconds")


def signup_rows(period):
    yield "usuario", "fecha_alta"
    records = REGISTRATIONS.during(period.start, period.end).values_list("pk", "date_joined")
    if records[:MAX_EXPORT_ROWS + 1].count() > MAX_EXPORT_ROWS:
        raise ExportLimitExceeded
    for pk, joined in records.iterator():
        yield pseudonym("usuario", pk), local_timestamp(joined)


def event_rows(period):
    yield "evento", "fecha", "usuario", "cafeteria", "cupon", "beneficio", "detalle"
    remaining = MAX_EXPORT_ROWS
    for metric in EVENT_METRICS:
        remaining -= metric.during(period.start, period.end)[:remaining + 1].count()
        if remaining < 0:
            raise ExportLimitExceeded

    for metric in EVENT_METRICS:
        fields = [metric.timestamp]
        coupon_fields = {
            UserCoupon: ("pk", "reward_id"),
            UserRewardUnlock: ("coupon_id", "coupon__reward_id"),
        }.get(metric.model, ())
        if metric.model is not Cafe:
            fields.append("user_id")
        if metric.cafe:
            fields.append(metric.cafe)
        fields.extend(coupon_fields)
        if metric.detail:
            fields.append(metric.detail)
        for timestamp, *values in metric.during(period.start, period.end).values_list(*fields).iterator():
            user = values.pop(0) if metric.model is not Cafe else None
            cafe = values.pop(0) if metric.cafe else None
            coupon = values.pop(0) if coupon_fields else None
            benefit = values.pop(0) if coupon_fields else None
            detail = values[0] if values else None
            if metric.model is UserRewardUnlock and detail not in UserRewardUnlock.UnlockType.values:
                detail = None
            yield (
                metric.key, local_timestamp(timestamp), pseudonym("usuario", user), pseudonym("cafeteria", cafe),
                pseudonym("cupon", coupon), pseudonym("beneficio", benefit), detail,
            )


def monthly_rows(period):
    rows = month_totals(period)
    engagement(period, monthly=rows)
    keys = [key for key, _ in SERIES_COLUMNS]
    yield "mes", "desde", "hasta", *keys
    for month, values in rows.items():
        yield month, max(month, period.first), min(month_end(month), period.last), *(values[key] for key in keys)


def cohort_rows(period):
    rows = cohort_totals(period)
    engagement(period, cohorts=rows)
    yield "cohorte", "altas", "ventana", "usuarios_observados", "usuarios_elegibles", "porcentaje"
    for month, cohort in rows.items():
        for key, _, _, _ in COHORT_WINDOWS:
            observed, eligible = cohort["windows"][key]
            yield month, cohort["registered"], key, observed, eligible, rate(observed, eligible)


def rate(observed, eligible):
    return round(100 * observed / eligible, 1) if eligible else None


def location_rows(period):
    yield "provincia", "localidad", "cafeterias", "cafeterias_con_beneficios_activos"
    for row in location_totals(period.now):
        yield row["province"], row["location"], row["total"], row["active"]


def cafe_rows(period):
    yield "cafeteria", "provincia", "localidad", "fecha_alta", "con_beneficio_activo"
    cafes = cafe_snapshot(period.now).values_list("pk", "province", "location", "created_at", "has_active_reward")
    for pk, province, location, created, active in cafes.iterator():
        province, location = validated_location(province, location)
        yield pseudonym("cafeteria", pk), province, location, local_timestamp(created), active


EXPORTS = {
    "mensual": ("Serie mensual", monthly_rows),
    "cohortes": ("Cohortes", cohort_rows),
    "usuarios": ("Altas de usuarios", signup_rows),
    "eventos": ("Eventos observados y del programa", event_rows),
    "ubicaciones": ("Ubicaciones (actual)", location_rows),
    "cafeterias": ("Catálogo de cafeterías (actual)", cafe_rows),
}
