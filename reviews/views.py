from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.db.models import Avg, Count, F, Q, Sum
from django.views.generic import ListView, CreateView
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse_lazy, reverse
from django.core.exceptions import PermissionDenied
from collections import defaultdict
from django.core.paginator import Paginator
from django.http import JsonResponse, HttpResponseForbidden
from django.core.serializers.json import DjangoJSONEncoder
from django.templatetags.static import static
from django.utils import timezone
from math import radians, sin, cos, sqrt, atan2
from django.views.decorators.http import require_POST
from django.conf import settings
from allauth.account.utils import send_email_confirmation
import requests
import qrcode
from io import BytesIO
import os, json
from core.mixins import EmailVerifiedRequiredMixin
from allauth.account.models import EmailAddress
from core.rate_limit import rate_limit
from reviews.utils.ranking import rank_cafes
from reviews.utils.view_stats import register_view
from .sensory_tags import SENSORY_REVIEW_TAG_GROUPS
from .models import (
    Review,
    Cafe,
    CafeCheckIn,
    ReviewLike,
    ReviewReport,
    Tag,
    CafeStat,
    CafeRelationship,
    CafeWhisper,
    CafeReward,
    RewardSettings,
    RewardActionRule,
    UserPointTransaction,
    UserCoupon,
    RewardClaim,
    UserRewardUnlock,
)
from .forms import ReviewForm, CafeForm, ReviewReportForm
from reviews.utils.geo import haversine_distance
from reviews.utils.localities import (
    matching_locations, nearest_zone, zone_center,
)
from reviews.utils.plans import PLANS, search_by_plan, with_card_stats
from core.messages import MESSAGES
from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpResponse
from openpyxl import Workbook
from datetime import datetime, timedelta
import zipfile
from django.contrib.postgres.search import (
    SearchVector,
    SearchQuery,
    SearchRank,
    TrigramSimilarity
)
from .rewards import (
    award_points,
    claim_reward_from_unlock,
    get_reward_locations_for_unlock,
    get_reward_milestones,
    get_reward_options_for_location,
    get_reward_options_for_unlock,
)

def calculate_distance_meters(lat1, lon1, lat2, lon2):
    earth_radius_meters = 6371000

    lat1_rad = radians(lat1)
    lat2_rad = radians(lat2)
    delta_lat = radians(lat2 - lat1)
    delta_lon = radians(lon2 - lon1)

    a = (
        sin(delta_lat / 2) ** 2
        + cos(lat1_rad)
        * cos(lat2_rad)
        * sin(delta_lon / 2) ** 2
    )

    c = 2 * atan2(
        sqrt(a),
        sqrt(1 - a),
    )

    return earth_radius_meters * c


# Helper para invalidar el fragment cache de la lista de reseñas
def _invalidate_reviews_cache(cafe_id, user_id=None):
    from django.core.cache.utils import make_template_fragment_key
    from django.core.cache import cache

    # El template usa: {% cache 600 cafe_reviews_list cafe.id user.id %}
    posibles = [
        make_template_fragment_key("cafe_reviews_list", [cafe_id, ""]),
        make_template_fragment_key("cafe_reviews_list", [cafe_id, "None"]),
    ]
    if user_id:
        posibles.append(make_template_fragment_key("cafe_reviews_list", [cafe_id, user_id]))

    for k in posibles:
        cache.delete(k)

# ✅ cache fragment
from django.core.cache.utils import make_template_fragment_key
from django.core.cache import cache


_UI_MSG = {
    "no_results": "No encontramos cafés con esos filtros.",
    "search_no_results": "No encontramos cafés en esa zona.",
    "no_reviews": "Todavía no hay reseñas.",
}

def get_manual_tag_choices():
    all_names = []
    for names in SENSORY_REVIEW_TAG_GROUPS.values():
        all_names.extend(names)

    tags_qs = (
        Tag.objects
        .filter(name__in=all_names)
        .annotate(num_reviews=Count("reviews"))
    )

    tags_by_name = {t.name: t for t in tags_qs}

    grouped = {}

    for category, names in SENSORY_REVIEW_TAG_GROUPS.items():
        tags = [tags_by_name[n] for n in names if n in tags_by_name]
        grouped[category] = tags

    return grouped

FEATURE_FIELDS = [
    # ☕ Para comer y tomar
    "has_specialty_coffee",
    "has_artisanal_pastries",
    "serves_brunch",
    "serves_breakfast",
    "has_healthy_options",
    "has_sugar_free_options",
    "has_gluten_free_options",
    "has_plant_based_milk",
    "is_vegan_friendly",
    "has_vegetarian_options",

    # 🌿 Espacio y entorno
    "has_garden",
    "has_water_view",
    "has_mountain_view",
    "surrounded_by_nature",
    "has_rooftop",
    "has_large_windows",
    "is_old_house",
    "is_historic_building",
    "inside_bookstore",
    "inside_cultural_space",

    # 🐶 Servicios y comodidades
    "is_pet_friendly",
    "is_kids_friendly",
    "has_wifi",
    "has_power_outlets",
    "has_outdoor_seating",
    "has_parking",
    "is_accessible",
    "has_air_conditioning",
    "has_baby_changing",
    "has_books_or_games",
]



class ReviewListView(ListView):
    model = Review
    template_name = 'reviews/review_list.html'
    context_object_name = 'reviews'
    ordering = ['-created_at']

    def get_queryset(self):
        return Review.objects.select_related('cafe', 'user')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request

        context['zonas_disponibles'] = (
            Cafe.objects.values_list('location', flat=True)
            .distinct().order_by('location')
        )
        context['zona_seleccionada'] = request.GET.get('zona')
        context['orden_actual'] = request.GET.get('orden')

        boolean_keys = FEATURE_FIELDS
        context['campos_activos'] = {k: (request.GET.get(k) == 'on') for k in boolean_keys}

        context['mostrar_boton_reset'] = any([
            request.GET.get('zona'),
            request.GET.get('orden'),
            request.GET.get('lat'),
            request.GET.get('lon'),
            *[request.GET.get(k) for k in boolean_keys],
        ])

        cafes = (
            Cafe.objects.only('id', 'name', 'latitude', 'longitude')
            .exclude(latitude__isnull=True).exclude(longitude__isnull=True)
        )
        cafes_data = [
            {
                'id': c.id,
                'name': c.name,
                'latitude': float(c.latitude),
                'longitude': float(c.longitude),
                'url': reverse('reviews:cafe_detail', kwargs={'cafe_id': c.id}),
            }
            for c in cafes
        ]
        context['cafes_json'] = json.dumps(cafes_data, cls=DjangoJSONEncoder)
        context['ui_messages'] = _UI_MSG
        return context
    

