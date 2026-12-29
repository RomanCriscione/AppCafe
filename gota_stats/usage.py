"""Qué funciona: uso de la app, últimos días contra los anteriores."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Sum
from django.utils import timezone

from core.models import DailyCount
from notifications.models import AutomaticNotice, Device, Message
from reviews.models import CafeRelationship, Review, UserCoupon


def _by_date(queryset, field):
    return lambda first, last: queryset.filter(
        **{f"{field}__date__gte": first, f"{field}__date__lte": last},
    ).count()


def _counter(name):
    return lambda first, last: DailyCount.objects.filter(
        name=name, day__gte=first, day__lte=last,
    ).aggregate(total=Sum("count"))["total"] or 0


def usage_rows():
    """[(grupo, [(nombre, 7 días, 7 anteriores, 30 días)])]"""
    today = timezone.localdate()

    def row(label, count):
        return (
            label,
            count(today - timedelta(days=6), today),
            count(today - timedelta(days=13), today - timedelta(days=7)),
            count(today - timedelta(days=29), today),
        )

    groups = [
        ("Llegan", [
            ("Cuentas nuevas",
             _by_date(get_user_model().objects, "date_joined")),
            ("Tocaron compartir", _counter("share")),
            ("Links compartidos abiertos en la app", _counter("link_app")),
            ("Links compartidos abiertos en la web", _counter("link_web")),
        ]),
        ("Usan", [
            ("Cafeterías guardadas",
             _by_date(CafeRelationship.objects, "created_at")),
            ("Reseñas", _by_date(Review.objects, "created_at")),
            ("Cupones obtenidos",
             _by_date(UserCoupon.objects, "obtained_at")),
            ("Cupones usados", _by_date(UserCoupon.objects, "used_at")),
        ]),
        ("Avisos tocados", [
            ("En total", _counter("notice_open")),
        ] + [
            (label, _counter(f"open_{kind}"))
            for kind, label in AutomaticNotice.Kind.choices
        ]),
    ]
    return [
        (name, [row(label, count) for label, count in rows])
        for name, rows in groups
    ]


def phones():
    """Celulares con notificaciones que abrieron la app."""
    now = timezone.now()
    return [
        (days, Device.objects.filter(
            last_seen_at__gte=now - timedelta(days=days),
        ).count())
        for days in (7, 30)
    ]


def last_messages():
    return Message.objects.filter(sent_at__isnull=False).order_by(
        "-sent_at"
    )[:10]
