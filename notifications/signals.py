"""Avisos que salen por algo que pasa con una reseña."""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from reviews.models import Review

from .models import AutomaticNotice, Destination
from .services import notify

Kind = AutomaticNotice.Kind


@receiver(pre_save, sender=Review)
def _remember_reply(sender, instance, **kwargs):
    instance._first_reply = False

    if instance.pk and (instance.owner_reply or "").strip():
        before = (
            Review.objects.filter(pk=instance.pk)
            .values_list("owner_reply", flat=True).first()
        )
        # Editar una respuesta no vuelve a avisar.
        instance._first_reply = not (before or "").strip()


@receiver(post_save, sender=Review)
def _review_notices(sender, instance, created, raw=False, **kwargs):
    if raw:
        return

    cafe = instance.cafe
    data = {"destination": Destination.CAFE.value, "cafe_id": cafe.pk}

    if instance.user_id == cafe.owner_id:
        return
    if created:
        notify(
            Kind.NEW_REVIEW, cafe.owner_id, f"review:{instance.pk}",
            # Al dueño le abre la pantalla para responder.
            {**data, "destination": "owner_reviews"},
            cafeteria=cafe.name, estrellas=instance.rating,
        )
    elif instance._first_reply:
        notify(
            Kind.OWNER_REPLY, instance.user_id, f"reply:{instance.pk}", data,
            cafeteria=cafe.name,
        )
