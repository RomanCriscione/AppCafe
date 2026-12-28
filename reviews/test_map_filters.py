import json
import re

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class MapFilterTests(TestCase):

    def test_every_map_filter_matches_real_data(self):
        Cafe.objects.create(
            name="Sin TACC", address="Calle 1", location="Quilmes",
            latitude=-34.7, longitude=-58.2, has_gluten_free_options=True,
        )
        response = self.client.get(reverse("reviews:mapa_cafes"))
        cafe = json.loads(response.context["cafes_json"])[0]
        filters = re.findall(
            r'class="filtro-mapa" value="(\w+)"', response.content.decode(),
        )

        self.assertTrue(cafe["has_gluten_free_options"])
        self.assertEqual(len(filters), 14)

        for name in filters:
            with self.subTest(filter=name):
                self.assertIn(name, cafe)
                Cafe._meta.get_field(name)
