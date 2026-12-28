from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .forms import CafeForm
from .models import Cafe
from .utils.localities import matching_locations

BARRIO = (-34.6037, -58.3798)
CIUDAD = (-33.3294, -60.2159)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class LocalityTests(TestCase):

    def cafe(self, name, location, province="", coords=(None, None)):
        return Cafe.objects.create(
            name=name, address="Calle 1", location=location,
            province=province, latitude=coords[0], longitude=coords[1],
        )

    def legacy(self, name, location, province="", coords=(None, None)):
        """Cafetería guardada antes de este arreglo."""
        cafe = self.cafe(name, location, province, coords)
        Cafe.objects.filter(pk=cafe.pk).update(location=location)
        return cafe

    def test_save_fixes_spelling(self):
        cases = [
            ("Mar del plata", "Buenos Aires", "Mar del Plata"),
            ("  mar  DEL plata ", "", "Mar del Plata"),
            ("Adrogue", "Buenos Aires", "Adrogué"),
            ("Villa Ortuzar", "Buenos Aires", "Villa Ortúzar"),
            ("San Martin", "Buenos Aires", "San Martín"),
            ("Cordoba", "Córdoba", "Córdoba"),
            ("CABA", "CABA", "CABA"),
            ("Nordelta", "Buenos Aires", "Nordelta"),
            ("nordelta", "Buenos Aires", "Nordelta"),
        ]
        for index, (location, province, expected) in enumerate(cases):
            with self.subTest(location=location):
                cafe = self.cafe(f"Café {index}", location, province)
                self.assertEqual(cafe.location, expected)

    def test_san_nicolas_uses_coordinates_before_province(self):
        cases = [
            ("San Nicolas", "Buenos Aires", BARRIO, "San Nicolás"),
            ("San Nicolás", "", CIUDAD, "San Nicolás de los Arroyos"),
            ("San Nicolas", "CABA", (None, None), "San Nicolás"),
            ("San Nicolas", "Buenos Aires", (None, None),
             "San Nicolás de los Arroyos"),
            ("San Nicolás de los arroyos", "", (None, None),
             "San Nicolás de los Arroyos"),
        ]
        for index, (location, province, coords, expected) in enumerate(cases):
            with self.subTest(location=location, province=province):
                cafe = self.cafe(f"Café {index}", location, province, coords)
                self.assertEqual(cafe.location, expected)

    def test_command_previews_and_then_applies(self):
        barrio = self.legacy("Barrio", "San Nicolas", "Buenos Aires", BARRIO)
        ciudad = self.legacy("Ciudad", "San Nicolás", "Buenos Aires", CIUDAD)
        padula = self.legacy("Padula", "Mar del plata", "Buenos Aires")

        out = StringIO()
        call_command("unificar_zonas", stdout=out)
        self.assertIn("3 cafeterías para corregir", out.getvalue())
        padula.refresh_from_db()
        self.assertEqual(padula.location, "Mar del plata")

        call_command("unificar_zonas", "--aplicar", stdout=StringIO())
        for cafe in (barrio, ciudad, padula):
            cafe.refresh_from_db()
        self.assertEqual(
            (barrio.location, barrio.province), ("San Nicolás", "CABA"),
        )
        self.assertEqual(ciudad.location, "San Nicolás de los Arroyos")
        self.assertEqual(padula.location, "Mar del Plata")

        out = StringIO()
        call_command("unificar_zonas", stdout=out)
        self.assertIn("0 cafeterías para corregir", out.getvalue())

    def test_zone_filter_ignores_case_and_accents(self):
        self.cafe("Uno", "Mar del Plata")
        self.legacy("Dos", "Mar del plata")
        self.cafe("Tres", "Quilmes")

        for zone in ("Mar del Plata", "Mar del plata", "MAR DEL PLATA"):
            with self.subTest(zone=zone):
                response = self.client.get(
                    reverse("reviews:cafe_list"), {"zona": zone},
                )
                names = {cafe.name for cafe in response.context["cafes"]}
                self.assertEqual(names, {"Uno", "Dos"})

        response = self.client.get(
            reverse("reviews:cafe_list"), {"zona": "No existe"},
        )
        self.assertEqual(len(response.context["cafes"]), 0)

    def test_search_finds_zone_without_accents(self):
        self.cafe("Uno", "Martínez")
        self.assertEqual(
            matching_locations("martin", partial=True), ["Martínez"],
        )
        self.assertEqual(matching_locations("martin"), [])
        self.assertEqual(matching_locations(" ", partial=True), [])

    def test_form_suggests_existing_localities(self):
        self.cafe("Uno", "Quilmes")
        form = CafeForm()
        self.assertIn("Quilmes", form.location_options())
        self.assertIn('list="localidades-gota"', str(form["location"]))
