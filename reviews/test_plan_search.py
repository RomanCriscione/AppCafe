from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe, Review, Tag
from .sensory_tags import SENSORY_REVIEW_TAG_NAMES
from .utils.plans import PLANS


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class PlanSearchTests(TestCase):

    def setUp(self):
        self.users = [
            get_user_model().objects.create_user(username=f"u{i}", password="x")
            for i in range(3)
        ]
        # Quilmes
        self.votada = self.cafe("Votada")
        self.muy_votada = self.cafe("Muy votada")
        self.tranquila = self.cafe("Tranquila", quiet_space=True)
        self.etiquetada = self.cafe("Etiquetada")
        self.solo_jardin = self.cafe("Solo jardín", has_garden=True)
        # A unos 4 km y a unos 400 km
        self.bernal = self.cafe("Bernal", "Bernal", -34.70, -58.28)
        self.lejos = self.cafe("Lejos", "Mar del Plata", -38.0, -57.55)

        self.review(self.votada, 0, "leer")
        for i in range(2):
            self.review(self.muy_votada, i, "leer")
        self.review(self.etiquetada, 0, "amigos").tags.add(
            Tag.objects.get_or_create(
                name="Te dan ganas de desconectarte",
                defaults={"category": "ambiente"},
            )[0]
        )
        self.review(self.bernal, 0, "leer")
        self.review(self.lejos, 0, "leer")

    def cafe(self, name, location="Quilmes", lat=-34.72, lon=-58.25, **fields):
        return Cafe.objects.create(
            name=name, address="Calle 1", location=location,
            latitude=lat, longitude=lon, **fields,
        )

    def review(self, cafe, user, plan):
        return Review.objects.create(
            user=self.users[user], cafe=cafe, location=cafe.location,
            rating=5, comment="Bien", best_for_plan=plan,
        )

    def search(self, **params):
        response = self.client.get(reverse("reviews:cafe_list"), params)
        self.assertEqual(response.status_code, 200)
        return response

    def names(self, response, section):
        return [c.name for c in response.context["plan_sections"][section]]

    def test_signals_use_real_fields_and_tags(self):
        self.assertEqual(set(PLANS), {key for key, _ in Review.PLAN_CHOICES})
        for plan, config in PLANS.items():
            with self.subTest(plan=plan):
                for field in config["features"]:
                    Cafe._meta.get_field(field)
                self.assertLessEqual(
                    set(config["tags"]), SENSORY_REVIEW_TAG_NAMES,
                )

    def test_zone_and_plan(self):
        response = self.search(zona="quilmes", plan="leer")
        self.assertEqual(
            self.names(response, "recommended"), ["Muy votada", "Votada"],
        )
        self.assertEqual(
            self.names(response, "related"), ["Etiquetada", "Tranquila"],
        )
        self.assertEqual(self.names(response, "nearby"), ["Bernal"])
        self.assertContains(response, "2 personas la recomiendan")
        self.assertContains(response, "1 persona la recomienda ")
        self.assertContains(response, "Cerca de Quilmes")

    def test_without_zone_there_is_no_nearby(self):
        response = self.search(plan="leer")
        self.assertEqual(len(self.names(response, "recommended")), 4)
        self.assertEqual(self.names(response, "nearby"), [])

    def test_other_filters_still_apply(self):
        response = self.search(zona="Quilmes", plan="leer", quiet_space="on",
                               has_wifi="on")
        self.assertEqual(self.names(response, "recommended"), [])
        self.assertEqual(self.names(response, "related"), [])
        self.assertContains(response, "Todavía no tenemos cafeterías")

    def test_search_text_and_order(self):
        response = self.search(plan="leer", q="votada", orden="rating")
        self.assertEqual(
            self.names(response, "recommended"), ["Muy votada", "Votada"],
        )

    def test_invalid_or_empty_plan_shows_normal_list(self):
        for plan in ("", "inventado"):
            with self.subTest(plan=plan):
                response = self.search(zona="Quilmes", plan=plan)
                self.assertEqual(len(response.context["cafes"]), 5)
                self.assertNotIn("plan_sections", response.context)

    def test_home_has_search(self):
        response = self.client.get("/")
        self.assertContains(response, 'name="plan"')
        self.assertContains(response, '<option value="Bernal"')

    # App móvil

    def api(self, **params):
        return self.client.get("/api/mobile/plan-search/", params)

    def test_mobile_zone_and_plan(self):
        data = self.api(zona="quilmes", plan="leer").json()
        sections = {section["key"]: section for section in data["sections"]}
        self.assertEqual(
            sections["recommended"]["title"],
            "Recomendadas para leer o desconectar en Quilmes",
        )
        cafe = sections["recommended"]["cafes"][0]
        self.assertEqual((cafe["name"], cafe["plan_votes"]), ("Muy votada", 2))
        self.assertIsNone(cafe["distance_km"])
        self.assertEqual(
            [c["name"] for c in sections["nearby"]["cafes"]], ["Bernal"],
        )

    def test_mobile_location_leaves_out_far_cafes(self):
        data = self.api(plan="leer", lat="-34.72", lon="-58.25").json()
        cafes = data["sections"][0]["cafes"]
        self.assertEqual(
            {c["name"] for c in cafes}, {"Muy votada", "Votada", "Bernal"},
        )
        self.assertEqual(cafes[0]["distance_km"], 0)

        # Si no hay nada a 50 km, muestra lo que haya.
        data = self.api(plan="leer", lat="-54.8", lon="-68.3").json()
        self.assertEqual(len(data["sections"][0]["cafes"]), 4)

    def test_mobile_bad_requests(self):
        self.assertEqual(self.api().status_code, 400)
        self.assertEqual(self.api(plan="x").status_code, 400)
        self.assertEqual(
            self.api(plan="leer", zona="Atlántida").json()["sections"], [],
        )
        self.assertEqual(
            self.api(plan="leer", lat="nan", lon="x").status_code, 200,
        )

    def test_web_plan_uses_the_saved_location(self):
        self.client.post(
            reverse("reviews:use_my_zone"), {"lat": "-34.72", "lon": "-58.25"},
        )
        response = self.search(plan="leer")
        self.assertNotIn("Lejos", self.names(response, "recommended"))
        self.assertContains(response, "A menos de 1 km")
