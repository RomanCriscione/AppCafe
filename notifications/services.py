"""Quién recibe cada notificación, y cuándo."""
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from . import firebase
from .models import AutomaticNotice, Delivery, Destination, Device, Message

logger = logging.getLogger(__name__)

Kind = AutomaticNotice.Kind
# Los avisos con fecha solo salen en horario razonable.
FIRST_HOUR, LAST_HOUR = 10, 21
RUN_EVERY = timedelta(hours=3)
# "Beneficio sin elegir" no se repite antes de este plazo.
REWARD_PAUSE = timedelta(days=30)
BATCH = 100


# ----------------------------------------------------------------- Envío

def queue(devices, *, kind, event, title, body, data, message=None):
    """Anota los envíos y los manda en segundo plano."""
    devices = list(devices)

    if not devices or not firebase.is_configured():
        return 0
    if Delivery.objects.filter(event=event).exists():
        return 0

    Delivery.objects.bulk_create(
        [
            Delivery(
                device=device, user_id=device.user_id, message=message,
                kind=kind, event=event, title=title, body=body, data=data,
            )
            for device in devices
        ],
        ignore_conflicts=True,
    )
    transaction.on_commit(lambda: start(Q(event=event)))
    return len(devices)


def start(which):
    if settings.NOTIFICATIONS_IN_BACKGROUND:
        threading.Thread(target=_background, args=(which,)).start()
    else:
        process(which)


def _background(which):
    close_old_connections()
    try:
        process(which)
    except Exception:
        logger.exception("Se cortó un envío de notificaciones")
    finally:
        close_old_connections()


def process(which):
    """Manda lo pendiente. Cada envío se reserva antes, para no repetirlo."""
    ids = list(
        Delivery.objects.filter(which, status=Delivery.Status.PENDING)
        .values_list("id", flat=True)
    )

    for index in range(0, len(ids), BATCH):
        batch = []
        for delivery_id in ids[index:index + BATCH]:
            reserved = Delivery.objects.filter(
                pk=delivery_id, status=Delivery.Status.PENDING,
            ).update(status=Delivery.Status.SENDING)
            if reserved:
                batch.append(delivery_id)

        deliveries = list(
            Delivery.objects.filter(pk__in=batch).select_related("device")
        )
        ready = [item for item in deliveries if item.device]
        results = firebase.send_all([
            (item.device.token, item.title, item.body, item.data)
            for item in ready
        ])
        sent, gone = [], []

        for item, result in zip(ready, results):
            if result == firebase.SENT:
                sent.append(item.pk)
            elif result == firebase.GONE:
                gone.append(item.device_id)

        Delivery.objects.filter(pk__in=sent).update(
            status=Delivery.Status.SENT,
        )
        Delivery.objects.filter(pk__in=batch).exclude(pk__in=sent).update(
            status=Delivery.Status.FAILED,
        )
        Device.objects.filter(pk__in=gone).delete()


# --------------------------------------------------- Mensajes de Roma

def recipients(message):
    if message.audience == Message.Audience.ONE:
        return Device.objects.filter(user_id=message.user_id, personal=True)

    devices = Device.objects.filter(news=True)

    if message.audience == Message.Audience.ZONE:
        return devices.filter(zone=message.zone)
    if message.audience == Message.Audience.OWNERS:
        return devices.filter(user__cafes__isnull=False).distinct()
    return devices


def _message_data(message):
    data = {"destination": message.destination}
    if message.destination == Destination.CAFE and message.cafe_id:
        data["cafe_id"] = message.cafe_id
    return data


def send_message(message, sent_by):
    """Envía una sola vez, aunque se toque el botón dos veces."""
    with transaction.atomic():
        message = Message.objects.select_for_update().get(pk=message.pk)

        if message.sent_at or not firebase.is_configured():
            return 0

        count = queue(
            recipients(message), kind="message",
            event=f"message:{message.pk}", title=message.title,
            body=message.body, data=_message_data(message), message=message,
        )
        if count:
            message.sent_at = timezone.now()
            message.sent_by = sent_by
            message.save(update_fields=["sent_at", "sent_by"])
        return count


def send_test(message, user):
    """La prueba llega solo a los celulares de quien la pide."""
    now = timezone.now().isoformat(timespec="microseconds")
    return queue(
        Device.objects.filter(user=user), kind="test",
        event=f"test:{message.pk}:{now}", title=message.title,
        body=message.body, data=_message_data(message),
    )