class CafeListView(ListView):
    model = Cafe
    template_name = 'reviews/cafe_list.html'
    context_object_name = 'cafes'
    paginate_by = 12

    def get_queryset(self):
        request = self.request
        zona = self.remember_zone()
        orden = request.GET.get('orden', 'algoritmo')
        search = request.GET.get("q")
        lat = request.GET.get('lat')
        lon = request.GET.get('lon')

        if self.get_plan():
            return self.get_plan_results()

        cafes = Cafe.objects.all()

        if search:
            query = SearchQuery(search)

            cafes = cafes.annotate(
                search_vector=SearchVector("name", "location"),
                rank=SearchRank(SearchVector("name", "location"), query),
                similarity=TrigramSimilarity("name", search)
            ).filter(
                Q(rank__gte=0.1)
                | Q(similarity__gt=0.2)
                | Q(location__in=matching_locations(search, partial=True))
            ).order_by("-rank", "-similarity")


        if zona:
            cafes = cafes.filter(location__in=matching_locations(zona))

        for field in FEATURE_FIELDS:
            if request.GET.get(field) == "on":
                cafes = cafes.filter(**{field: True})

        cafes = with_card_stats(cafes)

        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            lat = lon = None

        if search and orden in ("", "algoritmo"):
            # Al buscar por nombre, primero lo que más se parece.
            cafes = list(cafes)
        else:
            if (
                not zona and not search and lat is None
                and orden in ("", "algoritmo")
            ):
                cafes = self.rank_from_last_zone(cafes)
            else:
                cafes = rank_cafes(
                    cafes, order=orden, user_lat=lat, user_lon=lon,
                )

        # Filtro por ubicación (3 km)
        if lat is not None:
            cafes = [
                cafe for cafe in cafes
                if cafe.latitude and cafe.longitude and
                haversine_distance(lat, lon, cafe.latitude, cafe.longitude) <= 3
            ]

        return cafes

    zona_recordada = None

    def remember_zone(self):
        """Zona pedida. La guarda para la próxima visita; "todas" la olvida."""
        zona = self.request.GET.get("zona")

        if zona == "todas":
            self.request.session.pop("zona_recordada", None)
            self.request.session.pop("ubicacion", None)
            return ""

        if zona:
            locations = matching_locations(zona)
            if locations:
                self.request.session["zona_recordada"] = locations[0]
                self.request.session.pop("ubicacion", None)

        return zona

    def rank_from_last_zone(self, cafes):
        """La zona de la persona, lo cercano, hasta 50 km y al final el resto."""
        zona = self.request.session.get("zona_recordada")
        locations = matching_locations(zona) if zona else []

        if not locations:
            return rank_cafes(cafes)

        self.zona_recordada = locations[0]
        ubicacion = self.request.session.get("ubicacion")
        lat, lon = ubicacion or zone_center(locations)
        cafes = rank_cafes(cafes, user_lat=lat, user_lon=lon)

        for cafe in cafes:
            # Si eligió la zona a mano, los km se cuentan desde esa zona.
            if ubicacion or cafe.location not in locations:
                cafe.plan_distance = cafe.distance_km
                cafe.distance_from = "" if ubicacion else locations[0]

        return sorted(cafes, key=lambda cafe: cafe.location not in locations)

    def get_plan(self):
        plan = self.request.GET.get("plan")
        return plan if plan in PLANS else ""

    def get_paginate_by(self, queryset):
        # Los resultados por plan van en secciones, sin páginas.
        return None if self.get_plan() else self.paginate_by

    def get_plan_location(self, zone_locations):
        """Sin zona elegida, el plan se busca cerca de la persona."""
        session = self.request.session
        location = session.get("ubicacion")

        if not location and not zone_locations and session.get("zona_recordada"):
            location = zone_center(
                matching_locations(session["zona_recordada"])
            )

        if not location or location[0] is None:
            return {}
        return {"user_lat": location[0], "user_lon": location[1]}

    def get_plan_results(self):
        params = self.request.GET
        candidates = Cafe.objects.all()

        for field in FEATURE_FIELDS:
            if params.get(field) == "on":
                candidates = candidates.filter(**{field: True})

        cafes = candidates
        zone_locations = None

        if params.get("zona") and params["zona"] != "todas":
            zone_locations = matching_locations(params["zona"])
            cafes = cafes.filter(location__in=zone_locations)

        if params.get("q"):
            cafes = cafes.filter(
                Q(name__icontains=params["q"])
                | Q(location__in=matching_locations(params["q"], partial=True))
            )

        self.plan_sections = search_by_plan(
            self.get_plan(),
            with_card_stats(cafes),
            order=params.get("orden", ""),
            zone_locations=zone_locations,
            candidates=candidates,
            **self.get_plan_location(zone_locations),
        )
        return self.plan_sections["recommended"] + self.plan_sections["related"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
                # === SEO: meta dinámicos para listado de cafés ===
        zona = request.GET.get("zona")
        orden = request.GET.get("orden")

        if zona == "todas":
            zona = ""

        if zona:
            equivalentes = matching_locations(zona)

            # Un enlace viejo ("Mar del plata") muestra el nombre correcto.
            if equivalentes and zona not in equivalentes:
                zona = equivalentes[0]

            context["meta_title"] = f"Cafeterías en {zona} | Gota"
            context["meta_description"] = (
                f"Descubrí cafeterías en {zona}: reseñas reales, buen café y experiencias con identidad."
            )
        else:
            context["meta_title"] = "Cafeterías recomendadas | Gota"
            context["meta_description"] = (
                "Descubrí y recomendá cafeterías reales: buen café, reseñas honestas y experiencias que se sienten."
            )


        context['zonas_disponibles'] = (
            Cafe.objects.values_list('location', flat=True)
            .distinct().order_by('location')
        )
        context['zona_seleccionada'] = zona
        context['zona_recordada'] = self.zona_recordada
        # Sin zona, plan ni búsqueda: ofrecemos ordenar por cercanía.
        context['ofrecer_ubicacion'] = (
            not zona and not self.zona_recordada and not self.get_plan()
            and not request.GET.get("q") and not request.GET.get("lat")
        )
        context['orden_actual'] = request.GET.get('orden', 'algoritmo')

        plan = self.get_plan()
        context["planes_disponibles"] = Review.PLAN_CHOICES
        context["plan_seleccionado"] = plan

        if plan:
            frase = PLANS[plan]["phrase"]
            lugar = f" en {zona}" if zona else ""
            context["plan_frase"] = frase
            context["plan_sections"] = self.plan_sections
            context["meta_title"] = f"Cafeterías {frase}{lugar} | Gota"
            context["meta_description"] = (
                f"Cafeterías {frase}{lugar}, según reseñas reales "
                "y las características de cada lugar."
            )

        context["campos_activos"] = {
            field: field in request.GET
            for field in FEATURE_FIELDS
        }

        # Filtros agrupados para mostrarlos ordenados en la interfaz
        context["filtros_comida"] = FEATURE_FIELDS[0:10]
        context["filtros_entorno"] = FEATURE_FIELDS[10:20]
        context["filtros_comodidades"] = FEATURE_FIELDS[20:30]


        context['mostrar_boton_reset'] = any([
            request.GET.get('zona'),
            request.GET.get('orden'),
            request.GET.get('lat'),
            request.GET.get('lon'),
            *[request.GET.get(f) for f in FEATURE_FIELDS],
        ])

        if request.user.is_authenticated:

            user_relationships = CafeRelationship.objects.filter(
                user=request.user
            )

            status_map = {
                rel.cafe_id: rel.status
                for rel in user_relationships
            }

            for cafe in context.get("cafes", []):
                cafe.user_status = status_map.get(cafe.id)

        else:

            for cafe in context.get("cafes", []):
                cafe.user_status = None

        cafes = context.get('cafes', [])
        cafes_data = []
        for c in cafes:
            cafes_data.append({
                'id': c.id,
                'name': c.name,
                'latitude': float(c.latitude) if c.latitude is not None else None,
                'longitude': float(c.longitude) if c.longitude is not None else None,
                'url': reverse('reviews:cafe_detail', kwargs={'cafe_id': c.id}),
            })
        context['cafes_json'] = json.dumps(cafes_data, cls=DjangoJSONEncoder)
        context['ui_messages'] = _UI_MSG
        return context


@require_POST
def use_my_zone(request):
    """Guarda la zona más cercana y la ubicación redondeada a 1 km."""
    try:
        lat = float(request.POST.get("lat", ""))
        lon = float(request.POST.get("lon", ""))
        valid = -90 <= lat <= 90 and -180 <= lon <= 180
    except ValueError:
        valid = False

    zona = nearest_zone(lat, lon) if valid else None

    if zona:
        request.session["zona_recordada"] = zona
        request.session["ubicacion"] = [round(lat, 2), round(lon, 2)]
    else:
        messages.info(
            request,
            "Todavía no tenemos cafeterías cerca tuyo. Podés elegir otra zona.",
        )

    return redirect("reviews:cafe_list")


def cafe_detail(request, cafe_id):
    cafe = get_object_or_404(Cafe, id=cafe_id)

    reward_celebration = request.session.pop(
        "reward_celebration",
        None,
    )

    review_without_checkin = request.session.pop(
        "review_without_checkin",
        None,
    )

    if (
        review_without_checkin
        and review_without_checkin.get("cafe_id") != cafe.id
    ):
        review_without_checkin = None

    # ⭐ NUEVO — highlight desde URL (?highlight=ID)
    highlight_id = request.GET.get("highlight")

    register_view(request, cafe)

    # todas las reseñas de ese café
    reviews_qs = (
        cafe.reviews
        .select_related("user")
        .prefetch_related("tags")
        .annotate(likes_count=Count("likes", distinct=True))
        .order_by("-created_at")
    )

    total_reviews = reviews_qs.count()
    agg = reviews_qs.aggregate(avg=Avg("rating"))
    average_rating = round(agg["avg"], 1) if agg["avg"] is not None else None
    best_review = reviews_qs.order_by("-rating", "-created_at").first()

    # ⭐ promedio de precio del capuccino
    precio_promedio = cafe.reviews.filter(
        precio_capuccino__isnull=False
    ).aggregate(
        Avg("precio_capuccino")
    )["precio_capuccino__avg"]

    # % positivas
    positives = reviews_qs.filter(rating__gte=4).count()
    positive_pct = int((positives / total_reviews) * 100) if total_reviews else 0

    # === RADAR EMOCIONAL GOTA V2 ===

    EMOTIONAL_GROUPS = {
        "Conexión": [
            "Podés ir solo sin sentirte solo",
            "Ideal para charla de sobremesa",
            "Ideal para una primera cita sin presión",
        ],

        "Refugio": [
            "Buen lugar para esperar sin ansiedad",
            "Te dan ganas de desconectarte",
            "Te vas y te dan ganas de volver",
            "Pedirías otra taza solo para quedarte",
        ],

        "Ritual": [
            "Huele a café recién molido",
            "Pan casero y café en taza pesada",
            "Ventanales con luz todo el día",
        ],

        "Inspiración": [
            "Ideal para escribir o leer un cuento",
            "Paredes con historias",
        ],
    }


    tag_counts = (
        Tag.objects
        .filter(reviews__cafe=cafe)
        .values("name")
        .annotate(count=Count("id"))
    )

    tag_dict = {
        row["name"]: row["count"]
        for row in tag_counts
    }

    radar_labels = list(EMOTIONAL_GROUPS.keys())

    radar_values = []

    for group_name, tag_names in EMOTIONAL_GROUPS.items():
        total = sum(
            tag_dict.get(tag_name, 0)
            for tag_name in tag_names
        )

        radar_values.append(total)

        # evitar gráfico vacío
    # evitar gráfico vacío
    if sum(radar_values) == 0 and total_reviews > 0:
        radar_values = [1, 0, 0, 0]

    # === RESUMEN EMOCIONAL ===

    emotional_summary = None

    if radar_values and sum(radar_values) > 0:

        top_index = radar_values.index(max(radar_values))
        top_emotion = radar_labels[top_index]

        summaries = {
            "Conexión": "La gente viene más a conectar que a pasar rápido.",

            "Refugio": "Este lugar se vive más como refugio que como ritual.",

            "Ritual": "Los pequeños detalles hacen que quieras quedarte.",

            "Inspiración": "Es de esos cafés que te dejan pensando un rato más.",
        }

        emotional_summary = summaries.get(top_emotion)


    # paginado
    paginator = Paginator(reviews_qs, 8)
    page_obj = paginator.get_page(request.GET.get("page") or 1)

    # fotos seguras
    safe_photos = []
    for idx in (1, 2, 3):
        photo = getattr(cafe, f"photo{idx}", None)
        title = getattr(cafe, f"photo{idx}_title", "") or cafe.name
        if not photo:
            continue
        try:
            url = photo.url
        except Exception:
            continue
        safe_photos.append({"url": url, "title": title})

    # tags más usadas
    tag_counts_qs = (
        Tag.objects.filter(reviews__cafe=cafe)
        .annotate(num=Count("id"))
        .order_by("-num", "name")
    )
    top_tags = list(tag_counts_qs[:5])
    more_tags = list(tag_counts_qs[5:])

    # recomendados
    recommended_cafes = (
        Cafe.objects.annotate(average_rating=Avg("reviews__rating"))
        .filter(average_rating__isnull=False)
        .exclude(id=cafe.id)
        .order_by("-average_rating")[:4]
    )

    # urls absolutas
    full_page_url = request.build_absolute_uri(
        reverse("reviews:cafe_detail", kwargs={"cafe_id": cafe.id})
    )
    if safe_photos:
        og_image_path = safe_photos[0]["url"]
    else:
        og_image_path = static("images/og-default.jpg")
    full_image_url = request.build_absolute_uri(og_image_path)
    cafe_list_abs = request.build_absolute_uri(reverse("reviews:cafe_list"))

    # likes del usuario + su review
    liked_ids = set()
    my_review = None
    user_status = None
    user_note = ""
    second_impression = None
    collection = None

    # estadísticas públicas (para usuarios logueados o no)
    want_to_go_count = 0
    want_to_return_count = 0
    visited_count = 0

    whispers = CafeWhisper.objects.filter(
        cafe=cafe,
        is_hidden=False
    )[:12]
    
    want_to_go_count = CafeRelationship.objects.filter(
        cafe=cafe,
        status=CafeRelationship.WANT_TO_GO
    ).count()

    want_to_return_count = CafeRelationship.objects.filter(
        cafe=cafe,
        status=CafeRelationship.WANT_TO_RETURN
    ).count()

    visited_count = CafeRelationship.objects.filter(
        cafe=cafe,
        status=CafeRelationship.VISITED
    ).count()

    if request.user.is_authenticated:

        liked_ids = set(
            ReviewLike.objects.filter(
                user=request.user,
                review__cafe=cafe
            ).values_list("review_id", flat=True)
        )

        my_review = (
            Review.objects.filter(
                user=request.user,
                cafe=cafe
            )
            .order_by("-created_at", "-id")
            .first()
        )

        relationship = CafeRelationship.objects.filter(
            user=request.user,
            cafe=cafe
        ).first()

        if relationship:
            user_status = relationship.status
            user_note = relationship.private_note or ""
            second_impression = relationship.second_impression
            collection = relationship.collection
            

    # texto de cabecera
    one_liner = None

    if top_tags:
        one_liner = f"Ideal: {top_tags[0].name}"
    elif best_review and best_review.comment:
        txt = best_review.comment.strip()
        one_liner = txt[:90] + ("…" if len(txt) > 90 else "")

    return render(
        request,
        "reviews/cafe_detail.html",
        {
            "cafe": cafe,
            "reviews": page_obj.object_list,
            "page_obj": page_obj,
            "total_reviews": total_reviews,
            "average_rating": average_rating,
            "best_review": best_review,
            "positive_pct": positive_pct,
            "radar_labels": radar_labels,
            "radar_values": radar_values,
            "emotional_summary": emotional_summary,
            "recommended_cafes": recommended_cafes,
            "top_tags": top_tags,
            "more_tags": more_tags,
            "liked_ids": liked_ids,
            "my_review": my_review,
            "user_status": user_status,
            "user_note": user_note,
            "second_impression": second_impression,
            "collection": collection,
            "want_to_go_count": want_to_go_count,
            "want_to_return_count": want_to_return_count,
            "visited_count": visited_count,
            "whispers": whispers,
            "one_liner": one_liner,
            "full_page_url": full_page_url,
            "full_image_url": full_image_url,
            "cafe_list_abs": cafe_list_abs,
            "photos": safe_photos,

            # ⭐ NUEVOS
            "precio_promedio": precio_promedio,
            "highlight_id": int(highlight_id) if highlight_id and highlight_id.isdigit() else None,
            "reward_celebration": reward_celebration,
            "review_without_checkin": review_without_checkin,

                    # ✅ SEO
            "meta_title": f"{cafe.name} en {cafe.location} | Reseñas y experiencias reales – Gota",
            "meta_description": (
                f"{cafe.name} en {cafe.location}. "
                "Reseñas reales, fotos, puntuaciones y experiencias de personas que lo visitaron."
            ),
            "og_image_url": cafe.photo1.url if cafe.photo1 else full_image_url,
        },
    )



@login_required
def create_review(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    email_address, created = EmailAddress.objects.get_or_create(
        user=request.user,
        email=request.user.email,
        defaults={
            "primary": True,
            "verified": False,
        }
    )

    # asegurar que sea primary
    if not email_address.primary:
        EmailAddress.objects.filter(user=request.user).update(primary=False)
        email_address.primary = True
        email_address.save()

    if not email_address.verified:
        send_email_confirmation(request, request.user)

        messages.warning(
            request,
            MESSAGES["email_not_verified"]
        )

        return redirect("account_email_verification_sent")

    # --- evitar múltiples reseñas ---
    existing = (
        Review.objects.filter(user=request.user, cafe=cafe)
        .order_by("-created_at", "-id")
        .first()
    )
    if existing:
        messages.info(request, MESSAGES["review_already_exists"])
        return redirect("reviews:edit_review", review_id=existing.id)

    selected_tag_ids = []
    current_step = "1"

    # =========================
    # POST
    # =========================
    if request.method == "POST":
        form = ReviewForm(request.POST)
        current_step = request.POST.get("current_step") or "1"

        try:
            initial_rating = int(request.POST.get("rating") or 0)
        except ValueError:
            initial_rating = 0

        selected_tag_ids = [
            int(t) for t in request.POST.getlist("tags") if t.isdigit()
        ]

        if form.is_valid():
            review = form.save(commit=False)
            review.cafe = cafe
            review.user = request.user

            precio = request.POST.get("precio_capuccino")
            review.precio_capuccino = (
                int(precio) if precio and precio.isdigit() else None
            )

            review.save()

            if selected_tag_ids:
                review.tags.set(
                    Tag.objects.filter(id__in=selected_tag_ids)
                )

            reward_settings = RewardSettings.objects.first()

            valid_hours = (
                reward_settings.check_in_valid_hours
                if reward_settings is not None
                else 72
            )

            check_in_cutoff = timezone.now() - timedelta(
                hours=valid_hours
            )

            if (
                reward_settings is not None
                and reward_settings.program_starts_at is not None
                and reward_settings.program_starts_at > check_in_cutoff
            ):
                check_in_cutoff = reward_settings.program_starts_at

            has_recent_valid_check_in = CafeCheckIn.objects.filter(
                user=request.user,
                cafe=cafe,
                is_valid=True,
                created_at__gte=check_in_cutoff,
            ).exists()

            review_reward = None

            if has_recent_valid_check_in:
                review_reward = award_points(
                    user=request.user,
                    cafe=cafe,
                    action=RewardActionRule.Action.REVIEW,
                )

            review_tag_bonus_reward = None

            sensory_tag_names = [
                tag_name
                for tag_names in SENSORY_REVIEW_TAG_GROUPS.values()
                for tag_name in tag_names
            ]

            sensory_tags = review.tags.filter(
                name__in=sensory_tag_names
            )

            if (
                has_recent_valid_check_in
                and sensory_tags.exists()
            ):
                review_tag_bonus_reward = award_points(
                    user=request.user,
                    cafe=cafe,
                    action=RewardActionRule.Action.REVIEW_TAG_BONUS,
                )

            try:
                _invalidate_reviews_cache(cafe.id, user_id=request.user.id)
            except Exception:
                pass

            unlocked_rewards = []

            if review_reward:
                unlocked_rewards.extend(
                    review_reward.get("unlocked_rewards", [])
                )

            if review_tag_bonus_reward:
                unlocked_rewards.extend(
                    review_tag_bonus_reward.get(
                        "unlocked_rewards",
                        [],
                    )
                )

            if unlocked_rewards:
                request.session["reward_celebration"] = [
                    {
                        **reward,
                        "expires_at": (
                            reward["expires_at"].isoformat()
                            if reward.get("expires_at")
                            else None
                        ),
                    }
                    for reward in unlocked_rewards
                ]

            if has_recent_valid_check_in:
                if review_reward and review_reward.get("awarded"):
                    points_earned = review_reward.get("points", 0)

                    if (
                        review_tag_bonus_reward
                        and review_tag_bonus_reward.get("awarded")
                    ):
                        points_earned += review_tag_bonus_reward.get(
                            "points",
                            0,
                        )

                    if points_earned:
                        messages.success(
                            request,
                            (
                                f"¡Gracias por tu reseña! "
                                f"Sumaste {points_earned} "
                                f"{'Gota' if points_earned == 1 else 'Gotas'}."
                            ),
                            extra_tags="review_success",
                        )
                    else:
                        messages.success(
                            request,
                            "¡Gracias por tu reseña!",
                            extra_tags="review_success",
                        )
                else:
                    messages.success(
                        request,
                        "¡Gracias por tu reseña!",
                        extra_tags="review_success",
                    )
            else:
                request.session["review_without_checkin"] = {
                    "review_id": review.id,
                    "cafe_id": cafe.id,
                }

                messages.success(
                    request,
                    "¡Gracias por tu reseña!",
                    extra_tags="review_success",
                )

            if has_recent_valid_check_in:
                return redirect(
                    f"{reverse('reviews:cafe_detail', args=[cafe.id])}"
                    f"?highlight={review.id}#reviews"
                )

            return redirect(
                f"{reverse('reviews:cafe_detail', args=[cafe.id])}"
                f"?highlight={review.id}"
            )


        else:
            messages.error(request, MESSAGES["form_invalid"])


    # =========================
    # GET
    # =========================
    else:
        try:
            initial_rating = int(request.GET.get("rating") or 0)
        except ValueError:
            initial_rating = 0

        form = ReviewForm(initial={"rating": initial_rating})

    # 👉 SIEMPRE disponible (GET y POST inválido)
    tag_choices = get_manual_tag_choices()

    return render(
        request,
        "reviews/create_review.html",
        {
            "form": form,
            "cafe": cafe,
            "tag_choices": tag_choices,
            "initial_rating": initial_rating,
            "selected_tag_ids": selected_tag_ids,
            "current_step": current_step,
        },
    )


@login_required
@require_POST
def create_reward_claim(request, review_id):
    review = get_object_or_404(
        Review,
        id=review_id,
        user=request.user,
    )

    existing_claim = RewardClaim.objects.filter(
        user=request.user,
        cafe=review.cafe,
        review=review,
    ).first()

    if existing_claim:
        if existing_claim.status == RewardClaim.Status.PENDING:
            messages.info(
                request,
                "Ya solicitaste la revisión de esta visita.",
            )
        elif existing_claim.status == RewardClaim.Status.APPROVED:
            messages.info(
                request,
                "Esta solicitud ya fue aprobada.",
            )
        else:
            messages.info(
                request,
                "Esta solicitud ya fue revisada.",
            )

        return redirect(
            f"{reverse('reviews:cafe_detail', args=[review.cafe_id])}"
            f"?highlight={review.id}#reviews"
        )

    RewardClaim.objects.create(
        user=request.user,
        cafe=review.cafe,
        review=review,
    )

    messages.success(
        request,
        (
            "Solicitud enviada. Vamos a revisar tu visita "
            "y te avisaremos cuando esté resuelta."
        ),
    )

    return redirect(
        f"{reverse('reviews:cafe_detail', args=[review.cafe_id])}"
        f"?highlight={review.id}#reviews"
    )

@login_required
def edit_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if request.user != review.user and not request.user.is_staff:
        raise PermissionDenied("No podés editar esta reseña.")

    selected_tag_ids = list(review.tags.values_list("id", flat=True))

    if request.method == "POST":
        form = ReviewForm(request.POST, instance=review)

        try:
            initial_rating = int(request.POST.get("rating") or review.rating or 0)
        except:
            initial_rating = int(review.rating or 0)

        selected_tag_ids = [int(t) for t in request.POST.getlist("tags") if t.isdigit()]

        if form.is_valid():
            form.save()

            if "tags" in request.POST:
                review.tags.set(Tag.objects.filter(id__in=selected_tag_ids))

            key = make_template_fragment_key("cafe_reviews_list", [review.cafe_id])
            cache.delete(key)

            messages.success(request, "Reseña actualizada correctamente.")
            return redirect("reviews:cafe_detail", cafe_id=review.cafe_id)
        else:
            messages.error(request, "Por favor corregí los errores.")
    else:
        form = ReviewForm(instance=review)
        try:
            initial_rating = int(review.rating or 0)
        except:
            initial_rating = 0

    tag_choices = get_manual_tag_choices()

    return render(
        request,
        "reviews/create_review.html",
        {
            "form": form,
            "cafe": review.cafe,
            "tag_choices": tag_choices,
            "editing": True,
            "initial_rating": initial_rating,
            "selected_tag_ids": selected_tag_ids,
        },
    )



@login_required
def delete_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if request.user != review.user and not request.user.is_staff:
        raise PermissionDenied("No podés eliminar esta reseña.")

    cafe_id = review.cafe_id

    if request.method == 'POST':
        review.delete()
        key = make_template_fragment_key("cafe_reviews_list", [cafe_id])
        cache.delete(key)
        messages.success(request, "Reseña eliminada.")
        return redirect("reviews:cafe_detail", cafe_id=cafe_id)

    return render(request, 'reviews/delete_review.html', {"review": review, "cafe": review.cafe})


@login_required
def reply_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if request.user != review.cafe.owner:
        raise PermissionDenied("No sos el dueño de esta cafetería.")

    if request.method == 'POST':
        review.owner_reply = request.POST.get('reply', '').strip()
        review.save()
        key = make_template_fragment_key("cafe_reviews_list", [review.cafe_id])
        cache.delete(key)
        messages.success(request, "Respuesta guardada con éxito.")
        return redirect('reviews:cafe_detail', cafe_id=review.cafe.id)


class ReviewCreateView(LoginRequiredMixin, CreateView):
    model = Review
    form_class = ReviewForm
    template_name = 'reviews/create_review.html'
    success_url = reverse_lazy('reviews:review_list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tag_choices = defaultdict(list)
        for tag in Tag.objects.all():
            tag_choices[tag.category].append(tag)
        context['tag_choices'] = dict(tag_choices)
        return context

    def form_valid(self, form):
        form.instance.user = self.request.user
        response = super().form_valid(form)
        tags = form.cleaned_data.get('tags')
        if tags:
            self.object.tags.set(tags)
        if getattr(self.object, "cafe_id", None):
            key = make_template_fragment_key("cafe_reviews_list", [self.object.cafe_id])
            cache.delete(key)
        return response


@login_required
def owner_dashboard(request):
    owner = request.user
    cafes = Cafe.objects.filter(owner=owner).prefetch_related('reviews__tags')
    no_cafes = not cafes.exists()

    for cafe in cafes:
        tags = Tag.objects.filter(
            reviews__cafe=cafe
        ).values('name', 'category').annotate(count=Count('id')).order_by('-count')

        grouped_tags = defaultdict(list)
        for tag in tags:
            grouped_tags[tag['category']].append({
                'name': tag['name'],
                'count': tag['count'],
            })
        cafe.tags_summary = grouped_tags

    context = {'cafes': cafes, 'no_cafes': no_cafes}
    return render(request, 'reviews/owner_dashboard.html', context)


@login_required
def owner_reviews(request):
    if not request.user.is_owner:
        raise PermissionDenied("Solo los dueños pueden ver esta sección.")

    cafes = Cafe.objects.filter(owner=request.user).prefetch_related('reviews')
    reseñas_por_cafe = {}

    for cafe in cafes:
        reviews = cafe.reviews.select_related('user').order_by('-rating', '-created_at')
        average_rating = reviews.aggregate(avg=Avg('rating'))['avg']
        reseñas_por_cafe[cafe] = {
            'reviews': reviews,
            'average_rating': round(average_rating, 1) if average_rating else None
        }

    return render(request, 'reviews/owner_reviews.html', {
        'reseñas_por_cafe': reseñas_por_cafe
    })


class CreateCafeView(
    EmailVerifiedRequiredMixin,
    LoginRequiredMixin,
    CreateView
):
    model = Cafe
    form_class = CafeForm
    template_name = 'reviews/create_cafe.html'
    success_url = reverse_lazy('reviews:cafe_list')

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_owner:
            raise PermissionDenied("Solo los dueños de cafeterías pueden agregar una.")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.owner = self.request.user
        response = super().form_valid(form)
        messages.success(self.request, MESSAGES["cafe_added"])
        return response


@login_required
def edit_cafe(request, cafe_id):
    cafe = get_object_or_404(Cafe, id=cafe_id)

    if request.user != cafe.owner:
        raise PermissionDenied("No tenés permiso para editar esta cafetería.")

    if request.method == 'POST':
        form = CafeForm(request.POST, request.FILES, instance=cafe)
        if form.is_valid():
            form.save()
            messages.success(request, "Cafetería actualizada con éxito.")
            return redirect('reviews:owner_dashboard')
    else:
        form = CafeForm(instance=cafe)

    return render(request, 'reviews/edit_cafe.html', {'form': form, 'cafe': cafe})


@login_required
def delete_cafe(request, cafe_id):
    cafe = get_object_or_404(Cafe, id=cafe_id, owner=request.user)

    if request.method == 'POST':
        fotos = [cafe.photo1, cafe.photo2, cafe.photo3]
        cafe.delete()
        for foto in fotos:
            try:
                if foto and os.path.isfile(foto.path):
                    os.remove(foto.path)
            except Exception:
                pass
        messages.success(request, "Cafetería eliminada junto con sus fotos y reseñas.")
        return redirect('reviews:owner_dashboard')

    return render(request, 'reviews/delete_cafe.html', {'cafe': cafe})


@login_required
def upload_photos(request, cafe_id):
    cafe = get_object_or_404(Cafe, pk=cafe_id)

    if request.method == 'POST':
        form = CafeForm(request.POST, request.FILES, instance=cafe)
        if form.is_valid():
            form.save()
            messages.success(request, 'Fotos actualizadas correctamente.')
            return redirect('reviews:cafe_detail', cafe_id=cafe.id)
    else:
        form = CafeForm(instance=cafe)

    return render(request, 'reviews/upload_photos.html', {'form': form, 'cafe': cafe})


@login_required
def favorite_cafes(request):

    relationships = (
        CafeRelationship.objects
        .filter(user=request.user)
        .select_related("cafe")
        .annotate(
            avg_rating=Avg("cafe__reviews__rating"),
            num_reviews=Count("cafe__reviews", distinct=True),
        )
    )

    want_to_go = []
    want_to_return = []
    visited = []

    for rel in relationships:

        cafe = rel.cafe
        cafe.avg_rating = rel.avg_rating
        cafe.num_reviews = rel.num_reviews

        cafe.user_status = rel.status
        cafe.relationship_date = rel.updated_at
        cafe.private_note = rel.private_note
        cafe.second_impression = rel.second_impression

        if rel.status == CafeRelationship.WANT_TO_GO:
            want_to_go.append(cafe)

        elif rel.status == CafeRelationship.WANT_TO_RETURN:
            want_to_return.append(cafe)

        elif rel.status == CafeRelationship.VISITED:
            visited.append(cafe)

    return render(
        request,
        "reviews/favorite_cafes.html",
        {
            "want_to_go": want_to_go,
            "want_to_return": want_to_return,
            "visited": visited,

            "want_to_go_count": len(want_to_go),
            "want_to_return_count": len(want_to_return),
            "visited_count": len(visited),
        }
    )

@login_required
@require_POST
def update_cafe_note(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    relationship = CafeRelationship.objects.filter(
        user=request.user,
        cafe=cafe,
    ).first()

    # ✨ no permitir notas sin relación emocional
    if not relationship:

        messages.warning(
            request,
            "Primero sumá este café a tu recorrido ☕"
        )

        return redirect(
            "reviews:cafe_detail",
            cafe_id=cafe.id
        )

    note = (
        request.POST.get("private_note", "")
        .strip()
    )

    # ✨ evitar notas enormes
    note = note[:500]

    relationship.private_note = note
    relationship.save(update_fields=["private_note",])

    if note:

        messages.success(
            request,
            "Tu nota personal quedó guardada ✨"
        )

    else:

        messages.info(
            request,
            "Nota eliminada."
        )

    return redirect(
        "reviews:cafe_detail",
        cafe_id=cafe.id
    )

@login_required
@require_POST
def set_collection(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    relationship = get_object_or_404(
        CafeRelationship,
        user=request.user,
        cafe=cafe,
    )

    value = request.POST.get("collection")

    valid = [
        "read",
        "work",
        "slow",
        "rain",
        "talk",
    ]

    if value not in valid:
        return redirect("reviews:cafe_detail", cafe_id=cafe.id)

    relationship.collection = value
    relationship.save(update_fields=["collection"])

    messages.success(
        request,
        "✨ Guardado en tu mapa personal."
    )

    return redirect(
        "reviews:cafe_detail",
        cafe_id=cafe.id
    )

@login_required
def save_whisper(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    today = timezone.now().date()

    already_left = CafeWhisper.objects.filter(
        user=request.user,
        cafe=cafe,
        created_at__date=today,
    ).exists()

    if already_left:
        messages.warning(
            request,
            "Ya dejaste tu huella de hoy. Mañana podés sumar otra ☕"
        )
        return redirect("reviews:cafe_detail", cafe_id=cafe.id)

    text = request.POST.get("text", "").strip()

    if not text:
        messages.warning(
            request,
            "Escribí una huella."
        )
        return redirect("reviews:cafe_detail", cafe_id=cafe.id)

    CafeWhisper.objects.create(
        user=request.user,
        cafe=cafe,
        text=text[:40],
    )

    reward_result = award_points(
        user=request.user,
        cafe=cafe,
        action=RewardActionRule.Action.WHISPER,
    )

    if (
        reward_result
        and reward_result.get("unlocked_rewards")
    ):
        request.session["reward_celebration"] = [
            {
                **reward,
                "expires_at": (
                    reward["expires_at"].isoformat()
                    if reward.get("expires_at")
                    else None
                ),
            }
            for reward in reward_result["unlocked_rewards"]
        ]

    messages.success(
        request,
        "Esa sensación ya forma parte de este café ✨"
    )

    return redirect("reviews:cafe_detail", cafe_id=cafe.id)


@login_required
def report_whisper(request, whisper_id):

    whisper = get_object_or_404(CafeWhisper, id=whisper_id)

    whisper.reports_count = F("reports_count") + 1
    whisper.save(update_fields=["reports_count"])

    whisper.refresh_from_db()

    if whisper.reports_count >= 3:
        whisper.is_hidden = True
        whisper.save(update_fields=["is_hidden"])

    messages.success(
        request,
        "Gracias. Revisaremos esa huella."
    )

    return redirect("reviews:cafe_detail", cafe_id=whisper.cafe.id)

@login_required
@require_POST
def set_second_impression(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    relationship = get_object_or_404(
        CafeRelationship,
        user=request.user,
        cafe=cafe,
        status=CafeRelationship.VISITED,
    )

    value = request.POST.get("second_impression")

    valid_values = [
        "better",
        "as_expected",
        "didnt_connect",
    ]

    if value not in valid_values:

        messages.error(
            request,
            "Respuesta inválida."
        )

        return redirect(
            "reviews:cafe_detail",
            cafe_id=cafe.id
        )

    relationship.second_impression = value

    relationship.save(update_fields=[
        "second_impression",
    ])

    messages.success(
        request,
        "✨ Segunda impresión guardada."
    )

    return redirect(
        "reviews:cafe_detail",
        cafe_id=cafe.id
    )

@login_required
@require_POST
def set_cafe_status(request, cafe_id):

    # ⛔ Bloqueo si email no está verificado
    if not EmailAddress.objects.filter(
        user=request.user,
        verified=True
    ).exists():

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "ok": False,
                    "error": "email_not_verified",
                    "message": "Confirmá tu email para guardar cafeterías."
                },
                status=403
            )

        messages.warning(
            request,
            "Confirmá tu email para guardar cafeterías."
        )
        return redirect("account_email_verification_sent")

    rl = rate_limit(
        key=f"cafe-status:{request.user.id}",
        limit=20,
        window_seconds=60,
        ajax=True,
        message="Demasiadas acciones en poco tiempo."
    )

    if rl:
        return rl

    cafe = get_object_or_404(Cafe, id=cafe_id)

    status = request.POST.get("status")

    valid_statuses = [
        CafeRelationship.WANT_TO_GO,
        CafeRelationship.WANT_TO_RETURN,
        CafeRelationship.VISITED,
    ]

    if status not in valid_statuses:

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "ok": False,
                    "error": "invalid_status"
                },
                status=400
            )

        messages.error(request, "Estado inválido.")
        return redirect(
            "reviews:cafe_detail",
            cafe_id=cafe.id
        )

    relationship, created = CafeRelationship.objects.get_or_create(
        user=request.user,
        cafe=cafe,
        defaults={"status": status}
    )

    removed = False

    if not created:

        # mismo botón = desactivar
        if relationship.status == status:
            relationship.delete()
            removed = True

        else:
            relationship.status = status
            relationship.save()

    reward_result = None

    if not removed:

        if status == CafeRelationship.WANT_TO_GO:
            reward_result = award_points(
                user=request.user,
                cafe=cafe,
                action=RewardActionRule.Action.WANT_TO_GO,
            )

        elif status in [
            CafeRelationship.WANT_TO_RETURN,
            CafeRelationship.VISITED,
        ]:
            reward_result = award_points(
                user=request.user,
                cafe=cafe,
                action=RewardActionRule.Action.RELATIONSHIP_PROGRESS,
            )

        if (
            reward_result
            and reward_result.get("unlocked_rewards")
            and request.headers.get("x-requested-with") != "XMLHttpRequest"
        ):
            request.session["reward_celebration"] = [
                {
                    **reward,
                    "expires_at": (
                        reward["expires_at"].isoformat()
                        if reward.get("expires_at")
                        else None
                    ),
                }
                for reward in reward_result["unlocked_rewards"]
            ]

    status_labels = {
        CafeRelationship.WANT_TO_GO: "☕ Quiero ir",
        CafeRelationship.WANT_TO_RETURN: "❤️ Quiero volver",
        CafeRelationship.VISITED: "✔️ Ya fui",
    }

    active_status = None if removed else status

    # mensajes flash
    if removed:
        messages.info(
            request,
            f"{cafe.name} eliminado de tu lista."
        )
    else:
        messages.success(
            request,
            f"{cafe.name}: {status_labels[status]}"
        )

    # AJAX
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "ok": True,
            "status": active_status,
            "removed": removed,
            "reward": reward_result,
        })

    return redirect("reviews:cafe_detail",cafe_id=cafe.id)

@login_required
@require_POST
def check_in_cafe(request, cafe_id):

    cafe = get_object_or_404(Cafe, id=cafe_id)

    try:
        detected_latitude = float(
            request.POST.get("latitude")
        )
        detected_longitude = float(
            request.POST.get("longitude")
        )
    except (TypeError, ValueError):
        return JsonResponse(
            {
                "success": False,
                "error": "invalid_coordinates",
                "message": "No pudimos validar tu ubicación.",
            },
            status=400,
        )

    if cafe.latitude is None or cafe.longitude is None:
        return JsonResponse(
            {
                "success": False,
                "error": "cafe_without_coordinates",
                "message": (
                    "Esta cafetería todavía no tiene "
                    "una ubicación precisa cargada."
                ),
            },
            status=400,
        )

    reward_settings = RewardSettings.objects.first()

    radius_meters = (
        reward_settings.check_in_radius_meters
        if reward_settings is not None
        else 150
    )

    distance_meters = calculate_distance_meters(
        detected_latitude,
        detected_longitude,
        float(cafe.latitude),
        float(cafe.longitude),
    )

    is_valid = distance_meters <= radius_meters

    check_in = CafeCheckIn.objects.create(
        user=request.user,
        cafe=cafe,
        latitude=detected_latitude,
        longitude=detected_longitude,
        distance_meters=distance_meters,
        is_valid=is_valid,
    )

    reward_result = None

    if is_valid:
        reward_result = award_points(
            user=request.user,
            cafe=cafe,
            action=RewardActionRule.Action.CHECK_IN,
        )

    return JsonResponse(
        {
            "success": True,
            "cafe_id": cafe.id,
            "is_valid": is_valid,
            "distance_meters": round(
                distance_meters,
                1,
            ),
            "allowed_radius_meters": radius_meters,
            "reward": reward_result,
            "check_in_id": check_in.id,
        }
    )

@login_required
def edit_owner_reply(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if request.user != review.cafe.owner:
        raise PermissionDenied("No sos el dueño de esta cafetería.")

    if request.method == 'POST':
        review.owner_reply = request.POST.get('reply', '').strip()
        review.save()
        key = make_template_fragment_key("cafe_reviews_list", [review.cafe_id])
        cache.delete(key)
        messages.success(request, "Respuesta del dueño actualizada correctamente.")

    return redirect('reviews:owner_reviews')


def nearby_cafes(request):
    try:
        lat = float(request.GET.get('lat'))
        lon = float(request.GET.get('lon'))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Coordenadas inválidas'}, status=400)

    def haversine(lat1, lon1, lat2, lon2):
        from math import radians, sin, cos, asin, sqrt
        R = 6371.0
        dlat = radians(lat2 - lat1)
        dlon = radians(lon2 - lon1)
        a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
        c = 2 * asin(sqrt(a))
        return R * c

    cafes = Cafe.objects.exclude(latitude__isnull=True).exclude(longitude__isnull=True)
    cafes_con_distancia = []

    for cafe in cafes:
        distancia = haversine(lat, lon, cafe.latitude, cafe.longitude)
        cafes_con_distancia.append((cafe, distancia))

    cafes_ordenados = sorted(cafes_con_distancia, key=lambda x: x[1])[:10]

    data = [
        {
            'name': c.name,
            'address': c.address,
            'location': c.location,
            'distance_km': round(dist, 2),
            'url': reverse('reviews:cafe_detail', kwargs={'cafe_id': c.id}),
        }
        for c, dist in cafes_ordenados
    ]

    return JsonResponse(data, safe=False)


def asignar_plan(cafe, nivel: int):
    if nivel == 0:
        cafe.visibility_level = 0
        cafe.save(update_fields=["visibility_level"])
        return True
    return False


@login_required
def cambiar_visibilidad(request, cafe_id):
    cafe = get_object_or_404(Cafe, id=cafe_id)

    if request.user != cafe.owner:
        return HttpResponseForbidden("No tenés permiso para editar este café.")

    if request.method == 'POST':
        try:
            nuevo_nivel = int(request.POST.get('visibility_level'))
        except (TypeError, ValueError):
            messages.error(request, "Nivel inválido.")
            return redirect('reviews:owner_dashboard')

        if nuevo_nivel == 0:
            asignar_plan(cafe, 0)
            messages.success(request, "Se activó el plan gratuito.")
            return redirect('reviews:owner_dashboard')

        link = getattr(settings, "PAYMENT_LINKS", {}).get(nuevo_nivel)
        if not getattr(settings, "PLAN_UPGRADES_ENABLED", False) or not link:
            messages.info(request, "Los planes pagos todavía no están disponibles. Te avisamos pronto.")
            return redirect('reviews:planes')

        return redirect(f"{link}?cafe={cafe.id}&user={request.user.id}")

    return redirect('reviews:owner_dashboard')


@login_required
def plan_checkout_redirect(request, cafe_id, nivel):
    cafe = get_object_or_404(Cafe, id=cafe_id, owner=request.user)
    try:
        nivel = int(nivel)
    except (TypeError, ValueError):
        messages.error(request, "Nivel inválido.")
        return redirect('reviews:planes')

    if nivel == 0:
        messages.info(request, "El plan gratuito ya está activo.")
        return redirect('reviews:planes')

    link = getattr(settings, "PAYMENT_LINKS", {}).get(nivel)
    if not getattr(settings, "PLAN_UPGRADES_ENABLED", False) or not link:
        messages.info(request, "Los planes pagos estarán disponibles pronto.")
        return redirect('reviews:planes')

    return redirect(f"{link}?cafe={cafe.id}&user={request.user.id}")


@login_required
def planes_view(request):
    if not request.user.is_owner:
        raise PermissionDenied("Solo los dueños pueden ver los planes.")

    if request.method == 'POST':
        cafe_id = request.POST.get('cafe_id')
        nivel = request.POST.get('nivel')
        cafe = get_object_or_404(Cafe, id=cafe_id, owner=request.user)

        try:
            nivel = int(nivel)
        except (TypeError, ValueError):
            messages.error(request, "Nivel inválido.")
            return redirect('reviews:planes')

        if nivel == 0:
            asignar_plan(cafe, 0)
            messages.success(request, "Plan gratuito activado.")
            return redirect('reviews:planes')

        return redirect('reviews:plan_checkout_redirect', cafe_id=cafe.id, nivel=nivel)

    cafes = Cafe.objects.filter(owner=request.user)
    return render(request, 'reviews/planes.html', {
        'cafes': cafes,
        'upgrades_enabled': getattr(settings, "PLAN_UPGRADES_ENABLED", False),
    })


def mapa_cafes(request):
    cafes_qs = Cafe.objects.exclude(latitude__isnull=True, longitude__isnull=True)

    BOOL_FIELDS = [
        "is_pet_friendly", "has_wifi", "has_outdoor_seating", "is_vegan_friendly",
        "has_parking", "is_accessible", "has_vegetarian_options", "serves_breakfast",
        "serves_alcohol", "has_books_or_games", "has_air_conditioning",
        "has_gluten_free_options", "has_specialty_coffee", "has_artisanal_pastries",
    ]

    cafes_data = []
    for c in cafes_qs:
        item = {
            "id": c.id,
            "name": c.name,
            "latitude": float(c.latitude) if c.latitude is not None else None,
            "longitude": float(c.longitude) if c.longitude is not None else None,
            "address": c.address,
            "location": c.location,
            "url": reverse("reviews:cafe_detail", kwargs={"cafe_id": c.id}),
        }
        for f in BOOL_FIELDS:
            item[f] = bool(getattr(c, f, False))
        cafes_data.append(item)

    return render(
        request,
        "reviews/mapa_cafes.html",
        {"cafes_json": json.dumps(cafes_data, cls=DjangoJSONEncoder)},
    )


@login_required
def analytics_dashboard(request):
    if not request.user.is_owner:
        raise PermissionDenied("Solo los dueños pueden ver analíticas.")

    cafes_owner = Cafe.objects.filter(owner=request.user).order_by("name")
    if not cafes_owner.exists():
        return render(request, "reviews/analytics_dashboard.html", {
            "cafes": cafes_owner, "cafe": None,
            "labels_json": "[]", "views_json": "[]",
            "totals": {"views": 0, "favorites": 0, "reviews": 0},
        })

    selected_id = request.GET.get("cafe")
    if selected_id:
        cafe = get_object_or_404(Cafe, id=selected_id, owner=request.user)
    else:
        cafe = cafes_owner.first()

    totals = {
        "views": CafeStat.objects.filter(cafe=cafe).aggregate(s=Sum("views"))["s"] or 0,
        "favorites": CafeRelationship.objects.filter(cafe=cafe).count(),
        "reviews": cafe.reviews.count(),
    }

    today = timezone.localdate()
    start = today - timedelta(days=29)
    qs = (
        CafeStat.objects.filter(cafe=cafe, date__range=[start, today])
        .values("date").annotate(v=Sum("views"))
    )
    by_date = {row["date"]: (row["v"] or 0) for row in qs}

    labels, values = [], []
    for i in range(30):
        d = start + timedelta(days=i)
        labels.append(d.strftime("%d/%m"))
        values.append(by_date.get(d, 0))

    context = {
        "cafes": cafes_owner,
        "cafe": cafe,
        "totals": totals,
        "labels_json": json.dumps(labels),
        "views_json": json.dumps(values),
    }
    return render(request, "reviews/analytics_dashboard.html", context)


@require_POST
@login_required
def toggle_review_like(request, review_id):
    review = get_object_or_404(Review, pk=review_id)

    obj, created = ReviewLike.objects.get_or_create(review=review, user=request.user)
    if not created:
        obj.delete()
        liked = False
    else:
        liked = True

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        count = ReviewLike.objects.filter(review=review).count()
        return JsonResponse({"ok": True, "liked": liked, "count": count})

    return redirect("reviews:cafe_detail", cafe_id=review.cafe_id)


@login_required
def report_review(request, review_id):
    review = get_object_or_404(Review, pk=review_id)

    if request.method == "POST":
        form = ReviewReportForm(request.POST)
        if form.is_valid():
            pending_exists = ReviewReport.objects.filter(
                review=review, user=request.user, status=ReviewReport.Status.PENDING
            ).exists()
            if pending_exists:
                messages.info(request, "Ya enviaste un reporte para esta reseña. Está en revisión.")
                return redirect("reviews:cafe_detail", cafe_id=review.cafe_id)

            rep = form.save(commit=False)
            rep.review = review
            rep.user = request.user
            rep.save()
            messages.success(request, "¡Gracias! Recibimos tu denuncia y la revisaremos.")
            return redirect("reviews:cafe_detail", cafe_id=review.cafe_id)
    else:
        form = ReviewReportForm()

    return render(
        request,
        "reviews/reports/report_form.html",
        {"review": review, "form": form}
    )

@staff_member_required
def founder_analytics(request):
    today = timezone.localdate()

    range_param = request.GET.get("range")
    date_from = request.GET.get("from")
    date_to = request.GET.get("to")

    if range_param == "7":
        start_date = today - timedelta(days=6)
        end_date = today
    elif range_param == "30":
        start_date = today - timedelta(days=29)
        end_date = today
    elif date_from and date_to:
        try:
            start_date = datetime.fromisoformat(date_from).date()
            end_date = datetime.fromisoformat(date_to).date()
        except ValueError:
            start_date = None
            end_date = None
    else:
        start_date = None
        end_date = None

    cafes = Cafe.objects.select_related("owner")

    if start_date and end_date:
        cafes = cafes.annotate(
            total_views=Sum(
                "stats__views",
                filter=Q(stats__date__range=(start_date, end_date))
            )
        )
    else:
        cafes = cafes.annotate(
            total_views=Sum("stats__views")
        )

    cafes = cafes.annotate(
        total_reviews=Count("reviews", distinct=True),
        total_favorites=Count("relationships", distinct=True),
        avg_rating=Avg("reviews__rating"),
    ).order_by(F("total_views").desc(nulls_last=True))
    # === TOTALES GLOBALES (KPIs) ===
    ratings = [c.avg_rating for c in cafes if c.avg_rating]

    totals = {
        "views": sum(c.total_views or 0 for c in cafes),
        "reviews": sum(c.total_reviews or 0 for c in cafes),
        "favorites": sum(c.total_favorites or 0 for c in cafes),
        "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
    }

    # === TOP CAFÉS POR VISITAS ===
    top_cafes = (
        cafes
        .filter(total_views__gt=0)
        .order_by("-total_views")[:5]
    )

    # === EVOLUCIÓN DIARIA DE VISITAS (GLOBAL) ===
    stats_qs = CafeStat.objects.filter(
        cafe__in=cafes.values_list("id", flat=True)
    )
    if start_date and end_date:
        stats_qs = stats_qs.filter(date__range=(start_date, end_date))

    daily = (
        stats_qs
        .values("date")
        .annotate(total=Sum("views"))
        .order_by("date")
    )

    labels = [d["date"].strftime("%d/%m") for d in daily]
    values = [d["total"] or 0 for d in daily]

    export = request.GET.get("export")

    if export == "excel":
        return export_founder_excel(cafes)

    return render(
        request,
        "reviews/founder_analytics.html",
        {
            "cafes": cafes,
            "top_cafes": top_cafes,
            "totals": totals,
            "labels": labels,
            "values": values,
            "range": range_param,
            "from": date_from,
            "to": date_to,
        }
    )


def export_founder_excel(cafes):
    wb = Workbook()
    ws = wb.active
    ws.title = "Founder Analytics"

    headers = [
        "Café",
        "Dueño",
        "Email dueño",
        "Zona",
        "Plan",
        "Visitas",
        "Reviews",
        "Favoritos",
        "Rating promedio",
        "Creado",
    ]
    ws.append(headers)

    PLAN_MAP = {
        0: "Gratis",
        1: "Destacado",
        2: "Premium",
    }

    for c in cafes:
        ws.append([
            c.name,
            c.owner.get_full_name() or c.owner.email,
            c.owner.email,
            c.location,
            PLAN_MAP.get(c.visibility_level),
            c.total_views or 0,
            c.total_reviews,
            c.total_favorites,
            round(c.avg_rating, 1) if c.avg_rating else "",
            c.created_at.strftime("%Y-%m-%d"),
        ])

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="gota_founder_analytics.xlsx"'

    wb.save(response)
    return response

@staff_member_required
def descargar_todos_qr(request):
    from PIL import Image, ImageDraw, ImageFont

    # parámetros
    try:
        limit = int(request.GET.get("limit", 50))
    except (TypeError, ValueError):
        limit = 50

    try:
        offset = int(request.GET.get("offset", 0))
    except (TypeError, ValueError):
        offset = 0

    zona = request.GET.get("zona", "").strip()

    # límites de seguridad
    if limit <= 0:
        limit = 50
    if limit > 100:
        limit = 100
    if offset < 0:
        offset = 0

    cafes = Cafe.objects.all().order_by("id")

    if zona:
        cafes = cafes.filter(location__icontains=zona)

    cafes = cafes[offset:offset + limit]

    response = HttpResponse(content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="qr_gota_cafes_{offset}_{offset+limit}.zip"'

    zip_buffer = zipfile.ZipFile(response, "w")

    logo_path = os.path.join(settings.BASE_DIR, "static/images/gota-og.png")

    for cafe in cafes:
        review_url = request.build_absolute_uri(
            reverse("reviews:create_review", args=[cafe.id])
        )

        # generar QR
        qr = qrcode.make(review_url).convert("RGB")
        qr = qr.resize((900, 900))

        # lienzo final
        width = 1000
        height = 1400
        img = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(img)

        # logo
        try:
            logo = Image.open(logo_path).convert("RGBA")
            logo.thumbnail((350, 350))
            img.paste(logo, ((width - logo.width) // 2, 40), logo)
            top_after_logo = 40 + logo.height + 40
        except Exception:
            top_after_logo = 120

        # pegar QR
        qr_x = (width - qr.width) // 2
        img.paste(qr, (qr_x, top_after_logo))

        # nombre del café
        text = cafe.name

        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", 60)
        except Exception:
            font = ImageFont.load_default()

        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_x = (width - text_w) // 2
        text_y = top_after_logo + qr.height + 40

        draw.text((text_x, text_y), text, fill="black", font=font)

        # guardar en zip
        buffer = BytesIO()
        img.save(buffer, format="PNG")

        safe_name = "".join(c for c in cafe.name if c.isalnum() or c in (" ", "_", "-")).strip()
        filename = f"{safe_name.replace(' ', '_').lower()}.png"

        zip_buffer.writestr(filename, buffer.getvalue())

    zip_buffer.close()
    return response

@login_required
def my_gotas(request):
    reward_settings = RewardSettings.objects.first()

    program_starts_at = (
        reward_settings.program_starts_at
        if reward_settings
        else None
    )

    transactions = (
        UserPointTransaction.objects
        .filter(user=request.user)
        .select_related("cafe")
    )

    if program_starts_at:
        transactions = transactions.filter(
            created_at__gte=program_starts_at
        )
    else:
        transactions = transactions.none()

    balance = transactions.aggregate(
        total=Sum("points")
    )["total"] or 0

    recent_transactions = transactions[:10]

    milestone_points = get_reward_milestones(
        settings_obj=reward_settings,
        balance=balance,
        include_next=True,
    )

    milestones = [
        {
            "points_required": points,
            "reached": balance >= points,
        }
        for points in milestone_points
    ]

    next_milestone = next(
        (
            milestone
            for milestone in milestones
            if not milestone["reached"]
        ),
        None,
    )

    milestone_values = [
        milestone["points_required"]
        for milestone in milestones
    ]

    if next_milestone:
        gotas_to_next = (
            next_milestone["points_required"] - balance
        )
    else:
        gotas_to_next = 0


    # Escala visual de la línea de progreso.
    # La línea mantiene siempre el mismo ancho:
    # los hitos se redistribuyen proporcionalmente.
    scale_max = max(
        milestone_values[-1] if milestone_values else 0,
        balance,
        1,
    )


    display_milestones = [
        {
            "points_required": milestone["points_required"],
            "reached": milestone["reached"],
            "position_percent": round(
                (milestone["points_required"] / scale_max) * 100
            ),
        }
        for milestone in milestones
    ]


    current_position_percent = round(
        min(
            100,
            (balance / scale_max) * 100,
        )
    )

    available_coupons = (
        UserCoupon.objects
        .filter(
            user=request.user,
            status=UserCoupon.Status.AVAILABLE,
        )
        .select_related("cafe", "reward")
        .order_by("-obtained_at")
    )

    pending_unlocks = (
        UserRewardUnlock.objects
        .filter(
            user=request.user,
            status=UserRewardUnlock.Status.PENDING,
        )
        .order_by("points_required")
    )

    return render(
        request,
        "reviews/my_gotas.html",
        {
            "balance": balance,
            "recent_transactions": recent_transactions,
            "milestones": milestones,
            "next_milestone": next_milestone,
            "available_coupons": available_coupons,
            "pending_unlocks": pending_unlocks,
            "display_milestones": display_milestones,
            "current_position_percent": current_position_percent,
            "gotas_to_next": gotas_to_next,
        },
    )

@login_required
def reward_unlock_options(request, unlock_id):
    unlock = get_object_or_404(
        UserRewardUnlock,
        id=unlock_id,
        user=request.user,
        status=UserRewardUnlock.Status.PENDING,
    )

    selected_location = (
        request.GET.get("location", "")
        .strip()
    )

    locations = get_reward_locations_for_unlock(
        unlock=unlock,
    )

    available_location_names = {
        item["name"]
        for item in locations
    }

    if (
        selected_location
        and selected_location not in available_location_names
    ):
        selected_location = ""

    if selected_location:
        reward_options = get_reward_options_for_location(
            unlock=unlock,
            location=selected_location,
        )

        options_status = "manual_location"
        radius_km = None

    else:
        options = get_reward_options_for_unlock(
            unlock=unlock,
        )

        reward_options = options["rewards"]
        options_status = options["status"]
        radius_km = options["radius_km"]

    return render(
        request,
        "reviews/reward_unlock_options.html",
        {
            "unlock": unlock,
            "reward_options": reward_options,
            "options_status": options_status,
            "radius_km": radius_km,
            "locations": locations,
            "selected_location": selected_location,
        },
    )

@login_required
@require_POST
def claim_reward_unlock(request, unlock_id):
    reward_id = request.POST.get("reward_id")
    selected_location = (
        request.POST.get("location", "")
        .strip()
    )

    if not reward_id or not reward_id.isdigit():
        messages.error(
            request,
            "No pudimos identificar el beneficio elegido.",
        )
        return redirect(
            "reviews:reward_unlock_options",
            unlock_id=unlock_id,
        )

    result = claim_reward_from_unlock(
        user=request.user,
        unlock_id=unlock_id,
        reward_id=int(reward_id),
        location=selected_location or None,
    )

    if result["ok"]:
        coupon = result["coupon"]

        messages.success(
            request,
            "¡Listo! Tu beneficio ya está disponible.",
        )

        return redirect(
            "reviews:coupon_detail",
            coupon_id=coupon.id,
        )

    reason = result.get("reason")

    error_messages = {
        "unlock_not_found": "No encontramos este beneficio desbloqueado.",
        "unlock_already_claimed": "Este beneficio ya fue elegido.",
        "reward_not_offered": "Este beneficio ya no está disponible para esta elección.",
        "reward_not_available": "Este beneficio ya no está disponible.",
        "reward_out_of_stock": "Este beneficio se quedó sin disponibilidad.",
    }

    messages.error(
        request,
        error_messages.get(
            reason,
            "No pudimos elegir el beneficio. Probá nuevamente.",
        ),
    )

    return redirect(
        "reviews:reward_unlock_options",
        unlock_id=unlock_id,
    )

@login_required
def coupon_detail(request, coupon_id):
    coupon = get_object_or_404(
        UserCoupon.objects.select_related("cafe", "reward"),
        id=coupon_id,
        user=request.user,
        status=UserCoupon.Status.AVAILABLE,
    )

    if coupon.expires_at and coupon.expires_at <= timezone.now():
        coupon.status = UserCoupon.Status.EXPIRED
        coupon.save(update_fields=["status"])

        messages.info(
            request,
            "Este beneficio ya venció.",
        )

        return redirect("reviews:my_gotas")

    return render(
        request,
        "reviews/coupon_detail.html",
        {
            "coupon": coupon,
        },
    )

@login_required
@require_POST
def redeem_coupon(request):
    if not request.user.is_owner:
        return JsonResponse(
            {
                "success": False,
                "error": "not_owner",
                "message": "Solo los dueños pueden canjear beneficios.",
            },
            status=403,
        )

    qr_token = request.POST.get("qr_token", "").strip()
    code = request.POST.get("code", "").strip().upper()

    if not qr_token and not code:
        return JsonResponse(
            {
                "success": False,
                "error": "missing_coupon",
                "message": "Ingresá un código o escaneá un QR.",
            },
            status=400,
        )

    with transaction.atomic():

        coupons = UserCoupon.objects.select_for_update().select_related(
            "cafe",
            "reward",
        )

        if qr_token:
            coupon = coupons.filter(
                qr_token=qr_token,
            ).first()
        else:
            coupon = coupons.filter(
                code=code,
            ).first()

        if coupon is None:
            return JsonResponse(
                {
                    "success": False,
                    "error": "coupon_not_found",
                    "message": "No encontramos ese beneficio.",
                },
                status=404,
            )

        if coupon.cafe.owner_id != request.user.id:
            return JsonResponse(
                {
                    "success": False,
                    "error": "wrong_cafe",
                    "message": (
                        "Este beneficio pertenece a otra cafetería."
                    ),
                },
                status=403,
            )

        if coupon.status != UserCoupon.Status.AVAILABLE:
            return JsonResponse(
                {
                    "success": False,
                    "error": "coupon_not_available",
                    "message": "Este beneficio ya no está disponible.",
                },
                status=409,
            )

        if (
            coupon.expires_at
            and coupon.expires_at <= timezone.now()
        ):
            coupon.status = UserCoupon.Status.EXPIRED
            coupon.save(update_fields=["status"])

            return JsonResponse(
                {
                    "success": False,
                    "error": "coupon_expired",
                    "message": "Este beneficio ya venció.",
                },
                status=410,
            )

        coupon.status = UserCoupon.Status.USED
        coupon.used_at = timezone.now()
        coupon.used_by = request.user

        coupon.save(
            update_fields=[
                "status",
                "used_at",
                "used_by",
            ]
        )

    return JsonResponse(
        {
            "success": True,
            "coupon": {
                "id": coupon.id,
                "code": coupon.code,
                "reward_text": coupon.reward_text_snapshot,
                "cafe_name": coupon.cafe.name,
            },
            "message": "Beneficio canjeado correctamente.",
        }
    )

@login_required
def redeem_coupon_page(request):
    if not request.user.is_owner:
        messages.error(
            request,
            "Solo los dueños pueden acceder al canje de beneficios.",
        )
        return redirect("home")

    return render(
        request,
        "reviews/redeem_coupon.html",
    )