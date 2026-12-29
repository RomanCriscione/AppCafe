from django.db import transaction
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.client_ip import client_ip
from core.rate_limit import rate_limit
from reviews.utils.localities import nearest_zone

from .models import Device
from .services import run_scheduled


def _coordinates(data):
    try:
        lat, lon = float(data.get("lat")), float(data.get("lon"))
    except (TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


class DeviceAPIView(APIView):
    """
    POST /api/mobile/devices/ {token, platform, lat?, lon?, personal?, news?}

    La app lo llama al abrir y al iniciar o cerrar sesión. Funciona sin
    cuenta. De la ubicación se guarda solo el nombre de la zona.
    """

    authentication_classes = [TokenAuthentication]
    permission_classes = [AllowAny]

    def post(self, request):
        limited = rate_limit(
            f"devices:{client_ip(request)}", 120, 3600, ajax=True,
        )
        if limited:
            return limited

        token = request.data.get("token")
        platform = request.data.get("platform")

        if (
            not isinstance(token, str)
            or not 20 <= len(token) <= 512
            or platform not in Device.Platform.values
        ):
            return Response(
                {"success": False, "message": "Datos inválidos."}, status=400,
            )

        values = {
            "platform": platform,
            "user": request.user if request.user.is_authenticated else None,
        }
        for name in ("personal", "news"):
            if isinstance(request.data.get(name), bool):
                values[name] = request.data[name]

        point = _coordinates(request.data)
        if point:
            zone = nearest_zone(*point)
            if zone:
                values["zone"] = zone[:100]

        device, _ = Device.objects.update_or_create(
            token=token, defaults=values,
        )
        transaction.on_commit(run_scheduled)

        return Response({
            "success": True,
            "personal": device.personal,
            "news": device.news,
        })
