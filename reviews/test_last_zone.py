from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe, Review


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class LastZoneTests(TestCase):

    def setUp(self):
        for name, zone, lat, lon in (
            ("MdP", "Mar del Plata", -38.0, -57.55),
            ("Bernal", "Bernal", -34.71, -58.28),
            ("Quilmes", "Quilmes", -34.72, -58.26),
        ):
            Cafe.objects.create(
                name=name, address="Calle 1", location=zone,
                latitude=lat, longitude=lon,
            )

    def visit(self, **params):
        response = self.client.get(reverse("reviews:cafe_list"), params)
        self.assertEqual(response.status_code, 200)
        return response

    def names(self, response):
        return [cafe.name for cafe in response.context["cafes"]]

    def test_first_visit_has_no_zone(self):
        self.assertNotContains(self.visit(), "y después lo más cercano")

    def test_last_zone_goes_first_and_then_the_closest(self):
        for zone, expected in (
            ("quilmes", ["Quilmes", "Bernal", "MdP"]),
            ("Mar del Plata", ["MdP", "Quilmes", "Bernal"]),
        ):
            with self.subTest(zone=zone):
                self.assertEqual(len(self.names(self.visit(zona=zone))), 1)
                response = self.visit()
                self.assertEqual(self.names(response)[0], expected[0])
                self.assertEqual(len(self.names(response)), 3)
                self.assertContains(response, "y después lo más cercano")

        self.visit(zona="Quilmes")
        self.assertEqual(
            self.names(self.visit()), ["Quilmes", "Bernal", "MdP"],
        )
        self.assertContains(
            self.client.get("/"),
            '<option value="Quilmes" selected>Quilmes</option>', html=True,
        )

    def test_see_whole_country_forgets_the_zone(self):
        self.visit(zona="Quilmes")
        response = self.visit(zona="todas")
        self.assertEqual(len(self.names(response)), 3)
        self.assertNotContains(response, "y después lo más cercano")
        self.assertNotContains(self.visit(), "y después lo más cercano")

    def test_unknown_zone_is_not_remembered(self):
        self.visit(zona="Atlántida")
        self.assertNotContains(self.visit(), "y después lo más cercano")

    def test_chosen_order_and_search_are_respected(self):
        self.visit(zona="Quilmes")
        self.assertEqual(
            self.names(self.visit(orden="nombre")),
            ["Bernal", "MdP", "Quilmes"],
        )
        self.assertEqual(self.visit(zona="todas", plan="leer").status_code, 200)

    def test_location_is_saved_rounded(self):
        self.assertContains(self.visit(), 'id="mi-zona-form"')
        response = self.client.post(
            reverse("reviews:use_my_zone"), {"lat": "-34.725", "lon": "-58.255"},
        )
        self.assertRedirects(response, reverse("reviews:cafe_list"))
        self.assertEqual(self.client.session["zona_recordada"], "Quilmes")
        self.assertEqual(
            self.client.session["ubicacion"],
            [round(-34.725, 2), round(-58.255, 2)],
        )

        response = self.visit()
        self.assertEqual(self.names(response), ["Quilmes", "Bernal", "MdP"])
        self.assertNotContains(response, 'id="mi-zona-form"')

    def test_far_or_invalid_location(self):
        for lat, lon in (("-54.8", "-68.3"), ("x", "1"), ("nan", "1"), ("", "")):
            with self.subTest(lat=lat):
                response = self.client.post(
                    reverse("reviews:use_my_zone"), {"lat": lat, "lon": lon},
                )
                self.assertEqual(response.status_code, 302)
                self.assertNotIn("zona_recordada", self.client.session)
        self.assertEqual(
            self.client.get(reverse("reviews:use_my_zone")).status_code, 405,
        )

    def add(self, name, zone, lat, lon):
        return Cafe.objects.create(
            name=name, address="Calle 1", location=zone,
            latitude=lat, longitude=lon,
        )

    def test_over_50_km_goes_last_even_if_better(self):
        self.add("Capital", "Recoleta", -34.59, -58.39)
        self.add("La Plata", "La Plata", -34.92, -57.95)
        self.add("Rosario", "Rosario", -32.95, -60.65)
        self.add("Sin mapa", "Pilar", None, None)
        far = Cafe.objects.get(name="MdP")
        for i in range(8):
            Review.objects.create(
                user=get_user_model().objects.create(username=f"u{i}"),
                cafe=far, location="x", rating=5, comment="Genial",
            )

        self.client.post(
            reverse("reviews:use_my_zone"), {"lat": "-34.72", "lon": "-58.26"},
        )
        response = self.visit()
        names = self.names(response)
        self.assertEqual(names[:2], ["Quilmes", "Bernal"])
        self.assertEqual(set(names[2:4]), {"Capital", "La Plata"})
        self.assertEqual(set(names[4:]), {"MdP", "Rosario", "Sin mapa"})

        kms = {c.name: c.distance_km for c in response.context["cafes"]}
        self.assertLess(kms["Capital"], 50)
        self.assertGreater(kms["MdP"], 300)
        self.assertContains(response, "A menos de 1 km")

    def test_chosen_zone_shows_distance_from_it(self):
        self.visit(zona="Quilmes")
        self.assertContains(self.visit(), "km de Quilmes", count=2)
