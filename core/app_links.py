"""Links que abren Gota en el celular: https://gogota.ar/c/<cafetería>/"""
import re

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_safe

from reviews.models import Cafe

from . import counts

# WhatsApp y otros abren el link para armar la vista previa: no son visitas.
PREVIEW = re.compile(
    r"bot|crawl|spider|preview|whatsapp|facebookexternalhit|telegram|slack",
    re.I,
)


@require_safe
def cafe_link(request, cafe_id):
    """
    Con la app instalada, el celular abre la cafetería ahí y no llega acá.
    Sin la app, sigue en la web, que ofrece descargarla.
    """
    cafe = get_object_or_404(Cafe, pk=cafe_id)

    if request.method == "GET" and not PREVIEW.search(
        request.headers.get("User-Agent", "")
    ):
        counts.add("link_web")

    response = redirect("reviews:cafe_detail", cafe_id=cafe.pk)
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


@require_safe
def android_links(request):
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": "ar.gogota.app",
                    "sha256_cert_fingerprints": (
                        settings.ANDROID_APP_FINGERPRINTS
                    ),
                },
            }
        ],
        safe=False,
    )


@require_safe
def apple_links(request):
    if not settings.APPLE_TEAM_ID:
        raise Http404
    app_id = f"{settings.APPLE_TEAM_ID}.ar.gogota.app"
    return JsonResponse({
        "applinks": {
            "details": [{"appIDs": [app_id], "components": [{"/": "/c/*"}]}],
        },
    })
