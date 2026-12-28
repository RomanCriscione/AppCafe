from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Cafe, Review
from .utils.ranking import calcular_score_cafe, load_stats, rank_cafes


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
})
class ListingOrderTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.users = [
            get_user_model().objects.create(username=f"u{i}") for i in range(10)
        ]
        cls.sin = cls.cafe("Zeta sin reseñas")
        cls.una = cls.cafe("beta una de 5", [5])
        cls.muchas = cls.cafe("Alfa muchas", [5] * 9 + [4])
        cls.malas = cls.cafe("Delta malas", [2] * 10)

    @classmethod
    def cafe(cls, name, ratings=(), **fields):
        cafe = Cafe.objects.create(
            name=name, address="Calle 1", location="Quilmes", **fields,
        )
        for user, rating in zip(cls.users, ratings):
            Review.objects.create(
                user=user, cafe=cafe, location="Quilmes",
                rating=rating, comment="Bien",
            )
        return cafe

    def listed(self, **params):
        response = self.client.get(reverse("reviews:cafe_list"), params)
        self.assertEqual(response.status_code, 200)
        return [cafe.name for cafe in response.context["cafes"]]

    def test_recommended_values_quality_and_amount(self):
        expected = [
            "Alfa muchas", "beta una de 5", "Zeta sin reseñas", "Delta malas",
        ]
        self.assertEqual(self.listed(), expected)
        # Con los filtros aplicados se mantiene el mismo criterio.
        self.assertEqual(self.listed(zona="Quilmes"), expected)

    def test_order_by_rating_leaves_unreviewed_last(self):
        self.assertEqual(self.listed(orden="rating"), [
            "Alfa muchas", "beta una de 5", "Delta malas", "Zeta sin reseñas",
        ])

    def test_order_by_reviews_and_name(self):
        self.assertEqual(self.listed(orden="reviews")[0], "Alfa muchas")
        self.assertEqual(self.listed(orden="nombre"), [
            "Alfa muchas", "beta una de 5", "Delta malas", "Zeta sin reseñas",
        ])

    def test_visiting_a_cafe_does_not_move_the_list(self):
        before = self.listed()
        self.client.get(reverse("reviews:cafe_detail", args=[self.muchas.id]))
        self.assertEqual(self.listed(), before)

    def test_daily_rotation_is_stable_and_small(self):
        cafe = load_stats([self.sin])[0]
        scores = {
            calcular_score_cafe(cafe, today=date(2027, 1, day))
            for day in range(1, 29)
        }
        self.assertGreater(len(scores), 1)
        self.assertLessEqual(max(scores) - min(scores), 1.5)

    def test_closer_goes_first(self):
        self.cafe("Lejos", latitude=-34.74, longitude=-58.25)
        self.cafe("Cerca", latitude=-34.72, longitude=-58.25)
        self.assertEqual(
            self.listed(lat="-34.72", lon="-58.25"), ["Cerca", "Lejos"],
        )
        self.assertEqual(len(self.listed(lat="x", lon="y")), 6)

    def test_query_count_does_not_grow_with_cafes(self):
        with self.assertNumQueries(4):
            rank_cafes(Cafe.objects.all())

    def test_mobile_list_uses_the_same_order(self):
        names = [cafe["name"] for cafe in self.client.get("/api/cafes/").json()]
        self.assertEqual(names, self.listed())
