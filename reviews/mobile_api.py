from math import atan2, cos, radians, sin, sqrt

from django.shortcuts import get_object_or_404
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Avg, Sum

from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from django.utils import timezone
from datetime import timedelta

from .sensory_tags import (
    SENSORY_REVIEW_TAG_GROUPS,
    SENSORY_REVIEW_TAG_NAMES,
)

from reviews.utils.geo import haversine_distance
from reviews.utils.localities import matching_locations
from reviews.utils.plans import PLANS, search_by_plan, with_card_stats
from reviews.utils.view_stats import register_view
from reviews.models import (
    Cafe,
    CafeCheckIn,
    CafeRelationship,
    CafeWhisper,
    CafeWhisperReport,
    CafeReward,
    Review,
    ReviewReport,
    RewardClaim,
    UserBlock,
    RewardActionRule,
    RewardSettings,
    UserPointTransaction,
    UserCoupon,
    UserRewardUnlock,
    Tag,
)

from reviews.rewards import (
    award_points,
    claim_reward_from_unlock,
    get_reward_locations_for_unlock,
    get_reward_milestones,
    get_reward_options_for_location,
    get_reward_options_for_unlock,
)


from reviews.serializers import (
    CafeSerializer,
    CafeRelationshipSerializer,
    MobileUserSerializer,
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

class CreateCafeAPIView(APIView):
    """
    POST /api/mobile/cafes/create/

    Crea una cafetería para el usuario autenticado.
    La cafetería nace con plan Gratis y estado Sin reclamar.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        if not getattr(request.user, "is_owner", False):
            return Response(
                {
                    "success": False,
                    "error": "not_owner",
                    "message": (
                        "Solo las cuentas de cafetería "
                        "pueden agregar una cafetería."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        nombre = str(
            request.data.get("name", "")
        ).strip()

        direccion = str(
            request.data.get("address", "")
        ).strip()

        localidad = str(
            request.data.get("location", "")
        ).strip()

        provincia = str(
            request.data.get("province", "")
        ).strip()

        if not nombre:
            return Response(
                {
                    "success": False,
                    "error": "name_required",
                    "message": "Ingresá el nombre de la cafetería.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if Cafe.objects.filter(
            name__iexact=nombre
        ).exists():
            return Response(
                {
                    "success": False,
                    "error": "cafe_already_exists",
                    "message": (
                        "Ya existe una cafetería "
                        "con ese nombre en Gota."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(direccion) < 5:
            return Response(
                {
                    "success": False,
                    "error": "invalid_address",
                    "message": (
                        "La dirección debe tener "
                        "al menos 5 caracteres."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not any(
            caracter.isdigit()
            for caracter in direccion
        ):
            return Response(
                {
                    "success": False,
                    "error": "invalid_address",
                    "message": (
                        "La dirección debe incluir un número."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not any(
            caracter.isalpha()
            for caracter in direccion
        ):
            return Response(
                {
                    "success": False,
                    "error": "invalid_address",
                    "message": (
                        "La dirección debe incluir "
                        "un nombre de calle."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not localidad:
            return Response(
                {
                    "success": False,
                    "error": "location_required",
                    "message": "Ingresá la localidad.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not provincia:
            return Response(
                {
                    "success": False,
                    "error": "province_required",
                    "message": "Seleccioná una provincia.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        foto = request.FILES.get("photo1")
        foto2 = request.FILES.get("photo2")
        foto3 = request.FILES.get("photo3")

        if foto is None:
            return Response(
                {
                    "success": False,
                    "error": "photo_required",
                    "message": (
                        "Tenés que subir al menos "
                        "una foto de la cafetería."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        max_size = 4 * 1024 * 1024

        for imagen in [foto, foto2, foto3]:
            if imagen is not None and imagen.size > max_size:
                return Response(
                    {
                        "success": False,
                        "error": "photo_too_large",
                        "message": (
                            "Cada imagen puede pesar como máximo 4 MB."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        instagram = str(
            request.data.get("instagram", "")
        ).strip()

        instagram = instagram.replace("@", "")
        instagram = instagram.replace(
            "https://instagram.com/",
            "",
        )
        instagram = instagram.replace(
            "https://www.instagram.com/",
            "",
        )
        instagram = instagram.strip("/")

        if " " in instagram:
            return Response(
                {
                    "success": False,
                    "error": "invalid_instagram",
                    "message": (
                        "El usuario de Instagram "
                        "no puede contener espacios."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        cafe = Cafe.objects.create(
            owner=request.user,
            name=nombre,
            address=direccion,
            location=localidad,
            province=provincia,

            description=request.data.get(
                "description",
                "",
            ),
            phone=request.data.get(
                "phone",
                "",
            ),
            email=request.data.get(
                "email",
                "",
            ),
            google_maps_url=request.data.get(
                "google_maps_url",
                "",
            ),
            instagram=instagram,

            photo1=foto,
            photo2=foto2,
            photo3=foto3,

            latitude=request.data.get("latitude") or None,
            longitude=request.data.get("longitude") or None,

            has_wifi=request.data.get("has_wifi") == "true",
            has_air_conditioning=request.data.get("has_air_conditioning") == "true",
            has_power_outlets=request.data.get("has_power_outlets") == "true",
            has_outdoor_seating=request.data.get("has_outdoor_seating") == "true",
            has_parking=request.data.get("has_parking") == "true",
            is_accessible=request.data.get("is_accessible") == "true",
            has_baby_changing=request.data.get("has_baby_changing") == "true",

            is_pet_friendly=request.data.get("is_pet_friendly") == "true",
            is_kids_friendly=request.data.get("is_kids_friendly") == "true",

            has_specialty_coffee=request.data.get("has_specialty_coffee") == "true",
            serves_brunch=request.data.get("serves_brunch") == "true",
            serves_breakfast=request.data.get("serves_breakfast") == "true",
            serves_alcohol=request.data.get("serves_alcohol") == "true",
            has_artisanal_pastries=request.data.get("has_artisanal_pastries") == "true",

            is_vegan_friendly=request.data.get("is_vegan_friendly") == "true",
            has_vegetarian_options=request.data.get("has_vegetarian_options") == "true",
            has_gluten_free_options=request.data.get("has_gluten_free_options") == "true",
            has_healthy_options=request.data.get("has_healthy_options") == "true",
            has_sugar_free_options=request.data.get("has_sugar_free_options") == "true",
            has_plant_based_milk=request.data.get("has_plant_based_milk") == "true",

            has_garden=request.data.get("has_garden") == "true",
            has_water_view=request.data.get("has_water_view") == "true",
            has_mountain_view=request.data.get("has_mountain_view") == "true",
            surrounded_by_nature=request.data.get("surrounded_by_nature") == "true",
            has_rooftop=request.data.get("has_rooftop") == "true",
            has_large_windows=request.data.get("has_large_windows") == "true",
            is_old_house=request.data.get("is_old_house") == "true",
            is_historic_building=request.data.get("is_historic_building") == "true",
            inside_bookstore=request.data.get("inside_bookstore") == "true",
            inside_cultural_space=request.data.get("inside_cultural_space") == "true",

            laptop_friendly=request.data.get("laptop_friendly") == "true",
            quiet_space=request.data.get("quiet_space") == "true",

            has_books_or_games=request.data.get("has_books_or_games") == "true",

            visibility_level=0,
        )
        return Response(
            {
                "success": True,
                "message": (
                    "Cafetería agregada correctamente."
                ),
                "cafe": {
                    "id": cafe.id,
                    "name": cafe.name,
                    "location": cafe.location,
                    "province": cafe.province,
                    "visibility_level":
                        cafe.visibility_level,
                    "claim_status":
                        cafe.claim_status,
                },
            },
            status=status.HTTP_201_CREATED,
        )
class MyCafesAPIView(generics.ListAPIView):
    """
    GET /api/mobile/cafes/mine/

    Devuelve las cafeterías del usuario autenticado.
    """

    serializer_class = CafeSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            Cafe.objects
            .filter(owner=self.request.user)
            .order_by("name")
        )


class UpdateCafeAPIView(APIView):
    """
    PATCH /api/mobile/cafes/<cafe_id>/update/

    Actualiza una cafetería del usuario autenticado.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def patch(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
            owner=request.user,
        )

        campos_texto = {
            "name": "name",
            "address": "address",
            "location": "location",
            "province": "province",
            "description": "description",
            "phone": "phone",
            "email": "email",
            "google_maps_url": "google_maps_url",
            "instagram": "instagram",
            "latitude": "latitude",
            "longitude": "longitude",
        }

        for campo_api, campo_modelo in campos_texto.items():
            if campo_api in request.data:
                valor = request.data.get(campo_api)

                if campo_api == "instagram":
                    valor = str(valor or "").strip()
                    valor = valor.replace("@", "")
                    valor = valor.replace(
                        "https://instagram.com/",
                        "",
                    )
                    valor = valor.replace(
                        "https://www.instagram.com/",
                        "",
                    )
                    valor = valor.strip("/")

                if campo_api in ["latitude", "longitude"]:
                    valor = valor or None

                setattr(
                    cafe,
                    campo_modelo,
                    valor,
                )

        campos_booleanos = [
            "has_wifi",
            "has_air_conditioning",
            "has_power_outlets",
            "has_outdoor_seating",
            "has_parking",
            "is_accessible",
            "has_baby_changing",
            "is_pet_friendly",
            "is_kids_friendly",
            "has_specialty_coffee",
            "serves_brunch",
            "serves_breakfast",
            "serves_alcohol",
            "has_artisanal_pastries",
            "is_vegan_friendly",
            "has_vegetarian_options",
            "has_gluten_free_options",
            "has_healthy_options",
            "has_sugar_free_options",
            "has_plant_based_milk",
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
            "laptop_friendly",
            "quiet_space",
            "has_books_or_games",
        ]

        for campo in campos_booleanos:
            if campo in request.data:
                setattr(
                    cafe,
                    campo,
                    request.data.get(campo) == "true",
                )

        max_size = 4 * 1024 * 1024

        for campo_foto in [
            "photo1",
            "photo2",
            "photo3",
        ]:
            nueva_foto = request.FILES.get(
                campo_foto
            )

            if nueva_foto is None:
                continue

            if nueva_foto.size > max_size:
                return Response(
                    {
                        "success": False,
                        "error": "photo_too_large",
                        "message": (
                            "Cada imagen puede pesar "
                            "como máximo 4 MB."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            setattr(
                cafe,
                campo_foto,
                nueva_foto,
            )

        cafe.save()

        return Response(
            {
                "success": True,
                "message": (
                    "Cafetería actualizada correctamente."
                ),
                "cafe_id": cafe.id,
            },
            status=status.HTTP_200_OK,
        )


class ReviewTagsAPIView(APIView):
    """
    GET /api/mobile/review-tags/

    Devuelve las etiquetas activas usadas
    actualmente en el formulario web de reseñas.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        manual_tag_groups = SENSORY_REVIEW_TAG_GROUPS
        nombres = [
            nombre
            for grupo in manual_tag_groups.values()
            for nombre in grupo
        ]

        tags = Tag.objects.filter(
            name__in=nombres,
        )

        tags_por_nombre = {
            tag.name: tag
            for tag in tags
        }

        resultado = []

        for grupo, nombres_grupo in manual_tag_groups.items():
            for nombre in nombres_grupo:
                tag = tags_por_nombre.get(nombre)

                if tag is None:
                    continue

                resultado.append(
                    {
                        "id": tag.id,
                        "name": tag.name,
                        "group": grupo,
                    }
                )

        return Response(
            {
                "tags": resultado,
            },
            status=status.HTTP_200_OK,
        )

class CafeWhispersAPIView(APIView):
    """
    GET /api/mobile/cafes/<cafe_id>/whispers/
    POST /api/mobile/cafes/<cafe_id>/whispers/

    Lista huellas visibles y permite dejar
    una huella por día por usuario.
    """

    permission_classes = [AllowAny]

    def get(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        whispers = (
            CafeWhisper.objects
            .filter(
                cafe=cafe,
                is_hidden=False,
            )
            .order_by("-created_at")
        )

        if request.user.is_authenticated:
            blocked_user_ids = UserBlock.objects.filter(
                user=request.user,
            ).values_list(
                "blocked_user_id",
                flat=True,
            )

            whispers = whispers.exclude(
                user_id__in=blocked_user_ids,
            )

        whispers = whispers[:12]

        data = [
            {
                "id": whisper.id,
                "user_id": whisper.user_id,
                "text": whisper.text,
                "created_at": whisper.created_at.strftime(
                    "%d/%m/%Y"
                ),
            }
            for whisper in whispers
        ]

        return Response(
            {
                "whispers": data,
                "count": len(data),
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, cafe_id):
        if not request.user.is_authenticated:
            return Response(
                {
                    "success": False,
                    "error": "authentication_required",
                    "message": "Ingresá para dejar una huella.",
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        today = timezone.now().date()

        already_left = CafeWhisper.objects.filter(
            user=request.user,
            cafe=cafe,
            created_at__date=today,
        ).exists()

        if already_left:
            return Response(
                {
                    "success": False,
                    "error": "whisper_already_exists_today",
                    "message": (
                        "Ya dejaste tu huella de hoy. "
                        "Mañana podés sumar otra ☕"
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )

        text = str(
            request.data.get("text", "")
        ).strip()

        if not text:
            return Response(
                {
                    "success": False,
                    "error": "text_required",
                    "message": "Escribí una huella.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        whisper = CafeWhisper.objects.create(
            user=request.user,
            cafe=cafe,
            text=text[:40],
        )

        reward_result = award_points(
            user=request.user,
            cafe=cafe,
            action=RewardActionRule.Action.WHISPER,
        )

        return Response(
            {
                "success": True,
                "message": (
                    "Esa sensación ya forma parte de este café ✨"
                ),
                "reward": reward_result,
                "whisper": {
                    "id": whisper.id,
                    "text": whisper.text,
                    "created_at":
                        whisper.created_at.strftime(
                            "%d/%m/%Y"
                        ),
                },
            },
            status=status.HTTP_201_CREATED,
        )

class CreateReviewAPIView(APIView):
    """
    POST /api/mobile/cafes/<cafe_id>/reviews/create/

    Crea una reseña para una cafetería.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        existing_review = Review.objects.filter(
            user=request.user,
            cafe=cafe,
        ).first()

        if existing_review:
            return Response(
                {
                    "success": False,
                    "error": "review_already_exists",
                    "message": (
                        "Ya dejaste una reseña para esta cafetería."
                    ),
                    "review_id": existing_review.id,
                },
                status=status.HTTP_409_CONFLICT,
            )

        rating = request.data.get("rating")
        comment = str(
            request.data.get("comment", "")
        ).strip()

        best_for_plan = str(
            request.data.get("best_for_plan", "")
        ).strip()

        precio_capuccino = request.data.get(
            "precio_capuccino"
        )

        try:
            rating = int(rating)
        except (TypeError, ValueError):
            return Response(
                {
                    "success": False,
                    "error": "invalid_rating",
                    "message": (
                        "Seleccioná una calificación "
                        "entre 1 y 5."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if rating < 1 or rating > 5:
            return Response(
                {
                    "success": False,
                    "error": "invalid_rating",
                    "message": (
                        "Seleccioná una calificación "
                        "entre 1 y 5."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        planes_validos = {
            choice[0]
            for choice in Review.PLAN_CHOICES
        }

        if best_for_plan not in planes_validos:
            return Response(
                {
                    "success": False,
                    "error": "invalid_best_for_plan",
                    "message": (
                        "Elegí para qué plan es mejor "
                        "esta cafetería."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if precio_capuccino in ("", None):
            precio_capuccino = None
        else:
            try:
                precio_capuccino = int(
                    precio_capuccino
                )
            except (TypeError, ValueError):
                return Response(
                    {
                        "success": False,
                        "error": "invalid_price",
                        "message": (
                            "Ingresá un precio válido."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if (
                precio_capuccino < 1000
                or precio_capuccino > 15000
            ):
                return Response(
                    {
                        "success": False,
                        "error": "invalid_price",
                        "message": (
                            "El precio del capuccino "
                            "debe estar entre $1.000 "
                            "y $15.000."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        review = Review.objects.create(
            user=request.user,
            cafe=cafe,
            location=cafe.location,
            rating=rating,
            comment=comment,
            best_for_plan=best_for_plan,
            precio_capuccino=precio_capuccino,
        )

        settings = RewardSettings.objects.first()

        rewards_enabled = bool(
            settings is not None
            and settings.rewards_enabled
            and settings.program_starts_at is not None
            and settings.program_starts_at <= timezone.now()
        )

        valid_hours = (
            settings.check_in_valid_hours
            if settings is not None
            else 72
        )

        check_in_cutoff = timezone.now() - timedelta(
            hours=valid_hours
        )

        if (
            settings is not None
            and settings.program_starts_at is not None
            and settings.program_starts_at > check_in_cutoff
        ):
            check_in_cutoff = settings.program_starts_at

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

        tag_ids = request.data.get("tags", [])

        if not isinstance(tag_ids, list):
            tag_ids = [tag_ids]

        tag_ids = [
            tag_id
            for tag_id in tag_ids
            if str(tag_id).strip()
        ]

        review_tag_bonus_reward = None

        tags = Tag.objects.filter(
            id__in=tag_ids,
            name__in=SENSORY_REVIEW_TAG_NAMES,
        )

        review.tags.set(tags)

        if (
            has_recent_valid_check_in
            and tags.exists()
        ):
            review_tag_bonus_reward = award_points(
                user=request.user,
                cafe=cafe,
                action=RewardActionRule.Action.REVIEW_TAG_BONUS,
            )

        return Response(
            {
                "success": True,
                "message": "Reseña publicada correctamente.",
                "reward": {
                    "base": review_reward,
                    "tag_bonus": review_tag_bonus_reward,
                    "total_points": (
                        (review_reward or {}).get("points", 0)
                        + (review_tag_bonus_reward or {}).get("points", 0)
                    ),
                },
                "rewards_enabled": rewards_enabled,
                "review_reward_eligible": (
                    rewards_enabled and has_recent_valid_check_in
                ),
                "review": {
                    "id": review.id,
                    "rating": review.rating,
                    "comment": review.comment,
                    "best_for_plan": review.best_for_plan,
                    "precio_capuccino":
                        review.precio_capuccino,
                },
            },
            status=status.HTTP_201_CREATED,
        )

class CreateRewardClaimAPIView(APIView):
    """
    POST /api/mobile/reviews/<review_id>/reward-claim/

    Permite solicitar la revisión de una visita
    cuando la reseña no recibió Gotas por falta
    de un check-in válido.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, review_id):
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
                message = (
                    "Ya solicitaste la revisión de esta visita."
                )
            elif existing_claim.status == RewardClaim.Status.APPROVED:
                message = (
                    "Esta solicitud ya fue aprobada."
                )
            else:
                message = (
                    "Esta solicitud ya fue revisada."
                )

            return Response(
                {
                    "success": True,
                    "already_exists": True,
                    "claim": {
                        "id": existing_claim.id,
                        "status": existing_claim.status,
                    },
                    "message": message,
                },
                status=status.HTTP_200_OK,
            )

        claim = RewardClaim.objects.create(
            user=request.user,
            cafe=review.cafe,
            review=review,
        )

        return Response(
            {
                "success": True,
                "already_exists": False,
                "claim": {
                    "id": claim.id,
                    "status": claim.status,
                },
                "message": (
                    "Solicitud enviada. Vamos a revisar tu visita "
                    "y te avisaremos cuando esté resuelta."
                ),
            },
            status=status.HTTP_201_CREATED,
        )

class UpdateReviewAPIView(APIView):
    """
    PUT /api/mobile/reviews/<review_id>/

    Actualiza una reseña del usuario autenticado.
    """

    permission_classes = [IsAuthenticated]

    def put(self, request, review_id):
        review = get_object_or_404(
            Review,
            id=review_id,
            user=request.user,
        )

        rating = request.data.get("rating")

        comment = str(
            request.data.get("comment", "")
        ).strip()

        best_for_plan = str(
            request.data.get("best_for_plan", "")
        ).strip()

        precio_capuccino = request.data.get(
            "precio_capuccino"
        )

        try:
            rating = int(rating)
        except (TypeError, ValueError):
            return Response(
                {
                    "success": False,
                    "error": "invalid_rating",
                    "message": (
                        "Seleccioná una calificación "
                        "entre 1 y 5."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if rating < 1 or rating > 5:
            return Response(
                {
                    "success": False,
                    "error": "invalid_rating",
                    "message": (
                        "Seleccioná una calificación "
                        "entre 1 y 5."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        planes_validos = {
            choice[0]
            for choice in Review.PLAN_CHOICES
        }

        if best_for_plan not in planes_validos:
            return Response(
                {
                    "success": False,
                    "error": "invalid_best_for_plan",
                    "message": (
                        "Elegí para qué plan es mejor "
                        "esta cafetería."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if precio_capuccino in ("", None):
            precio_capuccino = None
        else:
            try:
                precio_capuccino = int(
                    precio_capuccino
                )
            except (TypeError, ValueError):
                return Response(
                    {
                        "success": False,
                        "error": "invalid_price",
                        "message": (
                            "Ingresá un precio válido."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if (
                precio_capuccino < 1000
                or precio_capuccino > 15000
            ):
                return Response(
                    {
                        "success": False,
                        "error": "invalid_price",
                        "message": (
                            "El precio del capuccino "
                            "debe estar entre $1.000 "
                            "y $15.000."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        review.rating = rating
        review.comment = comment
        review.best_for_plan = best_for_plan
        review.precio_capuccino = precio_capuccino

        review.save(
            update_fields=[
                "rating",
                "comment",
                "best_for_plan",
                "precio_capuccino",
            ]
        )

        tag_ids = request.data.get(
            "tags",
            [],
        )

        if not isinstance(tag_ids, list):
            tag_ids = [tag_ids]

        tag_ids = [
            tag_id
            for tag_id in tag_ids
            if str(tag_id).strip()
        ]

        tags = Tag.objects.filter(
            id__in=tag_ids,
            name__in=SENSORY_REVIEW_TAG_NAMES,
        )

        review.tags.set(tags)

        return Response(
            {
                "success": True,
                "message": (
                    "Reseña actualizada correctamente."
                ),
                "review": {
                    "id": review.id,
                    "rating": review.rating,
                    "comment": review.comment,
                    "best_for_plan":
                        review.best_for_plan,
                    "precio_capuccino":
                        review.precio_capuccino,
                },
            },
            status=status.HTTP_200_OK,
        )

class ReportReviewAPIView(APIView):
    """
    POST /api/mobile/reviews/<review_id>/report/

    Permite al usuario autenticado reportar una reseña.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, review_id):
        review = get_object_or_404(
            Review,
            id=review_id,
        )

        if review.user_id == request.user.id:
            return Response(
                {
                    "success": False,
                    "error": "own_review",
                    "message": "No podés reportar tu propia reseña.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = str(
            request.data.get("reason", "")
        ).strip()

        message = str(
            request.data.get("message", "")
        ).strip()

        valid_reasons = {
            choice[0]
            for choice in ReviewReport.Reason.choices
        }

        if reason not in valid_reasons:
            return Response(
                {
                    "success": False,
                    "error": "invalid_reason",
                    "message": "Seleccioná un motivo válido.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing_report = ReviewReport.objects.filter(
            user=request.user,
            review=review,
        ).first()

        if existing_report is not None:
            return Response(
                {
                    "success": False,
                    "error": "already_reported",
                    "message": (
                        "Ya reportaste esta reseña. "
                        "Gracias por ayudarnos a cuidar Gota."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )

        report = ReviewReport.objects.create(
            user=request.user,
            review=review,
            reason=reason,
            message=message or None,
        )

        return Response(
            {
                "success": True,
                "message": (
                    "Gracias. Recibimos tu reporte "
                    "y vamos a revisarlo."
                ),
                "report": {
                    "id": report.id,
                    "review_id": review.id,
                    "reason": report.reason,
                    "status": report.status,
                },
            },
            status=status.HTTP_201_CREATED,
        )

class ReportWhisperAPIView(APIView):
    """
    POST /api/mobile/whispers/<whisper_id>/report/

    Permite reportar una Huella.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, whisper_id):
        whisper = get_object_or_404(
            CafeWhisper,
            id=whisper_id,
        )

        if whisper.user_id == request.user.id:
            return Response(
                {
                    "success": False,
                    "error": "cannot_report_own_whisper",
                    "message": "No podés reportar tu propia Huella.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = request.data.get("reason")
        message = request.data.get("message", "")

        valid_reasons = {
            value
            for value, _ in CafeWhisperReport.Reason.choices
        }

        if reason not in valid_reasons:
            return Response(
                {
                    "success": False,
                    "error": "invalid_reason",
                    "message": "El motivo del reporte no es válido.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        report, created = CafeWhisperReport.objects.get_or_create(
            user=request.user,
            whisper=whisper,
            defaults={
                "reason": reason,
                "message": message,
            },
        )

        if not created:
            return Response(
                {
                    "success": False,
                    "error": "already_reported",
                    "message": "Ya reportaste esta Huella.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        whisper.reports_count += 1
        whisper.save(
            update_fields=["reports_count"],
        )

        return Response(
            {
                "success": True,
                "message": "Gracias. Recibimos tu reporte.",
            },
            status=status.HTTP_201_CREATED,
        )

class BlockUserAPIView(APIView):
    """
    POST /api/mobile/users/<user_id>/block/
    DELETE /api/mobile/users/<user_id>/block/

    Permite bloquear o desbloquear a otro usuario.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, user_id):
        User = get_user_model()

        blocked_user = get_object_or_404(
            User,
            id=user_id,
        )

        if blocked_user.id == request.user.id:
            return Response(
                {
                    "success": False,
                    "error": "cannot_block_self",
                    "message": "No podés bloquearte a vos mismo.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        block, created = UserBlock.objects.get_or_create(
            user=request.user,
            blocked_user=blocked_user,
        )

        return Response(
            {
                "success": True,
                "blocked": True,
                "created": created,
                "blocked_user_id": blocked_user.id,
                "message": "Usuario bloqueado correctamente.",
            },
            status=status.HTTP_200_OK,
        )

    def delete(self, request, user_id):
        deleted_count, _ = UserBlock.objects.filter(
            user=request.user,
            blocked_user_id=user_id,
        ).delete()

        return Response(
            {
                "success": True,
                "blocked": False,
                "removed": deleted_count > 0,
                "blocked_user_id": user_id,
                "message": "Usuario desbloqueado correctamente.",
            },
            status=status.HTTP_200_OK,
        )


def _owner_review_data(review):
    return {
        "id": review.id,
        "user": review.user.public_name,
        "rating": review.rating,
        "comment": review.comment,
        "created_at": timezone.localtime(review.created_at).strftime(
            "%d/%m/%Y"
        ),
        "owner_reply": (review.owner_reply or "").strip(),
    }


class OwnerReviewsAPIView(APIView):
    """
    GET /api/mobile/cafes/<cafe_id>/reviews/

    Todas las reseñas de una cafetería, solo para su dueño.
    Primero las que faltan responder.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, cafe_id):
        cafe = get_object_or_404(Cafe, id=cafe_id, owner=request.user)
        reviews = [
            _owner_review_data(review)
            for review in cafe.reviews.select_related("user").order_by(
                "-created_at", "-id",
            )
        ]
        reviews.sort(key=lambda review: bool(review["owner_reply"]))

        return Response({"cafe": cafe.name, "reviews": reviews})


class ReplyReviewAPIView(APIView):
    """
    PUT /api/mobile/reviews/<review_id>/reply/ {reply}

    El dueño responde, corrige o borra (vacía) su respuesta.
    """

    permission_classes = [IsAuthenticated]
    MAX_LENGTH = 1000

    def put(self, request, review_id):
        review = get_object_or_404(
            Review.objects.select_related("user", "cafe"),
            id=review_id,
            cafe__owner=request.user,
        )
        reply = request.data.get("reply")

        if not isinstance(reply, str) or len(reply.strip()) > self.MAX_LENGTH:
            return Response(
                {
                    "success": False,
                    "message": (
                        "La respuesta puede tener hasta "
                        f"{self.MAX_LENGTH} caracteres."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        review.owner_reply = reply.strip()
        review.save(update_fields=["owner_reply"])

        return Response(
            {"success": True, "review": _owner_review_data(review)}
        )


class CafeDetailAPIView(APIView):
    """
    GET /api/mobile/cafes/<cafe_id>/

    Devuelve el detalle completo de una cafetería.
    """

    permission_classes = [AllowAny]

    def get(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )
        register_view(request, cafe)

        fotos = []

        for field_name in [
            "photo1",
            "photo2",
            "photo3",
        ]:
            field = getattr(
                cafe,
                field_name,
                None,
            )

            if field:
                try:
                    fotos.append(
                        request.build_absolute_uri(
                            field.url,
                        )
                    )
                except ValueError:
                    pass

        tags = list(
            cafe.tags.values_list(
                "name",
                flat=True,
            )
        )

        my_review = None

        if request.user.is_authenticated:
            my_review = Review.objects.filter(
                cafe=cafe,
                user=request.user,
            ).first()

        my_review_data = None

        if my_review:
            my_review_data = {
                "id": my_review.id,
                "rating": my_review.rating,
                "comment": my_review.comment,
                "best_for_plan": my_review.best_for_plan,
                "precio_capuccino": my_review.precio_capuccino,
                "tags": list(
                    my_review.tags.values_list(
                        "id",
                        flat=True,
                    )
                ),
            }

        reviews = (
            cafe.reviews
            .select_related("user")
            .order_by("-created_at")
        )

        if request.user.is_authenticated:
            blocked_user_ids = UserBlock.objects.filter(
                user=request.user,
            ).values_list(
                "blocked_user_id",
                flat=True,
            )

            reviews = reviews.exclude(
                user_id__in=blocked_user_ids,
            )

        reviews = reviews[:5]

        reviews_data = []

        for review in reviews:
            avatar_url = None

            if review.user.avatar:
                try:
                    avatar_url = request.build_absolute_uri(
                        review.user.avatar.url
                    )
                except ValueError:
                    avatar_url = None

            reviews_data.append(
                {
                    "id": review.id,
                    "user_id": review.user_id,
                    "user": review.user.public_name,
                    "avatar": avatar_url,
                    "rating": review.rating,
                    "comment": review.comment,
                    "created_at": review.created_at.strftime(
                        "%d/%m/%Y"
                    ),
                    "owner_reply": review.owner_reply,
                }
            )

        return Response(
            {
                "id": cafe.id,
                "name": cafe.name,
                "location": cafe.location,
                "province": cafe.province,
                "address": cafe.address,
                "description": cafe.description,
                "phone": cafe.phone,
                "google_maps_url": cafe.google_maps_url,
                "instagram": cafe.instagram,
                "average_rating": str(
                    cafe.average_rating()
                ),
                "photos": fotos,
                "latitude": cafe.latitude,
                "longitude": cafe.longitude,
                "has_wifi": cafe.has_wifi,
                "has_air_conditioning":
                    cafe.has_air_conditioning,
                "has_power_outlets":
                    cafe.has_power_outlets,
                "has_outdoor_seating":
                    cafe.has_outdoor_seating,
                "has_parking": cafe.has_parking,
                "is_accessible": cafe.is_accessible,
                "has_baby_changing":
                    cafe.has_baby_changing,
                "is_pet_friendly":
                    cafe.is_pet_friendly,
                "is_kids_friendly":
                    cafe.is_kids_friendly,
                "has_specialty_coffee":
                    cafe.has_specialty_coffee,
                "serves_brunch":
                    cafe.serves_brunch,
                "serves_breakfast":
                    cafe.serves_breakfast,
                "serves_alcohol":
                    cafe.serves_alcohol,
                "has_artisanal_pastries":
                    cafe.has_artisanal_pastries,
                "is_vegan_friendly":
                    cafe.is_vegan_friendly,
                "has_vegetarian_options":
                    cafe.has_vegetarian_options,
                "has_gluten_free_options":
                    cafe.has_gluten_free_options,
                "has_healthy_options":
                    cafe.has_healthy_options,
                "has_sugar_free_options":
                    cafe.has_sugar_free_options,
                "has_plant_based_milk":
                    cafe.has_plant_based_milk,

                "has_garden":
                    cafe.has_garden,
                "has_water_view":
                    cafe.has_water_view,
                "has_mountain_view":
                    cafe.has_mountain_view,
                "surrounded_by_nature":
                    cafe.surrounded_by_nature,
                "has_rooftop":
                    cafe.has_rooftop,
                "has_large_windows":
                    cafe.has_large_windows,
                "is_old_house":
                    cafe.is_old_house,
                "is_historic_building":
                    cafe.is_historic_building,
                "inside_bookstore":
                    cafe.inside_bookstore,
                "inside_cultural_space":
                    cafe.inside_cultural_space,
                "laptop_friendly":
                    cafe.laptop_friendly,
                "quiet_space":
                    cafe.quiet_space,
                "has_books_or_games":
                    cafe.has_books_or_games,
                "tags": tags,
                "reviews": reviews_data,
                "reviews_count": cafe.reviews.count(),
                "my_review": my_review_data,
                "is_owner": (
                    request.user.is_authenticated
                    and cafe.owner_id == request.user.id
                ),
            },
            status=status.HTTP_200_OK,
        )

class PlanSearchAPIView(APIView):
    """
    GET /api/mobile/plan-search/?plan=leer&zona=Quilmes&lat=..&lon=..

    Buscador por zona y plan. Devuelve los resultados en secciones ya
    tituladas, para poder ajustar los textos sin publicar otra app.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        plan = request.query_params.get("plan", "")

        if plan not in PLANS:
            return Response(
                {"success": False, "message": "Elegí un plan."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            lat = float(request.query_params.get("lat", ""))
            lon = float(request.query_params.get("lon", ""))
            located = -90 <= lat <= 90 and -180 <= lon <= 180
        except ValueError:
            located = False

        if not located:
            lat = lon = None

        zone = request.query_params.get("zona", "").strip()
        locations = matching_locations(zone) if zone else None
        candidates = Cafe.objects.all()
        cafes = candidates

        if zone:
            zone = locations[0] if locations else zone
            cafes = candidates.filter(location__in=locations)

        found = search_by_plan(
            plan,
            with_card_stats(cafes),
            zone_locations=locations,
            candidates=candidates,
            user_lat=lat,
            user_lon=lon,
        )
        phrase = PLANS[plan]["phrase"]
        place = f" en {zone}" if zone else ""
        texts = {
            "recommended": (
                f"Recomendadas {phrase}{place}",
                "Las eligió para este plan gente que ya fue.",
            ),
            "related": (
                "También pueden servirte" if found["recommended"]
                else f"Pueden servirte {phrase}{place}",
                "Por lo que ofrecen o por cómo las describen. "
                "Todavía nadie las recomendó para este plan.",
            ),
            "nearby": (
                f"Cerca de {zone}",
                f"Recomendadas {phrase} en zonas vecinas.",
            ),
        }

        return Response({
            "success": True,
            "plan": plan,
            "zone": zone,
            "sections": [
                {
                    "key": key,
                    "title": title,
                    "text": text,
                    "cafes": [
                        self.serialize(cafe, lat, lon) for cafe in found[key]
                    ],
                }
                for key, (title, text) in texts.items() if found[key]
            ],
        })

    def serialize(self, cafe, lat, lon):
        distance = None

        if None not in (lat, lon, cafe.latitude, cafe.longitude):
            distance = round(
                haversine_distance(lat, lon, cafe.latitude, cafe.longitude), 1,
            )

        return {
            **CafeSerializer(cafe, context={"request": self.request}).data,
            "plan_votes": cafe.plan_votes,
            "plan_reasons": cafe.plan_reasons,
            "distance_km": distance,
        }


class RelatedCafesAPIView(APIView):
    """
    GET /api/mobile/cafes/<cafe_id>/related/

    Devuelve hasta 3 cafeterías relacionadas.
    Prioriza misma zona y misma provincia.
    Nunca incluye la cafetería actual.
    """

    permission_classes = [AllowAny]

    def get(self, request, cafe_id):
        cafe_actual = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        cafes_seleccionados = []
        ids_seleccionados = [cafe_actual.id]

        def agregar_cafes(queryset):
            lugares_disponibles = 3 - len(cafes_seleccionados)

            if lugares_disponibles <= 0:
                return

            nuevos_cafes = list(
                queryset
                .exclude(id__in=ids_seleccionados)
                .annotate(
                    average_rating=Avg("reviews__rating"),
                )
                .prefetch_related("tags")
                .order_by("?")[:lugares_disponibles]
            )

            cafes_seleccionados.extend(nuevos_cafes)
            ids_seleccionados.extend(
                cafe.id
                for cafe in nuevos_cafes
            )

        # 1. Misma zona
        if cafe_actual.location:
            agregar_cafes(
                Cafe.objects.filter(
                    location=cafe_actual.location,
                )
            )

        # 2. Misma provincia
        if cafe_actual.province:
            agregar_cafes(
                Cafe.objects.filter(
                    province=cafe_actual.province,
                )
            )

        # 3. Completar con otras cafeterías
        agregar_cafes(
            Cafe.objects.all()
        )

        serializer = CafeSerializer(
            cafes_seleccionados,
            many=True,
            context={
                "request": request,
            },
        )

        return Response(
            serializer.data,
            status=status.HTTP_200_OK,
        )


class MyMapAPIView(generics.ListAPIView):
    """
    GET /api/mobile/my-map/

    Devuelve el recorrido del usuario autenticado.
    """

    serializer_class = CafeRelationshipSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            CafeRelationship.objects
            .filter(user=self.request.user)
            .select_related("cafe")
            .order_by("-updated_at")
        )
    
class SetCafeStatusAPIView(APIView):
    """
    POST /api/mobile/cafes/<cafe_id>/set-status/

    Crea, cambia o elimina el estado de una cafetería
    dentro del mapa del usuario autenticado.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        selected_status = request.data.get(
            "status",
            "",
        )

        valid_statuses = [
            CafeRelationship.WANT_TO_GO,
            CafeRelationship.WANT_TO_RETURN,
            CafeRelationship.VISITED,
        ]

        if selected_status not in valid_statuses:
            return Response(
                {
                    "success": False,
                    "error": "invalid_status",
                    "message": "El estado enviado no es válido.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        relationship, created = (
            CafeRelationship.objects.get_or_create(
                user=request.user,
                cafe=cafe,
                defaults={
                    "status": selected_status,
                },
            )
        )

        removed = False

        if not created:
            if relationship.status == selected_status:
                relationship.delete()
                removed = True
            else:
                relationship.status = selected_status
                relationship.save()

        active_status = (
            None
            if removed
            else selected_status
        )

        reward_result = None

        if not removed:
            if selected_status == CafeRelationship.WANT_TO_GO:
                reward_result = award_points(
                    user=request.user,
                    cafe=cafe,
                    action=RewardActionRule.Action.WANT_TO_GO,
                )

            elif selected_status in [
                CafeRelationship.WANT_TO_RETURN,
                CafeRelationship.VISITED,
            ]:
                reward_result = award_points(
                    user=request.user,
                    cafe=cafe,
                    action=RewardActionRule.Action.RELATIONSHIP_PROGRESS,
                )

        return Response(
            {
                "success": True,
                "cafe_id": cafe.id,
                "status": active_status,
                "removed": removed,
                "reward": reward_result,
            },
            status=status.HTTP_200_OK,
        )

class RewardUnlockOptionsAPIView(APIView):
    """
    GET /api/mobile/reward-unlocks/<unlock_id>/options/

    Devuelve los beneficios disponibles para un hito
    de Gotas pendiente de elección.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, unlock_id):
        unlock = get_object_or_404(
            UserRewardUnlock,
            id=unlock_id,
            user=request.user,
            status=UserRewardUnlock.Status.PENDING,
        )

        result = get_reward_options_for_unlock(
            unlock=unlock,
        )

        rewards = []

        for item in result["rewards"]:
            reward = item["reward"]

            rewards.append({
                "reward_id": reward.id,
                "cafe_id": reward.cafe_id,
                "cafe_name": reward.cafe.name,
                "reward_text": reward.user_text,
                "terms": reward.terms,
                "distance_km": (
                    round(item["distance_km"], 1)
                    if item["distance_km"] is not None
                    else None
                ),
            })

        return Response({
            "unlock_id": unlock.id,
            "unlock_type": unlock.unlock_type,
            "points_required": unlock.points_required,
            "status": result["status"],
            "radius_km": result["radius_km"],
            "rewards": rewards,
        })

class RewardUnlockLocationsAPIView(APIView):
    """
    GET /api/mobile/reward-unlocks/<unlock_id>/locations/

    Devuelve las localidades que tienen beneficios
    disponibles para este hito de Gotas.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, unlock_id):
        unlock = get_object_or_404(
            UserRewardUnlock,
            id=unlock_id,
            user=request.user,
            status=UserRewardUnlock.Status.PENDING,
        )

        locations = get_reward_locations_for_unlock(
            unlock=unlock,
        )

        return Response({
            "success": True,
            "unlock_id": unlock.id,
            "unlock_type": unlock.unlock_type,
            "points_required": unlock.points_required,
            "locations": locations,
        })

class RewardUnlockLocationOptionsAPIView(APIView):
    """
    GET /api/mobile/reward-unlocks/<unlock_id>/options/location/
        ?location=Quilmes

    Devuelve beneficios para una localidad elegida
    por el usuario.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, unlock_id):
        unlock = get_object_or_404(
            UserRewardUnlock,
            id=unlock_id,
            user=request.user,
            status=UserRewardUnlock.Status.PENDING,
        )

        location = request.query_params.get(
            "location",
            "",
        ).strip()

        if not location:
            return Response(
                {
                    "success": False,
                    "error": "location_required",
                    "message": "Elegí una localidad.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        options = get_reward_options_for_location(
            unlock=unlock,
            location=location,
        )

        rewards = []

        for item in options:
            reward = item["reward"]

            rewards.append({
                "reward_id": reward.id,
                "cafe_id": reward.cafe_id,
                "cafe_name": reward.cafe.name,
                "location": reward.cafe.location,
                "reward_text": reward.user_text,
                "terms": reward.terms,
            })

        return Response({
            "success": True,
            "unlock_id": unlock.id,
            "unlock_type": unlock.unlock_type,
            "points_required": unlock.points_required,
            "location": location,
            "rewards": rewards,
        })

class ClaimRewardUnlockAPIView(APIView):
    """
    POST /api/mobile/reward-unlocks/<unlock_id>/claim/

    Permite elegir un beneficio para un hito
    de Gotas pendiente.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, unlock_id):
        reward_id = request.data.get("reward_id")
        location = request.data.get("location")

        if not reward_id:
            return Response(
                {
                    "success": False,
                    "error": "reward_required",
                    "message": "Elegí un beneficio.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            reward_id = int(reward_id)
        except (TypeError, ValueError):
            return Response(
                {
                    "success": False,
                    "error": "invalid_reward",
                    "message": "El beneficio seleccionado no es válido.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = claim_reward_from_unlock(
            user=request.user,
            unlock_id=unlock_id,
            reward_id=reward_id,
            location=location,
        )

        if not result["ok"]:
            reason = result["reason"]

            messages = {
                "unlock_not_found": (
                    "No encontramos este beneficio desbloqueado."
                ),
                "unlock_already_claimed": (
                    "Ya elegiste un beneficio para este hito."
                ),
                "reward_not_available": (
                    "Este beneficio ya no está disponible."
                ),
                "reward_out_of_stock": (
                    "Este beneficio se quedó sin disponibilidad."
                ),
                "reward_not_offered": (
                    "Este beneficio no está disponible entre las opciones que elegiste."
                ),
            }

            return Response(
                {
                    "success": False,
                    "error": reason,
                    "message": messages.get(
                        reason,
                        "No pudimos elegir este beneficio.",
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )

        coupon = result["coupon"]

        return Response(
            {
                "success": True,
                "message": "¡Beneficio elegido!",
                "coupon": {
                    "id": coupon.id,
                    "code": coupon.code,
                    "qr_token": coupon.qr_token,
                    "reward_text": coupon.reward_text_snapshot,
                    "terms": coupon.terms_snapshot,
                    "expires_at": coupon.expires_at,
                    "cafe": {
                        "id": coupon.cafe_id,
                        "name": coupon.cafe.name,
                    },
                },
            },
            status=status.HTTP_201_CREATED,
        )

class MyGotasAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        reward_settings = RewardSettings.objects.first()
        program_starts_at = (
            reward_settings.program_starts_at
            if reward_settings
            else None
        )

        transactions = UserPointTransaction.objects.filter(
            user=request.user,
        ).select_related(
            "cafe",
        )

        if program_starts_at:
            transactions = transactions.filter(
                created_at__gte=program_starts_at,
            )
        else:
            transactions = transactions.none()

        balance = transactions.aggregate(
            total=Sum("points"),
        )["total"] or 0

        recent_transactions = []

        for transaction in transactions[:10]:
            recent_transactions.append(
                {
                    "id": transaction.id,
                    "action": transaction.action,
                    "action_label": transaction.get_action_display(),
                    "points": transaction.points,
                    "created_at": transaction.created_at,
                    "cafe": (
                        {
                            "id": transaction.cafe.id,
                            "name": transaction.cafe.name,
                        }
                        if transaction.cafe
                        else None
                    ),
                }
            )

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

        available_coupons = []

        coupons = (
            UserCoupon.objects
            .filter(
                user=request.user,
                status=UserCoupon.Status.AVAILABLE,
            )
            .select_related(
                "cafe",
                "reward",
            )
            .order_by("-obtained_at")
        )

        for coupon in coupons:
            available_coupons.append(
                {
                    "id": coupon.id,
                    "code": coupon.code,
                    "qr_token": coupon.qr_token,
                    "reward_text": coupon.reward_text_snapshot,
                    "terms": coupon.terms_snapshot,
                    "obtained_at": coupon.obtained_at,
                    "expires_at": coupon.expires_at,
                    "cafe": {
                        "id": coupon.cafe.id,
                        "name": coupon.cafe.name,
                    },
                }
            )

        pending_unlocks = list(
            UserRewardUnlock.objects
            .filter(
                user=request.user,
                status=UserRewardUnlock.Status.PENDING,
            )
            .order_by("unlocked_at")
            .values(
                "id",
                "unlock_type",
                "points_required",
                "unlocked_at",
            )
        )

        return Response(
            {
                "balance": balance,
                "recent_transactions": recent_transactions,
                "milestones": milestones,
                "next_milestone": next_milestone,
                "available_coupons": available_coupons,
                "pending_unlocks": pending_unlocks,
            },
            status=status.HTTP_200_OK,
        )


class RedeemCouponAPIView(APIView):
    """
    POST /api/mobile/coupons/redeem/

    Valida y canjea un beneficio desde una cuenta
    dueña de la cafetería correspondiente.
    """

    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not getattr(request.user, "is_owner", False):
            return Response(
                {
                    "success": False,
                    "error": "not_owner",
                    "message": (
                        "Solo una cuenta de cafetería "
                        "puede canjear beneficios."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        qr_token = str(
            request.data.get("qr_token", "")
        ).strip()

        code = str(
            request.data.get("code", "")
        ).strip().upper()

        if not qr_token and not code:
            return Response(
                {
                    "success": False,
                    "error": "coupon_identifier_required",
                    "message": (
                        "Ingresá un QR o código de beneficio válido."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        coupon_query = (
            UserCoupon.objects
            .select_for_update()
            .select_related(
                "user",
                "cafe",
                "reward",
            )
        )

        if qr_token:
            coupon = coupon_query.filter(
                qr_token=qr_token,
            ).first()
        else:
            coupon = coupon_query.filter(
                code=code,
            ).first()

        if coupon is None:
            return Response(
                {
                    "success": False,
                    "error": "coupon_not_found",
                    "message": "No encontramos este beneficio.",
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        if coupon.cafe.owner_id != request.user.id:
            return Response(
                {
                    "success": False,
                    "error": "wrong_cafe",
                    "message": (
                        "Este beneficio pertenece a otra cafetería."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if coupon.status != UserCoupon.Status.AVAILABLE:
            return Response(
                {
                    "success": False,
                    "error": "coupon_not_available",
                    "message": (
                        "Este beneficio ya no está disponible."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )

        now = timezone.now()

        if coupon.expires_at <= now:
            coupon.status = UserCoupon.Status.EXPIRED
            coupon.save(
                update_fields=["status"],
            )

            return Response(
                {
                    "success": False,
                    "error": "coupon_expired",
                    "message": "Este beneficio está vencido.",
                },
                status=status.HTTP_410_GONE,
            )

        coupon.status = UserCoupon.Status.USED
        coupon.used_at = now
        coupon.used_by = request.user

        coupon.save(
            update_fields=[
                "status",
                "used_at",
                "used_by",
            ],
        )

        return Response(
            {
                "success": True,
                "message": "Beneficio canjeado correctamente.",
                "coupon": {
                    "id": coupon.id,
                    "code": coupon.code,
                    "reward_text":
                        coupon.reward_text_snapshot,
                    "cafe": {
                        "id": coupon.cafe.id,
                        "name": coupon.cafe.name,
                    },
                    "status": coupon.status,
                    "used_at": coupon.used_at,
                },
            },
            status=status.HTTP_200_OK,
        )


class CafeCheckInAPIView(APIView):
    """
    POST /api/mobile/cafes/<cafe_id>/check-in/

    Valida si el usuario está físicamente cerca de la cafetería.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        try:
            detected_latitude = float(
                request.data.get("latitude")
            )
            detected_longitude = float(
                request.data.get("longitude")
            )
        except (TypeError, ValueError):
            return Response(
                {
                    "success": False,
                    "error": "invalid_coordinates",
                    "message": "No pudimos validar tu ubicación.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if cafe.latitude is None or cafe.longitude is None:
            return Response(
                {
                    "success": False,
                    "error": "cafe_without_coordinates",
                    "message": "Esta cafetería todavía no tiene una ubicación precisa cargada.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        settings = RewardSettings.objects.first()

        radius_meters = (
            settings.check_in_radius_meters
            if settings is not None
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

        return Response(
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
            },
            status=status.HTTP_200_OK,
        )

    
class SetCafeCollectionAPIView(APIView):
    """
    POST /api/mobile/cafes/<cafe_id>/set-collection/

    Guarda la colección de una cafetería
    dentro del mapa del usuario autenticado.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, cafe_id):
        cafe = get_object_or_404(
            Cafe,
            id=cafe_id,
        )

        collection = request.data.get(
            "collection",
            "",
        )

        valid_collections = [
            "read",
            "work",
            "slow",
            "rain",
            "talk",
        ]

        if collection not in valid_collections:
            return Response(
                {
                    "success": False,
                    "error": "invalid_collection",
                    "message": "La colección enviada no es válida.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        relationship = CafeRelationship.objects.filter(
            user=request.user,
            cafe=cafe,
        ).first()

        if relationship is None:
            return Response(
                {
                    "success": False,
                    "error": "relationship_not_found",
                    "message": "Primero agregá el café a tu mapa.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        relationship.collection = collection
        relationship.save(
            update_fields=["collection"],
        )

        return Response(
            {
                "success": True,
                "cafe_id": cafe.id,
                "collection": relationship.collection,
            },
            status=status.HTTP_200_OK,
        )


class MeAPIView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = MobileUserSerializer

    def get(self, request):
        serializer = MobileUserSerializer(
            request.user,
            context={"request": request},
        )

        return Response(serializer.data)

    def patch(self, request):
        user = request.user

        first_name = str(
            request.data.get(
                "first_name",
                user.first_name,
            )
        ).strip()

        last_name = str(
            request.data.get(
                "last_name",
                user.last_name,
            )
        ).strip()

        if not first_name:
            return Response(
                {
                    "success": False,
                    "message": "Ingresá tu nombre.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.first_name = first_name
        user.last_name = last_name

        user.save(
            update_fields=[
                "first_name",
                "last_name",
            ]
        )

        serializer = MobileUserSerializer(
            user,
            context={"request": request},
        )

        return Response(
            {
                "success": True,
                "user": serializer.data,
            },
            status=status.HTTP_200_OK,
        )

class BecomeOwnerAPIView(APIView):
    """
    POST /api/mobile/become-owner/

    Convierte al usuario autenticado
    en una cuenta de dueño de cafetería.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user

        if user.is_owner:
            return Response(
                {
                    "success": True,
                    "already_owner": True,
                    "message": (
                        "Tu cuenta ya está configurada "
                        "como dueño de cafetería."
                    ),
                },
                status=status.HTTP_200_OK,
            )

        user.is_owner = True
        user.save(update_fields=["is_owner"])

        return Response(
            {
                "success": True,
                "already_owner": False,
                "message": (
                    "Tu cuenta ahora está configurada "
                    "como dueño de cafetería."
                ),
            },
            status=status.HTTP_200_OK,
        )