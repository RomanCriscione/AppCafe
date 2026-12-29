from django.test import TestCase, override_settings

from core.models import DailyCount
from reviews.models import Cafe


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class AppLinksTests(TestCase):

    def setUp(self):
        self.cafe = Cafe.objects.create(
            name="Café Uno", address="Calle 1", location="Quilmes",
        )
        self.url = f"/c/{self.cafe.pk}/"

    def test_link_goes_to_the_cafe_and_ignores_previews(self):
        for agent in ("Mozilla/5.0 (Linux; Android 15)", "WhatsApp/2.24", ""):
            response = self.client.get(self.url, headers={"User-Agent": agent})
            self.assertRedirects(
                response, f"/reviews/cafes/{self.cafe.pk}/",
                fetch_redirect_response=False,
            )
        self.assertEqual(DailyCount.objects.get(name="link_web").count, 2)
        self.assertEqual(self.client.get("/c/999999/").status_code, 404)

    @override_settings(
        ANDROID_APP_FINGERPRINTS=["AA:BB"], APPLE_TEAM_ID="EQUIPO",
    )
    def test_phones_can_verify_the_app(self):
        android = self.client.get("/.well-known/assetlinks.json")
        self.assertEqual(android["Content-Type"], "application/json")
        target = android.json()[0]["target"]
        self.assertEqual(target["package_name"], "ar.gogota.app")
        self.assertEqual(target["sha256_cert_fingerprints"], ["AA:BB"])
        apple = self.client.get("/.well-known/apple-app-site-association")
        self.assertEqual(apple["Content-Type"], "application/json")
        detail = apple.json()["applinks"]["details"][0]
        self.assertEqual(detail["appIDs"], ["EQUIPO.ar.gogota.app"])
        self.assertEqual(detail["components"], [{"/": "/c/*"}])
