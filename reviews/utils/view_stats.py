"""Visitas a cada cafetería, por día. No guarda quién la visitó."""
import logging
import re

from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from core.client_ip import client_ip
from reviews.models import CafeStat

logger = logging.getLogger(__name__)

BOTS = re.compile(
    r"bot|crawl|spider|slurp|preview|facebookexternalhit|whatsapp|curl|wget"
    r"|python|headless|lighthouse|monitor|scan|claude|gpt",
    re.IGNORECASE,
)
DAY = 60 * 60 * 24


def _already_counted(request, cafe, today):
    """Una persona suma una visita por cafetería y por día."""
    if request.user.is_authenticated:
        visitor = f"user:{request.user.pk}"
    else:
        agent = request.META.get("HTTP_USER_AGENT", "")
        visitor = f"{client_ip(request)}:{agent}"

    digest = salted_hmac(
        "cafe-view", f"{today}:{cafe.pk}:{visitor}", algorithm="sha256",
    ).hexdigest()
    return not cache.add(f"cafe-view:{digest}", 1, timeout=DAY)


def register_view(request, cafe):
    agent = request.META.get("HTTP_USER_AGENT", "")

    if request.method != "GET" or not agent or BOTS.search(agent):
        return
    if request.user.is_staff or (cafe.owner_id and cafe.owner_id == request.user.pk):
        return

    today = timezone.localdate()

    if _already_counted(request, cafe, today):
        return

    try:
        with transaction.atomic():
            stat, _ = CafeStat.objects.get_or_create(cafe=cafe, date=today)
            CafeStat.objects.filter(pk=stat.pk).update(views=F("views") + 1)
    except DatabaseError:
        # Contar una visita nunca debe impedir ver la cafetería.
        logger.exception("No se pudo registrar la visita")
