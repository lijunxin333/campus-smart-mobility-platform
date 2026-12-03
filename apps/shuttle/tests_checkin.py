# 文件用途：签到核验与预约凭证回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：覆盖预约码发放、司机归属与时间窗、重复签到、未签到统计、网页隐私及旧预约码迁移。

from datetime import datetime, time, timedelta
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from tests.legacy_seed import seed_legacy_fixtures
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import OperationLog, ShuttleBooking, ShuttleCheckIn, ShuttleRoute, Vehicle
from .services import booking, checkin, scheduling


class CheckInTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.make_aware(datetime(2026, 11, 24, 7, 30))
        cls.day = timezone.localdate(cls.now)
        seed_legacy_fixtures(base_date=cls.day, stdout=StringIO())
        users = get_user_model().objects
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.driver = users.get(username="demo_driver")
        cls.student = users.get(username="demo_student_a")
        cls.other = users.get(username="demo_student_b")
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        cls.route.kind = ShuttleRoute.Kind.HUB
        cls.route.save(update_fields=["kind"])
        cls.vehicle = Vehicle.objects.get(code="DEMO-VEHICLE")
        cls.trip = scheduling.create_temporary_trip(
            cls.operator, route=cls.route, operating_date=cls.day, departure_time=time(8),
            request_id=uuid4(), vehicle=cls.vehicle, capacity=2, now=cls.now,
        )
        scheduling.publish_trip(cls.operator, cls.trip.pk, now=cls.now)
        cls.reservation = booking.reserve(cls.student, cls.trip.pk, now=cls.now)
        cls.site_code = checkin.issue_onsite_code(cls.operator, cls.trip.pk, now=cls.now).onsite_checkin_code

    def verify(self, *, actor=None, **changes):
        fields = {"code": self.site_code, "now": self.now}
        fields.update(changes)
        return checkin.self_check_in(actor or self.student, self.trip.pk, **fields)

    def test_promotion_uses_shared_site_code_without_issuing_personal_code(self):
        self.trip.capacity = 1
        self.trip.save(update_fields=["capacity"])
        self.assertIsNone(self.reservation.checkin_code)
        repeated = booking.reserve(self.student, self.trip.pk, now=self.now)
        self.assertEqual(repeated.checkin_code, self.reservation.checkin_code)
        waiting = booking.reserve(self.other, self.trip.pk, now=self.now)
        self.assertIsNone(waiting.checkin_code)
        booking.cancel(self.student, self.reservation.pk, now=self.now)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, ShuttleBooking.Status.CONFIRMED)
        self.assertIsNone(waiting.checkin_code)
        self.assertEqual(self.verify(actor=self.other).booking_id, waiting.pk)

    def test_checkin_denies_bad_identity_and_outside_window(self):
        for invalid in (
            {"actor": self.other},
            {"code": "WRONG"},
            {"now": self.now - timedelta(seconds=1)},
            {"now": self.now + timedelta(minutes=30)},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.verify(**invalid)
        self.assertFalse(ShuttleCheckIn.objects.exists())
        self.assertFalse(OperationLog.objects.filter(action="checkin").exists())

    def test_driver_cannot_issue_or_use_a_checkin_code(self):
        with self.assertRaises(PermissionDenied):
            checkin.issue_onsite_code(self.driver, self.trip.pk, now=self.now)
        with self.assertRaises(PermissionDenied):
            self.verify(actor=self.driver)

    def test_success_is_unique_and_ended_trip_counts_missed_confirmed_passengers(self):
        missed = booking.reserve(self.other, self.trip.pk, now=self.now)
        result = self.verify()
        self.assertEqual((result.booking_id, result.operator_id), (self.reservation.pk, self.student.pk))
        with self.assertRaises(PermissionDenied):
            self.verify(actor=self.operator)
        with self.assertRaisesMessage(ValidationError, "请勿重复"):
            self.verify()
        self.assertEqual(ShuttleCheckIn.objects.count(), 1)
        self.assertEqual(OperationLog.objects.filter(action="checkin").count(), 1)
        scheduling.close_trip(self.operator, self.trip.pk, cancel=False, now=self.now + timedelta(minutes=30))
        self.client.force_login(self.operator)
        self.assertContains(self.client.get(reverse("shuttle:checkin_trip", args=[self.trip.pk])), "未签到 1 人")
        self.assertFalse(ShuttleCheckIn.objects.filter(booking=missed).exists())

    def test_student_code_and_status_are_private_and_http_post_creates_checkin(self):
        detail = reverse("shuttle:booking_detail", args=[self.reservation.pk])
        self.client.force_login(self.student)
        with patch("apps.shuttle.views.timezone.now", return_value=self.now):
            response = self.client.get(detail)
        self.assertContains(response, "输入现场签到码")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(detail).status_code, 404)
        url = reverse("shuttle:checkin_trip", args=[self.trip.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.driver)
        with patch("apps.shuttle.services.checkin.timezone.now", return_value=self.now):
            self.assertEqual(self.client.get(reverse("accounts:driver")).status_code, 410)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"code": self.site_code}).status_code, 403)
            self.client.force_login(self.student)
            entry = reverse("shuttle:onsite_checkin", args=[self.trip.pk])
            self.assertRedirects(self.client.post(entry, {"code": self.site_code}), detail)
            self.assertEqual(self.client.post(entry, {"code": self.site_code}).status_code, 409)
        self.client.force_login(self.student)
        self.assertContains(self.client.get(detail), "已签到")
        self.assertNotContains(self.client.get(detail), "预约凭证")
        self.assertContains(self.client.get(reverse("accounts:student")), "已签到")

    def test_migration_backfills_existing_confirmed_codes_without_replacing_them(self):
        ShuttleBooking.objects.filter(pk=self.reservation.pk).update(checkin_code=None)
        waiting = booking.reserve(self.other, self.trip.pk, now=self.now)
        ShuttleBooking.objects.filter(pk=waiting.pk).update(
            status=ShuttleBooking.Status.WAITLISTED, waitlisted_at=self.now, checkin_code=None,
        )
        migration = import_module("apps.shuttle.migrations.0002_backfill_checkin_codes")
        migrate = migration.backfill_checkin_codes
        with patch.object(migration, "token_hex", return_value="a" * 16):
            migrate(apps, SimpleNamespace(connection=connection))
        self.reservation.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(self.reservation.checkin_code, "A" * 16)
        self.assertIsNone(waiting.checkin_code)
        migrate(apps, SimpleNamespace(connection=connection))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.checkin_code, "A" * 16)
