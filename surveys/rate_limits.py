from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.models import F, Subquery
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import RateBucket


def expired_keys(now, limit):
    candidates = RateBucket.objects.filter(expires_at__lte=now).order_by("expires_at")
    if connection.features.has_select_for_update_skip_locked:
        candidates = candidates.select_for_update(skip_locked=True)
    return candidates.values("pk")[:limit]


def purge_expired_buckets(now, batch_size):
    with transaction.atomic():
        count, _ = RateBucket.objects.filter(
            pk__in=Subquery(expired_keys(now, batch_size)), expires_at__lte=now,
        ).delete()
    return count


def recycle_expired_bucket(key, now, expires_at):
    # Reserve at most one slot when admitting a new key. PostgreSQL skips
    # locked expired rows rather than waiting on concurrent maintenance.
    with transaction.atomic():
        return RateBucket.objects.filter(
            pk=Subquery(expired_keys(now, 1)), expires_at__lte=now,
        ).update(key=key, count=1, expires_at=expires_at)


def limited(key, limit):
    now = timezone.now()
    minute = int(now.timestamp()) // 60
    digest = salted_hmac("surveys.throttle.v1", f"{minute}:{key}", algorithm="sha256").hexdigest()
    expires_at = now + timedelta(minutes=2)
    available = RateBucket.objects.filter(pk=digest, count__lt=limit)
    if available.update(count=F("count") + 1):
        return False
    if RateBucket.objects.filter(pk=digest, count__gte=limit).exists():
        return True

    try:
        if recycle_expired_bucket(digest, now, expires_at):
            return False
    except IntegrityError:
        # Another request admitted this same key first. Charge its bucket.
        if not RateBucket.objects.filter(pk=digest).exists():
            raise

    RateBucket.objects.get_or_create(pk=digest, defaults={"expires_at": expires_at})
    return not available.update(count=F("count") + 1)
