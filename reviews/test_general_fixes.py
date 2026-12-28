from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe, CafeStat, Review

PHONE = "Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile"


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class GeneralFixesTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="duenio", email="d@example.com", password="Clave-123x",
            is_owner=True,
        )
        self.user = User.objects.create_user(
            username="ana@example.com", email="ana@example.com",
            password="Clave-123x", first_name="Ana",
        )
        self.cafe = Cafe.objects.create(
            name="Café Uno", address="Calle 1", location="Quilmes",
            owner=self.owner,
        )
        self.url = reverse("reviews:cafe_detail", args=[self.cafe.id])
        self.api = f"/api/mobile/cafes/{self.cafe.id}/"

    # Respuestas de la cafetería

    def test_owner_reply_is_public(self):
        review = Review.objects.create(
            user=self.user, cafe=self.cafe, location="Quilmes",
            rating=5, comment="Rico",
        )
        self.assertNotContains(self.client.get(self.url), "Respuesta de")
        self.client.force_login(self.owner)
        self.client.post(
            reverse("reviews:reply_review", args=[review.id]),
            {"reply": " ¡Gracias, Ana! <b>x</b> "},
        )
        self.client.logout()
        response = self.client.get(self.url)
        self.assertContains(response, "Respuesta de Café Uno")
        self.assertContains(response, "¡Gracias, Ana! &lt;b&gt;x&lt;/b&gt;")

    # Visitas

    def views(self):
        return sum(CafeStat.objects.values_list("views", flat=True))

    def test_counts_one_view_per_person_and_day(self):
        for _ in range(3):
            self.client.get(self.url, HTTP_USER_AGENT=PHONE)
        self.assertEqual(self.views(), 1)
        self.client.get(
            self.url, HTTP_USER_AGENT=PHONE, HTTP_X_FORWARDED_FOR="8.8.8.8",
        )
        self.client.get(self.api, HTTP_USER_AGENT="Dart/3.12 (dart:io)")
        self.assertEqual(self.views(), 3)

    def test_ignores_bots_owner_and_staff(self):
        for agent in ("Googlebot/2.1", "WhatsApp/2.23", "curl/8", ""):
            self.client.get(self.url, HTTP_USER_AGENT=agent)
        self.client.force_login(self.owner)
        self.client.get(self.url, HTTP_USER_AGENT=PHONE)
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.get(self.url, HTTP_USER_AGENT=PHONE)
        self.assertEqual(self.views(), 0)

    def test_owner_sees_the_views(self):
        self.client.get(self.url, HTTP_USER_AGENT=PHONE)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("reviews:analytics_dashboard"))
        self.assertEqual(response.context["totals"]["views"], 1)

    # Registro web

    def signup(self, **data):
        return self.client.post(reverse("account_signup"), {
            "email": "nueva@example.com",
            "password1": "Clave-123x", "password2": "Clave-123x", **data,
        })

    def test_signup_asks_for_a_name(self):
        page = self.client.get(reverse("account_signup")).content.decode()
        self.assertLess(page.index('name="first_name"'), page.index('name="email"'))

        for name in ("", "nueva@example.com"):
            with self.subTest(name=name):
                self.assertEqual(self.signup(first_name=name).status_code, 200)
        self.assertFalse(
            get_user_model().objects.filter(email="nueva@example.com").exists()
        )

        self.assertEqual(self.signup(first_name="Lucía").status_code, 302)
        user = get_user_model().objects.get(email="nueva@example.com")
        self.assertEqual(user.public_name, "Lucía")

    # Login de la app

    def login(self, password, ip="1.1.1.1", email="ana@example.com"):
        return self.client.post(
            "/api/mobile/login/", {"email": email, "password": password},
            content_type="application/json", HTTP_X_FORWARDED_FOR=ip,
        ).status_code

    def test_login_stops_after_many_failures(self):
        self.assertEqual({self.login("mal") for _ in range(8)}, {400})
        self.assertEqual(self.login("Clave-123x"), 429)
        # Desde otro lugar, la dueña de la cuenta puede entrar.
        self.assertEqual(self.login("Clave-123x", ip="2.2.2.2"), 200)
        # Y otra persona en la misma red también.
        self.assertEqual(self.login("Clave-123x", email="d@example.com"), 200)

    def test_successful_login_resets_the_count(self):
        for _ in range(3):
            for _ in range(7):
                self.login("mal")
            self.assertEqual(self.login("Clave-123x"), 200)
