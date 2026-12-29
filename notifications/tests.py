from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from reviews.models import (
    Cafe, CafeRelationship, CafeReward, Review, UserCoupon, UserRewardUnlock,
)

from core.models import DailyCount

from . import firebase, services
from .models import AutomaticNotice, Delivery, Device, InboxItem, Message

Kind = AutomaticNotice.Kind
API = "/api/mobile/devices/"


@override_settings(
    FIREBASE_CREDENTIALS="{}",
    NOTIFICATIONS_IN_BACKGROUND=False,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
)
class NotificationTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            "roma", "roma@example.com", "Clave-123x",
        )
        self.owner = User.objects.create_user("duenio", "d@example.com", "x")
        self.ana = User.objects.create_user("ana", "ana@example.com", "x")
        self.cafe = Cafe.objects.create(
            name="Café Uno", address="Calle 1", location="Quilmes",
            owner=self.owner, latitude=-34.72, longitude=-58.25,
        )
        self.out = []
        self.result = firebase.SENT
        fake = patch.object(firebase, "send_all", self._send)
        fake.start()
        self.addCleanup(fake.stop)

    def _send(self, items):
        self.out += items
        return [self.result] * len(items)

    def device(self, user=None, token="t", **values):
        return Device.objects.create(
            token=token * 30, platform="android", user=user, **values,
        )

    def turn_on(self, *kinds):
        AutomaticNotice.objects.filter(kind__in=kinds).update(is_active=True)

    def run_now(self, function, *args):
        with self.captureOnCommitCallbacks(execute=True):
            return function(*args)

    def review(self, **values):
        return Review.objects.create(**{
            "user": self.ana, "cafe": self.cafe, "location": "Quilmes",
            "rating": 4, "comment": "Rico", **values,
        })

    def coupon(self, days, **values):
        reward = CafeReward.objects.filter(cafe=self.cafe).first()
        if reward is None:
            reward = CafeReward(cafe=self.cafe)
            for field in CafeReward._meta.fields:
                if field.name in ("title", "reward_text", "name"):
                    setattr(reward, field.name, "2x1")
            reward.save()
        return UserCoupon.objects.create(**{
            "user": self.ana, "cafe": self.cafe, "reward": reward,
            "reward_text_snapshot": "2x1 en café",
            "expires_at": timezone.now() + timedelta(days=days), **values,
        })

    # Registro del celular

    def post(self, user=None, **data):
        headers = {}
        if user:
            token, _ = Token.objects.get_or_create(user=user)
            headers["HTTP_AUTHORIZATION"] = f"Token {token.key}"
        body = {"token": "z" * 40, "platform": "android", **data}
        return self.client.post(
            API, body, content_type="application/json", **headers,
        )

    def test_device_keeps_the_zone_but_not_the_location(self):
        self.assertEqual(self.post(lat=-34.73, lon=-58.26).status_code, 200)
        device = Device.objects.get()
        self.assertEqual((device.user, device.zone), (None, "Quilmes"))
        stored = str(Device.objects.values().get())
        self.assertNotIn("34.7", stored)
        self.assertNotIn("58.2", stored)

    def test_same_phone_changes_account_and_keeps_preferences(self):
        self.post(news=False)
        response = self.post(self.ana)
        device = Device.objects.get()
        self.assertEqual((device.user, device.news), (self.ana, False))
        self.assertEqual(response.json()["news"], False)
        self.client.post(
            "/api/mobile/logout/",
            HTTP_AUTHORIZATION=f"Token {Token.objects.get().key}",
        )
        device.refresh_from_db()
        self.assertIsNone(device.user)

    def test_bad_data_is_rejected(self):
        self.assertEqual(self.post(token="x").status_code, 400)
        self.assertEqual(self.post(token=["x"] * 30).status_code, 400)
        self.assertEqual(self.post(platform="web").status_code, 400)
        self.assertEqual(self.post(lat="nan", lon="x").status_code, 200)
        self.assertEqual(self.post(lat="nan", lon="nan").status_code, 200)

    # Avisos por lo que pasa

    def test_new_review_reaches_only_the_owner(self):
        self.device(self.owner, "o")
        self.device(self.ana, "a")
        self.turn_on(Kind.NEW_REVIEW)
        self.run_now(self.review)
        self.assertEqual(len(self.out), 1)
        token, title, body, data = self.out[0]
        self.assertEqual(token, "o" * 30)
        self.assertEqual(title, "Nueva reseña en Café Uno")
        self.assertIn("4 de 5", body)
        self.assertEqual(data["cafe_id"], self.cafe.pk)
        self.assertEqual(data["destination"], "owner_reviews")

    def test_only_the_first_reply_notifies(self):
        self.device(self.ana)
        self.turn_on(Kind.OWNER_REPLY)
        review = self.run_now(self.review)
        for reply in ("  ", "¡Gracias!", "¡Muchas gracias!"):
            review = Review.objects.get(pk=review.pk)
            review.owner_reply = reply
            self.run_now(review.save)
        self.assertEqual([item[1] for item in self.out], ["Café Uno te respondió"])

    def test_nothing_goes_out_when_off_muted_or_without_firebase(self):
        phone = self.device(self.owner)
        self.run_now(self.review)
        self.turn_on(Kind.NEW_REVIEW)
        phone.personal = False
        phone.save()
        self.run_now(self.review)
        phone.personal = True
        phone.save()
        with self.settings(FIREBASE_CREDENTIALS=""):
            self.run_now(self.review)
        self.assertEqual(self.out, [])

    def test_a_failure_never_blocks_the_review(self):
        self.device(self.owner)
        self.turn_on(Kind.NEW_REVIEW)
        with patch.object(services, "queue", side_effect=RuntimeError):
            self.run_now(self.review)
        self.assertEqual(Review.objects.count(), 1)

    # Avisos con fecha

    def test_expiring_coupon_is_notified_once(self):
        self.device(self.ana)
        self.coupon(1)
        self.coupon(10)
        self.coupon(1, status=UserCoupon.Status.USED)
        notice = AutomaticNotice.objects.get(kind=Kind.COUPON_EXPIRING)
        self.assertEqual(self.run_now(services.send_due, notice), 1)
        self.assertEqual(self.run_now(services.send_due, notice), 0)
        self.assertEqual(self.out[0][1], "☕ Tu cupón vence mañana")
        self.assertEqual(
            self.out[0][2], "2x1 en café en Café Uno. ¡No te lo pierdas!",
        )

    def test_pending_reward_is_one_per_person(self):
        self.device(self.ana)
        for points in (100, 200):
            UserRewardUnlock.objects.create(user=self.ana, points_required=points)
        notice = AutomaticNotice.objects.get(kind=Kind.REWARD_PENDING)
        self.assertEqual(self.run_now(services.send_due, notice), 0)
        UserRewardUnlock.objects.update(
            unlocked_at=timezone.now() - timedelta(days=6),
        )
        self.assertEqual(self.run_now(services.send_due, notice), 1)
        self.assertEqual(self.run_now(services.send_due, notice), 0)

    def saved(self, cafe, days, **values):
        saved = CafeRelationship.objects.create(
            user=self.ana, cafe=cafe, status="want_to_go", **values,
        )
        CafeRelationship.objects.filter(pk=saved.pk).update(
            last_status_change_at=timezone.now() - timedelta(days=days),
        )
        return saved

    def cafe_named(self, name):
        return Cafe.objects.create(
            name=name, address="Calle", location="Quilmes",
        )

    def test_visit_reminder_is_one_every_two_weeks(self):
        self.device(self.ana)
        for name, days in (("A", 12), ("B", 8), ("Nuevo", 2), ("Viejo", 50)):
            self.saved(self.cafe_named(name), days)
        notice = AutomaticNotice.objects.get(kind=Kind.VISIT_REMINDER)
        self.assertEqual(self.run_now(services.send_due, notice), 1)
        self.assertEqual(self.out[0][1], "¿Ya fuiste a B?")
        self.assertEqual(self.run_now(services.send_due, notice), 0)
        InboxItem.objects.update(
            created_at=timezone.now() - timedelta(days=15),
        )
        self.assertEqual(self.run_now(services.send_due, notice), 1)
        self.assertEqual(self.out[1][1], "¿Ya fuiste a A?")
        InboxItem.objects.update(
            created_at=timezone.now() - timedelta(days=15),
        )
        self.assertEqual(self.run_now(services.send_due, notice), 0)

    def test_visit_reminder_skips_reviewed_visited_and_own_cafes(self):
        reviewed, visited = self.cafe_named("R"), self.cafe_named("V")
        own = self.cafe_named("P")
        Cafe.objects.filter(pk=own.pk).update(owner=self.ana)
        for cafe in (reviewed, visited, own):
            self.saved(cafe, 8)
        self.review(cafe=reviewed)
        CafeRelationship.objects.filter(cafe=visited).update(status="visited")
        notice = AutomaticNotice.objects.get(kind=Kind.VISIT_REMINDER)
        self.assertEqual(self.run_now(services.send_due, notice), 0)

    def test_scheduled_notices_respect_the_hour(self):
        self.device(self.ana)
        self.turn_on(Kind.COUPON_EXPIRING)
        zone = timezone.get_current_timezone()
        day = timezone.localdate() + timedelta(days=1)
        self.coupon(2)

        def at(hour):
            moment = datetime(day.year, day.month, day.day, hour, tzinfo=zone)
            with patch.object(services.timezone, "now", return_value=moment):
                self.run_now(services.run_scheduled)
            return len(self.out)

        self.assertEqual(at(3), 0)
        self.assertEqual(at(22), 0)
        self.assertEqual(at(11), 1)
        self.coupon(2)
        self.assertEqual(at(12), 1)
        self.assertEqual(at(15), 2)

    def test_unknown_placeholder_is_rejected(self):
        notice = AutomaticNotice.objects.get(kind=Kind.OWNER_REPLY)
        notice.full_clean()
        notice.body = "Hola {nombre}"
        with self.assertRaises(ValidationError):
            notice.full_clean()

    # Mensajes

    def message(self, **values):
        return Message.objects.create(title="Hola", body="Texto", **values)

    def test_audiences(self):
        self.device(self.owner, "o", zone="Quilmes")
        self.device(self.ana, "a", zone="Lanús")
        self.device(None, "n", zone="Quilmes")
        self.device(None, "m", zone="Quilmes", news=False)
        Cafe.objects.create(
            name="Dos", address="C", location="Quilmes", owner=self.owner,
        )
        for expected, values in (
            ("ano", {}),
            ("no", {"audience": "zone", "zone": "Quilmes"}),
            ("o", {"audience": "owners"}),
            ("a", {"audience": "one", "user": self.ana}),
        ):
            found = services.recipients(self.message(**values))
            self.assertEqual(
                "".join(sorted(device.token[0] for device in found)), expected,
            )

    def test_admin_reviews_tests_and_sends_once(self):
        self.device(self.admin, "r")
        self.device(self.ana, "a")
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("admin:notifications_message_add"),
            {"title": "2x1", "body": "Hoy", "audience": "all",
             "destination": "home", "push": "on", "_review": "1"},
        )
        message = Message.objects.get()
        url = reverse("admin:notifications_message_send", args=[message.pk])
        self.assertRedirects(response, url)
        self.assertContains(self.client.get(url), "2 personas")

        self.run_now(self.client.post, url, {"test": "1"})
        self.assertEqual([item[0][0] for item in self.out], ["r"])

        self.run_now(self.client.post, url, {"send": "1"})
        self.run_now(self.client.post, url, {"send": "1"})
        self.assertEqual(len(self.out), 3)

        listing = reverse("admin:notifications_message_changelist")
        self.assertContains(self.client.get(listing), "2 de 2")
        change = reverse("admin:notifications_message_change", args=[message.pk])
        self.assertContains(self.client.get(change), "Ver el resultado")
        self.client.post(change, {"title": "Otro", "body": "x"})
        message.refresh_from_db()
        self.assertEqual(message.title, "2x1")

    def test_admin_pages_open_and_warn_without_firebase(self):
        self.device(self.ana)
        self.coupon(1)
        self.client.force_login(self.admin)
        notice = AutomaticNotice.objects.get(kind=Kind.COUPON_EXPIRING)
        with self.settings(FIREBASE_CREDENTIALS=""):
            for name, args in (
                ("automaticnotice_changelist", []),
                ("automaticnotice_change", [notice.pk]),
                ("message_changelist", []), ("message_add", []),
                ("message_send", [self.message().pk]),
                ("delivery_changelist", []), ("device_changelist", []),
            ):
                url = reverse(f"admin:notifications_{name}", args=args)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, name)
                self.assertNotContains(response, "t" * 30)
            self.assertContains(
                self.client.get(
                    reverse("admin:notifications_automaticnotice_changelist")
                ),
                "Falta conectar Firebase",
            )

    def test_the_send_page_is_only_for_staff(self):
        url = reverse(
            "admin:notifications_message_send", args=[self.message().pk],
        )
        self.client.force_login(self.ana)
        self.assertEqual(self.client.post(url, {"send": "1"}).status_code, 302)
        self.assertEqual(Delivery.objects.count(), 0)

    # Campanita de la app

    def bell(self, user=None, **params):
        headers = {}
        if user:
            token, _ = Token.objects.get_or_create(user=user)
            headers["HTTP_AUTHORIZATION"] = f"Token {token.key}"
        response = self.client.get("/api/mobile/inbox/", params, **headers)
        self.assertEqual(response.status_code, 200)
        return [item["title"] for item in response.json()["items"]]

    def test_personal_notice_is_kept_without_phone_or_permission(self):
        self.turn_on(Kind.NEW_REVIEW)
        self.run_now(self.review)
        self.device(self.owner, personal=False)
        with self.settings(FIREBASE_CREDENTIALS=""):
            self.run_now(self.review)
        self.assertEqual(self.out, [])
        self.assertEqual(
            self.bell(self.owner), ["Nueva reseña en Café Uno"] * 2,
        )
        self.assertEqual(self.bell(self.ana), [])
        self.assertEqual(self.bell(), [])

    def test_bell_shows_each_person_what_is_for_them(self):
        def send(title, **values):
            message = Message.objects.create(title=title, body="x", **values)
            self.run_now(services.send_message, message, self.admin)

        send("todos")
        send("quilmes", audience="zone", zone="Quilmes")
        send("palermo", audience="zone", zone="Palermo")
        send("dueños", audience="owners")
        send("ana", audience="one", user=self.ana)
        Message.objects.create(title="borrador", body="x")
        self.assertEqual(self.bell(), ["todos"])
        self.assertEqual(
            self.bell(lat=-34.72, lon=-58.25), ["quilmes", "todos"],
        )
        self.assertEqual(self.bell(self.owner), ["dueños", "todos"])
        self.device(self.ana, zone="Palermo")
        self.assertEqual(self.bell(self.ana), ["ana", "palermo", "todos"])

    def test_app_only_message_never_reaches_the_phone(self):
        self.device(self.ana)
        message = self.message(push=False)
        with self.settings(FIREBASE_CREDENTIALS=""):
            self.assertEqual(
                self.run_now(services.send_message, message, self.admin), 0,
            )
        self.assertEqual(self.out, [])
        self.assertEqual(self.bell(), ["Hola"])

    def test_expired_removed_and_old_messages_disappear(self):
        now, today = timezone.now(), timezone.localdate()
        day = timedelta(days=1)
        for title, sent_at, values in (
            ("hoy", now, {"show_until": today}),
            ("vencido", now, {"show_until": today - day}),
            ("viejo", now - 61 * day, {}),
            ("quitado", now, {}),
        ):
            Message.objects.create(
                title=title, body="x", sent_at=sent_at, **values,
            )
        self.client.force_login(self.admin)
        self.client.post(
            reverse("admin:notifications_message_changelist"),
            {"action": "remove_from_app",
             "_selected_action": Message.objects.get(title="quitado").pk},
        )
        self.client.logout()
        self.assertEqual(self.bell(), ["hoy"])

    def test_opening_the_bell_does_not_repeat_scheduled_notices(self):
        self.turn_on(Kind.COUPON_EXPIRING)
        self.coupon(1)
        notice = AutomaticNotice.objects.get(kind=Kind.COUPON_EXPIRING)
        self.run_now(services.send_due, notice)
        self.run_now(services.send_due, notice)
        self.assertEqual(InboxItem.objects.count(), 1)

    # Qué funciona

    def use(self, **data):
        return self.client.post(
            "/api/mobile/usage/", data, content_type="application/json",
        ).status_code

    def test_usage_counts_without_people(self):
        message = self.message(sent_at=timezone.now())
        draft = self.message()
        self.assertEqual(self.use(name="share"), 200)
        self.assertEqual(self.use(name="share"), 200)
        for notice in (
            f"m{message.pk}", f"m{draft.pk}", "owner_reply", "otro",
            "m²", "m" + "9" * 50,
        ):
            self.assertEqual(self.use(name="notice_open", notice=notice), 200)
        self.assertEqual(self.use(name="inventado"), 400)
        self.assertEqual(self.use(name=["share"]), 400)
        self.assertEqual(
            dict(DailyCount.objects.values_list("name", "count")),
            {"share": 2, "notice_open": 6, "open_owner_reply": 1},
        )
        message.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual((message.opens, draft.opens), (1, 0))

        url = reverse("gota_stats:usage")
        self.client.force_login(self.ana)
        self.assertNotEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(url), "Tocaron compartir")

    # Resultado de Firebase

    def test_uninstalled_phones_are_removed(self):
        self.device(self.ana)
        self.result = firebase.GONE
        message = self.message()
        self.run_now(services.send_message, message, self.admin)
        self.assertEqual(Device.objects.count(), 0)
        self.assertEqual(Delivery.objects.get().status, "failed")


class FirebaseTests(TestCase):

    def answer(self, status, text=""):
        class Response:
            ok = status == 200
            status_code = status
        Response.text = text
        with patch.object(
            firebase.requests, "post", return_value=Response,
        ) as post:
            result = firebase._send("u", {}, "t", "T", "B", {"cafe_id": 1})
        message = post.call_args.kwargs["json"]["message"]
        self.assertEqual(message["fid"], "t")
        self.assertEqual(message["data"], {"cafe_id": "1"})
        return result

    def test_answers(self):
        self.assertEqual(self.answer(200), firebase.SENT)
        self.assertEqual(self.answer(404), firebase.GONE)
        self.assertEqual(self.answer(400, "UNREGISTERED"), firebase.GONE)
        self.assertEqual(self.answer(500), firebase.FAILED)

    @override_settings(FIREBASE_CREDENTIALS="no es json")
    def test_a_bad_key_fails_without_breaking(self):
        self.assertEqual(
            firebase.send_all([("t", "T", "B", {})]), [firebase.FAILED],
        )
