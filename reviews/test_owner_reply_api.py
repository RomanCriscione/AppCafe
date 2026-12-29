from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Cafe, Review


class OwnerReplyAPITests(TestCase):

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user("duenio", "d@example.com", "x")
        self.other = User.objects.create_user("otro", "o@example.com", "x")
        self.ana = User.objects.create_user(
            "ana@example.com", "ana@example.com", "x", first_name="Ana",
        )
        self.cafe = Cafe.objects.create(
            name="Café Uno", address="Calle 1", location="Quilmes",
            owner=self.owner,
        )
        self.reviews = [
            Review.objects.create(
                user=self.ana, cafe=self.cafe, location="Quilmes",
                rating=5, comment=f"Reseña {number}",
            )
            for number in range(7)
        ]
        self.list_url = f"/api/mobile/cafes/{self.cafe.id}/reviews/"

    def api(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client

    def reply(self, user, text, review=None):
        review = review or self.reviews[-1]
        return self.api(user).put(
            f"/api/mobile/reviews/{review.id}/reply/", {"reply": text},
            format="json",
        )

    def test_owner_sees_every_review_and_pending_ones_first(self):
        self.assertEqual(self.reply(self.owner, " ¡Gracias! ").status_code, 200)
        data = self.api(self.owner).get(self.list_url).json()
        self.assertEqual(len(data["reviews"]), 7)
        self.assertEqual(data["reviews"][-1]["owner_reply"], "¡Gracias!")
        self.assertEqual(data["reviews"][0]["comment"], "Reseña 5")
        self.assertNotIn("ana@example.com", str(data))

    def test_only_the_owner_can_see_and_reply(self):
        for user, expected in ((None, 401), (self.other, 404), (self.ana, 404)):
            self.assertEqual(
                self.api(user).get(self.list_url).status_code, expected,
            )
            self.assertEqual(self.reply(user, "Hola").status_code, expected)
        self.assertFalse(
            Review.objects.exclude(owner_reply=None).exists()
        )

    def test_reply_can_be_removed_and_has_a_limit(self):
        self.reply(self.owner, "Hola")
        self.assertEqual(self.reply(self.owner, "a" * 1001).status_code, 400)
        self.assertEqual(self.reply(self.owner, None).status_code, 400)
        self.reviews[-1].refresh_from_db()
        self.assertEqual(self.reviews[-1].owner_reply, "Hola")
        self.assertEqual(self.reply(self.owner, "").status_code, 200)
        self.reviews[-1].refresh_from_db()
        self.assertEqual(self.reviews[-1].owner_reply, "")

    def test_detail_says_who_is_the_owner(self):
        url = f"/api/mobile/cafes/{self.cafe.id}/"
        for user, expected in (
            (None, False), (self.ana, False), (self.owner, True),
        ):
            self.assertIs(self.api(user).get(url).json()["is_owner"], expected)

    def test_average_has_one_decimal(self):
        Review.objects.filter(pk=self.reviews[0].pk).update(rating=4)
        empty = Cafe.objects.create(
            name="Café Dos", address="Calle 2", location="Quilmes",
        )
        data = self.api().get("/api/cafes/").json()
        averages = {cafe["id"]: cafe["average_rating"] for cafe in data}
        self.assertEqual(averages[self.cafe.id], 4.9)
        self.assertIsNone(averages[empty.id])
