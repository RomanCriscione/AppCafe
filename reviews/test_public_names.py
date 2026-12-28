from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe, Review, ReviewReport

EMAIL = "persona.privada@example.com"


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    SECURE_SSL_REDIRECT=False,
)
class PublicNameTests(TestCase):
    """Ninguna reseña puede mostrar el mail de quien la escribió."""

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="duenio", email="duenio@example.com",
            password="x", is_owner=True,
        )
        # Así crea las cuentas la app móvil: username = mail.
        self.author = User.objects.create_user(
            username=EMAIL, email=EMAIL, password="x", first_name="Ana",
        )
        self.cafe = Cafe.objects.create(
            name="Café de prueba", address="Calle 1",
            location="Quilmes", owner=self.owner,
        )
        self.review = Review.objects.create(
            user=self.author, cafe=self.cafe, location="Quilmes",
            rating=5, comment="Muy rico.",
        )

    def set_name(self, first="", last="", username=EMAIL):
        self.author.first_name = first
        self.author.last_name = last
        self.author.username = username
        self.author.save()

    def test_public_name(self):
        cases = [
            ("Ana", "Paz", EMAIL, "Ana"),
            ("Ana", "", EMAIL, "Ana"),
            ("", "", "ana7", "ana7"),
            ("", "", EMAIL, "Pers"),
            (EMAIL, "", EMAIL, "Pers"),
        ]
        for first, last, username, expected in cases:
            with self.subTest(first=first, username=username):
                self.set_name(first, last, username)
                self.assertEqual(self.author.public_name, expected)

    def test_name_from_email_shows_only_first_letters(self):
        cases = [
            ("roman@example.com", "Roma"),
            ("ana@example.com", "Ana"),
            ("juan.perez@example.com", "Juan"),
            ("jp82@example.com", "Jp"),
            ("82jp@example.com", "Jp"),
            ("abcdxyz@privaterelay.appleid.com", "Usuario de Gota"),
            ("", "Usuario de Gota"),
        ]
        for email, expected in cases:
            with self.subTest(email=email):
                user = get_user_model()(username=email, email=email)
                self.assertEqual(user.public_name, expected)

    def test_first_name_copied_from_email_is_shortened(self):
        cases = [
            ("juanperez82", "juanperez82@example.com", "Juan"),
            ("x7dkq2", "x7dkq2@privaterelay.appleid.com", "Usuario de Gota"),
            ("Roman", "roman@example.com", "Roman"),
        ]
        for first_name, email, expected in cases:
            with self.subTest(email=email):
                user = get_user_model()(
                    username=email, email=email, first_name=first_name,
                )
                self.assertEqual(user.public_name, expected)

    def test_pages_and_api_never_show_email(self):
        urls = [
            "/",
            reverse("reviews:cafe_detail", args=[self.cafe.id]),
            reverse("reviews:review_list"),
            f"/api/mobile/cafes/{self.cafe.id}/",
        ]
        for first, expected in (("Ana", "Ana"), ("", "Pers")):
            self.set_name(first)
            for url in urls:
                with self.subTest(url=url, first=first):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, expected)
                    self.assertNotContains(response, "persona.privada")

    def test_owner_panel_and_report_form(self):
        self.client.force_login(self.owner)
        for url in (
            reverse("reviews:owner_reviews"),
            reverse("reviews:report_review", args=[self.review.id]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "Ana")
                self.assertNotContains(response, EMAIL)

    def test_owner_emails(self):
        mail.outbox.clear()
        self.review.delete()
        review = Review.objects.create(
            user=self.author, cafe=self.cafe, location="Quilmes",
            rating=4, comment="Volví.",
        )
        ReviewReport.objects.create(
            review=review, user=self.owner, reason="spam",
        )
        sent = [m for m in mail.outbox if m.to == [self.owner.email]]
        self.assertEqual(len(sent), 2)
        for message in sent:
            for body in (message.body, message.alternatives[0][0]):
                self.assertIn("Ana", body)
                self.assertNotIn(EMAIL, body)

    def test_my_account_edits_visible_name(self):
        self.client.force_login(self.author)
        self.client.post(reverse("my_account"), {"first_name": EMAIL})
        self.author.refresh_from_db()
        self.assertEqual(self.author.first_name, "Ana")

        self.client.post(
            reverse("my_account"), {"first_name": "Anita"},
        )
        self.author.refresh_from_db()
        self.assertEqual(self.author.public_name, "Anita")
        self.assertEqual(self.author.username, EMAIL)
