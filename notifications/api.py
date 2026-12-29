from django.db import transaction
from django.db.models import F
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core import counts
from core.client_ip import client_ip
from core.rate_limit import rate_limit
from reviews.utils.localities import nearest_zone

from .models import AutomaticNotice, Device, Message
from .services import inbox, run_scheduled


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


class InboxAPIView(APIView):
    """
    GET /api/mobile/inbox/?lat&lon

    Los avisos de la campanita. Funciona sin cuenta y sin permiso de
    notificaciones. La ubicación solo se usa para saber la zona.
    """

    authentication_classes = [TokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        user = request.user if request.user.is_authenticated else None
        point = _coordinates(request.query_params)
        zone = nearest_zone(*point) if point else None

        if not zone and user:
            zone = (
                user.devices.exclude(zone="")
                .values_list("zone", flat=True).first()
            )

        run_scheduled()

        return Response({"items": inbox(user, zone)})


class UsageAPIView(APIView):
    """
    POST /api/mobile/usage/ {name, notice?}

    Suma uno a un contador. No guarda quién fue.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    NAMES = {"share", "link_app", "notice_open"}

    def post(self, request):
        limited = rate_limit(
            f"usage:{client_ip(request)}", 300, 3600, ajax=True,
        )
        if limited:
            return limited

        name = request.data.get("name")
        if not isinstance(name, str) or name not in self.NAMES:
            return Response({"success": False}, status=400)

        counts.add(name)

        notice = str(request.data.get("notice", ""))
        if name == "notice_open":
            if notice in AutomaticNotice.Kind.values:
                counts.add(f"open_{notice}")
            elif notice[:1] == "m" and notice[1:].isdecimal() and (
                len(notice) < 12
            ):
                Message.objects.filter(
                    pk=int(notice[1:]), sent_at__isnull=False,
                ).update(opens=F("opens") + 1)

        return Response({"success": True})
