import csv
import io
from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from reviews.models import (
    Cafe, CafeCheckIn, CafeRelationship, CafeReward, CafeStat, CafeWhisper, UserCoupon,
    UserPointTransaction, UserRewardUnlock,
)

from .exports import EXPORTS, safe_cell


def when(month, day, hour=0):
    return timezone.make_aware(datetime(2026, month, day, hour))


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class GotaStatsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.root = users.create_superuser("administrador", date_joined=when(1, 1))
        cls.staff = users.create_user("operador", is_staff=True, date_joined=when(1, 1))
        cls.member = users.create_user(
            "nombre_privado", email="privado@example.test", first_name="NombrePrivado",
            date_joined=when(4, 1), apple_refresh_token="token_privado",
        )
        cls.second = users.create_user("segunda", date_joined=when(4, 26))
        cls.inactive = users.create_user("sin_acciones", date_joined=when(4, 1), last_login=when(4, 30))
        cls.cafe = Cafe.objects.create(name="Café privado de prueba", province="CABA", location='  =1+2,"texto"')
        cls.other = Cafe.objects.create(name="Otra cafetería", province="CABA", location=cls.cafe.location)
        cls.reward = CafeReward.objects.create(cafe=cls.cafe, name="Beneficio de prueba")
        CafeReward.objects.create(cafe=cls.cafe, name="Otro vigente", valid_from=when(4, 1))
        CafeReward.objects.create(cafe=cls.other, name="Futuro", valid_from=when(5, 2))
        CafeReward.objects.create(cafe=cls.other, name="Inactivo", is_active=False)
        CafeReward.objects.create(cafe=cls.other, name="Pasado", valid_until=when(4, 29))
        cls.at(CafeWhisper, when(4, 1), user=cls.member, cafe=cls.cafe, text="huella privada de prueba")
        cls.at(CafeRelationship, when(4, 1), user=cls.member, cafe=cls.cafe,
               status=CafeRelationship.VISITED, private_note="nota_privada")
        cls.at(CafeCheckIn, when(4, 8), user=cls.member, cafe=cls.cafe,
               latitude=-33.987654, longitude=-57.987654, distance_meters=10, is_valid=True)
        cls.at(CafeCheckIn, when(4, 25), user=cls.member, cafe=cls.cafe,
               latitude=-33.987654, longitude=-57.987654, distance_meters=1000, is_valid=False)
        cls.at(CafeWhisper, when(4, 30, 23), user=cls.second, cafe=cls.cafe, text="fin de mes")
        cls.at(CafeWhisper, when(5, 1), user=cls.second, cafe=cls.cafe, text="fuera del filtro")
        cls.at(UserPointTransaction, when(4, 30), user=cls.inactive, action="manual_adjustment", points=-2)
        unlock = UserRewardUnlock.objects.create(user=cls.inactive, unlock_type="welcome")
        UserRewardUnlock.objects.filter(pk=unlock.pk).update(unlocked_at=when(4, 30))
        cls.coupon(when(4, 25), when(4, 26), status=UserCoupon.Status.AVAILABLE)
        cls.coupon(when(4, 24), when(4, 26), status=UserCoupon.Status.EXPIRED)
        cls.coupon(when(4, 24), when(4, 26), status=UserCoupon.Status.CANCELLED)
        cls.coupon(when(3, 30), when(4, 26), status=UserCoupon.Status.USED, used_at=when(4, 2))
        cls.coupon(when(4, 30), when(5, 1), status=UserCoupon.Status.AVAILABLE)
        CafeStat.objects.create(cafe=cls.cafe, date=date(2026, 4, 20), views=9)
        CafeStat.objects.create(cafe=cls.cafe, date=date(2026, 2, 20), views=0)

    @classmethod
    def at(cls, model, timestamp, **fields):
        obj = model.objects.create(**fields)
        model.objects.filter(pk=obj.pk).update(created_at=timestamp)

    @classmethod
    def coupon(cls, issued, expires, **fields):
        coupon = UserCoupon.objects.create(
            user=cls.member, cafe=cls.cafe, reward=cls.reward, expires_at=expires,
            reward_text_snapshot="texto_privado", **fields,
        )
        UserCoupon.objects.filter(pk=coupon.pk).update(obtained_at=issued)

    def setUp(self):
        self.index = reverse("admin:index")
        self.dashboard = reverse("gota_stats:dashboard")
        self.interval = {"desde": "2026-04-01", "hasta": "2026-04-30"}
        freeze = patch("gota_stats.admin.timezone.now", return_value=when(5, 1) + timedelta(hours=12))
        freeze.start()
        self.addCleanup(freeze.stop)

    def export_url(self, dataset):
        return reverse("gota_stats:export", args=[dataset])

    def rows(self, dataset, filters=None):
        response = self.client.get(self.export_url(dataset), self.interval if filters is None else filters)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="gota-{dataset}.csv"')
        self.assertIn("no-store", response["Cache-Control"])
        text = b"".join(response.streaming_content).decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text, newline="")))

    def test_navigation_and_all_endpoints_require_a_superuser(self):
        urls = [self.dashboard, *(self.export_url(dataset) for dataset in EXPORTS)]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.member)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(self.index), self.dashboard)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.root)
        self.assertContains(self.client.get(self.index), self.dashboard)
        response = self.client.get(self.dashboard, self.interval)
        self.assertContains(response, "Estadísticas de Gota")
        self.assertIn("no-store", response["Cache-Control"])
        for url in urls:
            self.assertEqual(self.client.post(url).status_code, 405)

    def test_activity_windows_and_mature_cohort_denominators(self):
        self.client.force_login(self.root)
        response = self.client.get(self.dashboard, {"desde": "2026-04-30", "hasta": "2026-04-30"})
        self.assertEqual(dict(response.context["rolling"]), {7: 2, 30: 2, 90: 2})
        self.assertEqual(response.context["accounts"], 5)
        self.assertEqual(response.context["cohort_rows"], [])
        activation, retention, d30, d60 = self.rows("cohortes")
        self.assertEqual((activation["altas"], activation["usuarios_observados"],
                          activation["usuarios_elegibles"], activation["porcentaje"]), ("3", "1", "2", "50.0"))
        self.assertEqual((retention["usuarios_observados"], retention["usuarios_elegibles"]), ("1", "2"))
        self.assertEqual((d30["porcentaje"], d60["porcentaje"]), ("", ""))
        today = self.rows("cohortes", {"desde": "2026-04-01", "hasta": "2026-05-01"})
        self.assertEqual(today[2]["usuarios_elegibles"], "0")

    def test_monthly_metrics_boundaries_and_missing_aggregate_views(self):
        self.client.force_login(self.root)
        february, march, april = self.rows("mensual", {"desde": "2026-02-19", "hasta": "2026-04-30"})
        self.assertEqual((february["desde"], february["vistas_agregadas"], february["filas_cafeteria_dia"]),
                         ("2026-02-19", "0", "1"))
        self.assertEqual((march["vistas_agregadas"], march["filas_cafeteria_dia"]), ("", "0"))
        expected = {
            "altas": "3", "huellas": "2", "listas": "1", "check_ins": "2",
            "check_ins_validos": "1", "actividad_observada": "2", "movimientos_puntos": "1",
            "puntos_netos": "-2", "desbloqueos": "1", "cupones_emitidos": "4",
            "cupones_usados": "1", "cupones_vencidos": "2", "vistas_agregadas": "9",
        }
        self.assertEqual({key: april[key] for key in expected}, expected)

    def test_csv_uses_consistent_pseudonyms_and_allowlisted_columns(self):
        self.client.force_login(self.root)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(self.dashboard, self.interval).status_code, 200)
            users = self.rows("usuarios")
            events = self.rows("eventos")
            cafes = self.rows("cafeterias")
            locations = self.rows("ubicaciones")
            self.rows("mensual")
            self.rows("cohortes")
        for query in queries:
            statement = query["sql"].lstrip().upper()
            if statement.startswith("DECLARE "):
                self.assertIn(" CURSOR ", statement)
                statement = statement.split(" FOR ", 1)[-1]
            self.assertTrue(statement.lstrip("( ").startswith("SELECT"), statement.split(maxsplit=1)[0])
        user_ids = {row["usuario"] for row in users}
        self.assertEqual(set(users[0]), {"usuario", "fecha_alta"})
        self.assertEqual(set(events[0]), {"evento", "fecha", "usuario", "cafeteria", "cupon", "beneficio", "detalle"})
        self.assertTrue(user_ids >= {row["usuario"] for row in events if row["usuario"]})
        self.assertEqual(len(user_ids), 3)
        cafe_ids = {row["cafeteria"] for row in cafes}
        self.assertTrue(cafe_ids >= {row["cafeteria"] for row in events if row["cafeteria"]})
        self.assertTrue(user_ids.isdisjoint(cafe_ids))
        self.assertEqual(locations[0]["localidad"], "Desconocida")
        self.assertEqual(locations[0]["cafeterias"], "2")
        self.assertEqual(locations[0]["cafeterias_con_beneficios_activos"], "1")
        self.assertEqual([row["detalle"] for row in events if row["evento"] == "movimientos_puntos"], ["-2"])
        issued = {row["cupon"] for row in events if row["evento"] == "cupones_emitidos"}
        expired = {row["cupon"] for row in events if row["evento"] == "cupones_vencidos"}
        self.assertEqual(len(expired), 2)
        self.assertTrue(issued >= expired)
        payload = str((users, events, cafes, locations))
        for private in ("privado@example.test", "NombrePrivado", "token_privado", "nota_privada", "-33.987654",
                        "texto_privado", "huella privada de prueba", "Café privado de prueba"):
            self.assertNotIn(private, payload)
        for code, token in UserCoupon.objects.values_list("code", "qr_token"):
            self.assertNotIn(code, payload)
            self.assertNotIn(token, payload)

    def test_filters_and_missing_dataset(self):
        self.client.force_login(self.root)
        for filters in (
            {"desde": "no-es-fecha"}, {"desde": "2026-04-02", "hasta": "2026-04-01"},
            {"hasta": "2026-05-02"}, {"hasta": "0001-01-01"},
        ):
            self.assertEqual(self.client.get(self.dashboard, filters).status_code, 400)
            self.assertEqual(self.client.get(self.export_url("eventos"), filters).status_code, 400)
        self.assertEqual(self.client.get(self.export_url("inexistente")).status_code, 404)
        response = self.client.get(self.dashboard)
        self.assertEqual(response.context["period"].first, date(2025, 6, 1))

    def test_csv_formula_prefixes(self):
        for value in ("=1", " +1", "-1", "@SUM", "\ttexto", "\rtexto", "\ntexto", "  \ufeff＝1"):
            self.assertEqual(safe_cell(value), "'" + value)
        self.assertEqual(safe_cell(-1), -1)
        self.assertEqual(safe_cell("CABA"), "CABA")

    def test_locations_only_output_the_validated_catalog(self):
        self.client.force_login(self.root)
        unsafe = [
            "privado@example.test", "-34.595652,-58.387936", "+54 11 5555 7890",
            '=HYPERLINK("https://example.invalid","Palermo")', "Palermo: Juan Pérez",
        ]
        for index, location in enumerate(unsafe):
            Cafe.objects.create(name=f"Inválida {index}", province="CABA", location=location)
        Cafe.objects.create(name="Provincia inválida", province="provincia@example.test", location="Palermo")
        Cafe.objects.create(name="Otra provincia", province="Mendoza", location="Palermo")
        Cafe.objects.create(name="Válida", province="CABA", location="  palERMO ")
        Cafe.objects.create(name="También válida", province="Ciudad Autónoma de Buenos Aires", location="Palermo")
        Cafe.objects.create(name="Fuera de CABA", province="CORDOBA", location="rio cuarto")
        cafes = self.rows("cafeterias")
        locations = self.rows("ubicaciones")
        for value in [*unsafe, "provincia@example.test"]:
            self.assertNotIn(value, str((cafes, locations)))
            self.assertNotContains(self.client.get(self.dashboard, self.interval), value)
        self.assertEqual({(row["provincia"], row["localidad"]): row["cafeterias"] for row in locations}, {
            ("CABA", "Desconocida"): "7",
            ("CABA", "Palermo"): "2",
            ("Córdoba", "Río Cuarto"): "1",
            ("Desconocida", "Desconocida"): "1",
            ("Mendoza", "Desconocida"): "1",
        })
        self.assertEqual(set(unsafe), set(Cafe.objects.filter(name__startswith="Inválida").values_list("location", flat=True)))

    def test_panel_and_export_have_independent_calendar_limits(self):
        self.client.force_login(self.root)
        panel_limit = {"desde": "2025-06-01", "hasta": "2026-05-01"}
        self.assertEqual(len(self.client.get(self.dashboard, panel_limit).context["monthly_rows"]), 12)
        historical = {"desde": "2024-06-01", "hasta": "2026-05-01"}
        self.assertContains(self.client.get(self.dashboard, historical), "hasta 12 meses", status_code=400)
        via_form = {f"csv-{key}": value for key, value in historical.items()}
        self.assertEqual(len(self.rows("mensual", via_form)), 24)
        too_long = {"desde": "2024-05-31", "hasta": "2026-05-01"}
        for dataset in EXPORTS:
            self.assertContains(self.client.get(self.export_url(dataset), too_long), "hasta 24 meses", status_code=400)

    def test_csv_rejects_over_row_and_byte_limits_before_streaming(self):
        self.client.force_login(self.root)
        with patch("gota_stats.exports.MAX_EXPORT_ROWS", 3):
            self.assertEqual(len(self.rows("usuarios")), 3)
        with patch("gota_stats.exports.MAX_EXPORT_ROWS", 2):
            response = self.client.get(self.export_url("usuarios"), self.interval)
            self.assertContains(response, "Reducí el período", status_code=413)
            self.assertFalse(response.streaming)
            self.assertNotIn("Content-Disposition", response)
        response = self.client.get(self.export_url("cafeterias"), self.interval)
        exact_size = int(response["Content-Length"])
        self.assertEqual(sum(len(chunk) for chunk in response.streaming_content), exact_size)
        with patch("gota_stats.exports.MAX_EXPORT_BYTES", exact_size):
            self.assertEqual(len(self.rows("cafeterias")), 2)
        with patch("gota_stats.exports.MAX_EXPORT_BYTES", exact_size - 1):
            response = self.client.get(self.export_url("cafeterias"), self.interval)
            self.assertContains(response, "límite", status_code=413)
            self.assertFalse(response.streaming)
