"""Orden de las cafeterías en la web y en la app."""
from datetime import timedelta
from math import log
from random import Random

from django.db.models import Avg, Count, Q
from django.utils import timezone

from reviews.utils.geo import haversine_distance

# Cuántas reseñas hacen falta para creerle del todo a un promedio.
TRUST_REVIEWS = 5
DEFAULT_RATING = 4.0
RECENT_DAYS = 45
# Primero lo cercano, después lo que queda a un viaje y al final el resto.
DISTANCE_STEPS_KM = (15, 50)

FEATURES = (
    "has_specialty_coffee", "has_artisanal_pastries", "serves_brunch",
    "serves_breakfast", "has_healthy_options", "has_sugar_free_options",
    "has_gluten_free_options", "has_plant_based_milk", "is_vegan_friendly",
    "has_vegetarian_options", "has_garden", "has_water_view",
    "has_mountain_view", "surrounded_by_nature", "has_rooftop",
    "has_large_windows", "is_old_house", "is_historic_building",
    "inside_bookstore", "inside_cultural_space", "is_pet_friendly",
    "is_kids_friendly", "has_wifi", "has_power_outlets",
    "has_outdoor_seating", "has_parking", "is_accessible",
    "has_air_conditioning", "has_baby_changing", "has_books_or_games",
)


def fair_rating(average, reviews, general=DEFAULT_RATING):
    """
    Promedio que tiene en cuenta cuántas reseñas hay: un 5 de una sola
    persona vale menos que un 4,9 de diez.
    """
    return (
        general * TRUST_REVIEWS + (average or 0) * reviews
    ) / (TRUST_REVIEWS + reviews)


def load_stats(cafes):
    """Agrega a cada cafetería los datos del orden, en tres consultas."""
    from reviews.models import CafeRelationship, Review

    since = timezone.now() - timedelta(days=RECENT_DAYS)
    general = Review.objects.aggregate(avg=Avg("rating"))["avg"] or DEFAULT_RATING
    reviews = {
        row["cafe"]: row
        for row in Review.objects.order_by().values("cafe").annotate(
            total=Count("id"),
            average=Avg("rating"),
            recent=Count("id", filter=Q(created_at__gte=since)),
            replied=Count("id", filter=(
                Q(created_at__gte=since, owner_reply__isnull=False)
                & ~Q(owner_reply="")
            )),
        )
    }
    saves = dict(
        CafeRelationship.objects.order_by().values("cafe")
        .annotate(total=Count("id")).values_list("cafe", "total")
    )

    for cafe in cafes:
        row = reviews.get(cafe.id, {})
        cafe.total_reviews = row.get("total", 0)
        cafe.average_rating = row.get("average")
        cafe.recent_reviews = row.get("recent", 0)
        cafe.recent_replies = row.get("replied", 0)
        cafe.total_saves = saves.get(cafe.id, 0)
        cafe.fair_rating = fair_rating(
            cafe.average_rating, cafe.total_reviews, general,
        )

    return cafes


def calcular_score_cafe(cafe, *, user_lat=None, user_lon=None, today=None):
    average = getattr(cafe, "average_rating", None) or 0
    reviews = getattr(cafe, "total_reviews", 0) or 0
    quality = getattr(cafe, "fair_rating", None)

    if quality is None:
        quality = fair_rating(average, reviews)

    # Calidad, y cantidad de reseñas solo si son buenas.
    score = quality * 5
    score += log(1 + reviews) * 2.2 * max(0, (average - 3) / 2)

    # Gente que la guardó: suma cada vez menos, para que no tape a la calidad.
    score += min(log(1 + getattr(cafe, "total_saves", 0)) * 1.2, 4)

    # Ficha completa: fotos y características cargadas.
    photos = sum(bool(getattr(cafe, f"photo{i}", None)) for i in (1, 2, 3))
    score += (2 if photos else 0) + max(photos - 1, 0) * 0.6
    score += min(sum(bool(getattr(cafe, f)) for f in FEATURES), 10) * 0.15

    # Actividad reciente.
    score += min(getattr(cafe, "recent_reviews", 0), 2)
    score += 0.5 if getattr(cafe, "recent_replies", 0) else 0

    # Rotación diaria chica: desempata y le da aire a las menos conocidas.
    # No cambia durante el día, así las páginas no repiten cafeterías.
    today = today or timezone.localdate()
    score += Random(f"{today}-{cafe.id}").random() * 1.5

    # Plan de la cafetería.
    score *= {1: 1.10, 2: 1.25}.get(cafe.visibility_level, 1)

    # Cercanía: cuanto más cerca, mejor.
    if (
        user_lat is not None and user_lon is not None
        and cafe.latitude is not None and cafe.longitude is not None
    ):
        distance = haversine_distance(
            user_lat, user_lon, cafe.latitude, cafe.longitude,
        )
        score -= log(1 + distance) * 4

    return round(score, 3)


def distance_step(cafe):
    """0: cerca; 1: hasta 50 km; 2: más lejos o sin ubicación cargada."""
    if cafe.distance_km is None:
        return len(DISTANCE_STEPS_KM)
    return sum(cafe.distance_km > limit for limit in DISTANCE_STEPS_KM)


def rank_cafes(cafes, *, order="", user_lat=None, user_lon=None):
    """Ordena por recomendadas, puntuación, cantidad de reseñas o nombre."""
    cafes = load_stats(list(cafes))

    for cafe in cafes:
        cafe.score = calcular_score_cafe(
            cafe, user_lat=user_lat, user_lon=user_lon,
        )
        cafe.distance_km = None

        if None not in (user_lat, user_lon, cafe.latitude, cafe.longitude):
            cafe.distance_km = haversine_distance(
                user_lat, user_lon, cafe.latitude, cafe.longitude,
            )

    keys = {
        # Las que no tienen reseñas van al final.
        "rating": lambda c: (not c.total_reviews, -c.fair_rating, -c.score),
        "reviews": lambda c: (-c.total_reviews, -c.fair_rating, -c.score),
        "nombre": lambda c: c.name.casefold(),
    }
    cafes.sort(key=keys.get(order, lambda c: (distance_step(c), -c.score)))
    return cafes
