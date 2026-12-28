"""Buscador por plan: qué cafeterías sirven para cada momento."""
from collections import Counter, defaultdict
from statistics import median

from django.db.models import Avg, Count

from reviews.models import Cafe, Review
from reviews.utils.geo import haversine_distance
from reviews.utils.ranking import rank_cafes

NEARBY_KM = 15
NEARBY_LIMIT = 6
# Con menos recomendadas que esto, se suman zonas cercanas.
ENOUGH = 3
# Sin zona elegida, cuántas "También pueden servirte" se muestran.
RELATED_LIMIT = 12
# Puntos que necesita una cafetería sin votos para sugerirse.
MIN_SCORE = 2

# "features": lo que cargó la cafetería. "tags": etiquetas de las reseñas.
PLANS = {
    "trabajar": {
        "phrase": "para trabajar o estudiar",
        "features": {
            "laptop_friendly": (2, "Apto para trabajar"),
            "has_power_outlets": (2, "Enchufes"),
            "has_wifi": (1, "Wi-Fi"),
            "quiet_space": (1, "Tranquilo"),
        },
        "tags": {},
    },
    "al_paso": {
        "phrase": "para tomar algo rápido",
        "features": {
            "serves_breakfast": (1, "Desayuno"),
            "has_artisanal_pastries": (1, "Pastelería artesanal"),
            "has_parking": (1, "Estacionamiento"),
        },
        "tags": {},
    },
    "amigos": {
        "phrase": "para charlar con amigos",
        "features": {
            "has_outdoor_seating": (1, "Mesas afuera"),
            "serves_brunch": (1, "Brunch"),
            "serves_alcohol": (1, "Sirve alcohol"),
            "has_books_or_games": (1, "Libros o juegos"),
            "has_rooftop": (1, "Terraza"),
            "has_garden": (1, "Jardín"),
        },
        "tags": {"Ideal para charla de sobremesa": 2},
    },
    "cita": {
        "phrase": "para una cita",
        "features": {
            "has_water_view": (1, "Vista al agua"),
            "has_mountain_view": (1, "Vista a las sierras"),
            "has_rooftop": (1, "Terraza"),
            "has_garden": (1, "Jardín"),
            "is_old_house": (1, "Casa antigua"),
            "is_historic_building": (1, "Edificio histórico"),
            "serves_alcohol": (1, "Sirve alcohol"),
        },
        "tags": {"Ideal para una primera cita sin presión": 2},
    },
    "leer": {
        "phrase": "para leer o desconectar",
        "features": {
            "quiet_space": (2, "Tranquilo"),
            "inside_bookstore": (2, "En una librería"),
            "has_books_or_games": (2, "Libros o juegos"),
            "has_large_windows": (1, "Ventanales"),
            "has_garden": (1, "Jardín"),
            "surrounded_by_nature": (1, "Naturaleza"),
        },
        "tags": {
            "Ideal para escribir o leer un cuento": 2,
            "Te dan ganas de desconectarte": 2,
        },
    },
    "solo": {
        "phrase": "para salir solo",
        "features": {
            "quiet_space": (2, "Tranquilo"),
            "has_books_or_games": (1, "Libros o juegos"),
            "has_large_windows": (1, "Ventanales"),
            "has_wifi": (1, "Wi-Fi"),
        },
        "tags": {
            "Podés ir solo sin sentirte solo": 2,
            "Buen lugar para esperar sin ansiedad": 2,
        },
    },
}


def with_card_stats(cafes):
    """Los datos que muestra la tarjeta."""
    return cafes.annotate(
        avg_rating=Avg("reviews__rating"),
        num_reviews=Count("reviews"),
        precio_promedio=Avg("reviews__precio_capuccino"),
    )


def _votes(plan):
    return Counter(
        Review.objects.filter(best_for_plan=plan)
        .values_list("cafe_id", flat=True)
    )


def _annotate(cafes, plan, votes):
    config = PLANS[plan]
    tags = defaultdict(set)

    if config["tags"]:
        rows = Review.objects.filter(
            tags__name__in=config["tags"],
        ).values_list("cafe_id", "tags__name")
        for cafe_id, name in rows:
            if name in config["tags"]:
                tags[cafe_id].add(name)

    for cafe in cafes:
        matches = [
            signal for field, signal in config["features"].items()
            if getattr(cafe, field)
        ]
        matches += [(config["tags"][name], name) for name in sorted(tags[cafe.id])]
        matches.sort(key=lambda match: -match[0])

        cafe.plan_votes = votes[cafe.id]
        cafe.plan_score = sum(points for points, _ in matches)
        cafe.plan_reasons = [label for _, label in matches[:3]]

    return cafes


def _order(cafes, order):
    cafes = rank_cafes(cafes, order=order)

    if order in ("rating", "reviews", "nombre"):
        return cafes

    # A igual cantidad de votos y coincidencias, decide el orden general.
    return sorted(cafes, key=lambda cafe: (-cafe.plan_votes, -cafe.plan_score))


def _nearby(plan, zone_locations, candidates, votes):
    """Recomendadas para el plan en zonas vecinas, de más cerca a más lejos."""
    points = list(
        Cafe.objects.filter(
            location__in=zone_locations,
            latitude__isnull=False, longitude__isnull=False,
        ).values_list("latitude", "longitude")
    )
    if not points:
        return []

    lat = median(point[0] for point in points)
    lon = median(point[1] for point in points)
    found = []

    for cafe in with_card_stats(
        candidates.filter(
            id__in=list(votes),
            latitude__isnull=False, longitude__isnull=False,
        ).exclude(location__in=zone_locations)
    ):
        distance = haversine_distance(lat, lon, cafe.latitude, cafe.longitude)
        if distance <= NEARBY_KM:
            cafe.plan_distance = distance
            found.append(cafe)

    found.sort(key=lambda cafe: cafe.plan_distance)
    return _annotate(found[:NEARBY_LIMIT], plan, votes)


def search_by_plan(plan, cafes, *, order="", zone_locations=None, candidates=None):
    """
    Separa los resultados según qué tan seguros estamos:
    - recommended: alguien la eligió para este plan en su reseña.
    - related: sus características o etiquetas van con el plan.
    - nearby: recomendadas en zonas vecinas, si en la elegida hay pocas.
    """
    votes = _votes(plan)
    cafes = _order(_annotate(list(cafes), plan, votes), order)
    recommended = [cafe for cafe in cafes if cafe.plan_votes]
    related = [
        cafe for cafe in cafes
        if not cafe.plan_votes and cafe.plan_score >= MIN_SCORE
    ]
    nearby = []

    if zone_locations is None:
        related = related[:RELATED_LIMIT]
    elif len(recommended) < ENOUGH and candidates is not None:
        nearby = _nearby(plan, zone_locations, candidates, votes)

    return {"recommended": recommended, "related": related, "nearby": nearby}
