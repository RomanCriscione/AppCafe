"""Contadores de uso, por día y sin datos de personas."""
from django.db.models import F
from django.utils import timezone

from .models import DailyCount


def add(name):
    counter, _ = DailyCount.objects.get_or_create(
        day=timezone.localdate(), name=name,
    )
    DailyCount.objects.filter(pk=counter.pk).update(count=F("count") + 1)