# --------------------------------------------------- Avisos automáticos

def notify(kind, user_id, event, data, **values):
    """Aviso a una persona. Nunca interrumpe lo que lo originó."""
    try:
        with transaction.atomic():
            notice = AutomaticNotice.objects.filter(
                kind=kind, is_active=True,
            ).first()

            if notice is None or user_id is None:
                return 0

            title, body = notice.render(**values)
            return queue(
                Device.objects.filter(user_id=user_id, personal=True),
                kind=kind, event=event, title=title, body=body, data=data,
            )
    except Exception:
        logger.exception("No se pudo preparar un aviso automático")
        return 0


def _due_coupons(days):
    from reviews.models import UserCoupon

    now = timezone.now()
    return UserCoupon.objects.filter(
        status=UserCoupon.Status.AVAILABLE, used_at__isnull=True,
        expires_at__gt=now, expires_at__lte=now + timedelta(days=days),
    ).select_related("cafe").order_by("expires_at")


def _due_unlocks(days):
    from reviews.models import UserRewardUnlock

    return UserRewardUnlock.objects.filter(
        status=UserRewardUnlock.Status.PENDING, coupon__isnull=True,
        unlocked_at__lte=timezone.now() - timedelta(days=days),
    ).order_by("user_id", "-id")


def _days_left(expires_at):
    days = (timezone.localdate(expires_at) - timezone.localdate()).days
    return {0: "hoy", 1: "mañana"}.get(days, f"en {days} días")


def due(notice):
    """[(user_id, event, data, values)] de lo que falta avisar hoy."""
    reachable = set(
        Device.objects.filter(personal=True, user__isnull=False)
        .values_list("user_id", flat=True)
    )
    pending = []

    if notice.kind == Kind.COUPON_EXPIRING:
        for coupon in _due_coupons(notice.days or 0):
            pending.append((
                coupon.user_id, f"coupon:{coupon.pk}",
                {"destination": Destination.GOTAS.value},
                {
                    "cafeteria": coupon.cafe.name,
                    "beneficio": coupon.reward_text_snapshot,
                    "vence": _days_left(coupon.expires_at),
                },
            ))
    elif notice.kind == Kind.REWARD_PENDING:
        recent = set(
            Delivery.objects.filter(
                kind=notice.kind, created_at__gt=timezone.now() - REWARD_PAUSE,
            ).values_list("user_id", flat=True)
        )
        for unlock in _due_unlocks(notice.days or 0):
            # Uno por persona, aunque tenga varios beneficios.
            if unlock.user_id not in recent:
                recent.add(unlock.user_id)
                pending.append((
                    unlock.user_id,
                    f"unlock:{unlock.pk}:{timezone.localdate()}",
                    {"destination": Destination.GOTAS.value}, {},
                ))

    done = set(
        Delivery.objects.filter(event__in=[item[1] for item in pending])
        .values_list("event", flat=True)
    )
    return [
        item for item in pending
        if item[0] in reachable and item[1] not in done
    ]


def send_due(notice):
    """Manda ahora los que corresponden. Sirve también con el aviso apagado."""
    sent = 0
    for user_id, event, data, values in due(notice):
        title, body = notice.render(**values)
        sent += bool(queue(
            Device.objects.filter(user_id=user_id, personal=True),
            kind=notice.kind, event=event, title=title, body=body, data=data,
        ))
    return sent


def run_scheduled():
    """
    Revisa los avisos con fecha. Lo dispara cualquiera que abre la app,
    como mucho cada 3 horas y en horario razonable.
    """
    now = timezone.now()

    if (
        not firebase.is_configured()
        or not FIRST_HOUR <= timezone.localtime(now).hour < LAST_HOUR
    ):
        return

    for notice in AutomaticNotice.objects.filter(
        is_active=True, kind__in=AutomaticNotice.SCHEDULED,
    ):
        # Solo uno de los procesos del servidor gana el turno.
        mine = AutomaticNotice.objects.filter(
            Q(last_run_at__isnull=True) | Q(last_run_at__lt=now - RUN_EVERY),
            pk=notice.pk,
        ).update(last_run_at=now)
        if mine:
            send_due(notice)
