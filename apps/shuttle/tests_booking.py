# 文件用途：预约与候补回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：验证预约窗口、权限与归属、取消保护、候补顺序、重复提交及学生网页流程。

from datetime import datetime, time, timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role

from .models import OperationLog, ShuttleBooking, ShuttleCheckIn, ShuttleRoute, ShuttleTrip, Vehicle
from .services import booking, scheduling


class BookingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.make_aware(datetime(2026, 11, 24, 7))
        seed_legacy_fixtures(base_date=timezone.localdate(cls.now), stdout=StringIO())
        users = get_user_model().objects
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.first = users.get(username="demo_student_a")
        cls.second = users.get(username="demo_student_b")
        cls.third = users.create_user(username="student_c")
        cls.third.groups.add(cls.first.groups.get(name=Role.STUDENT))
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        cls.route.kind = ShuttleRoute.Kind.HUB
        cls.route.save(update_fields=["kind"])
        cls.trip = scheduling.create_temporary_trip(
            cls.operator, route=cls.route, operating_date=timezone.localdate(cls.now),
            departure_time=time(8), vehicle=Vehicle.objects.get(code="DEMO-VEHICLE"),
            capacity=1, request_id=uuid4(), now=cls.now,
        )
        scheduling.publish_trip(cls.operator, cls.trip.pk, now=cls.now)

    def test_booking_is_idempotent_and_cancellation_promotes_fifo_at_tied_time(self):
        first = booking.reserve(self.first, self.trip.pk, now=self.now)
        second = booking.reserve(self.second, self.trip.pk, now=self.now)
        third = booking.reserve(self.third, self.trip.pk, now=self.now)
        self.assertEqual(first.status, ShuttleBooking.Status.CONFIRMED)
        self.assertEqual(second.status, ShuttleBooking.Status.WAITLISTED)
        self.assertEqual(booking.reserve(self.first, self.trip.pk, now=self.now).pk, first.pk)
        self.assertEqual(self.trip.bookings.count(), 3)
        self.route.fare_rules.update(amount_cents=900)
        booking.cancel(self.first, first.pk, now=self.now)
        booking.cancel(self.first, first.pk, now=self.now)
        for record in (first, second, third):
            record.refresh_from_db()
        self.assertEqual(first.status, ShuttleBooking.Status.CANCELLED)
        self.assertEqual(second.status, ShuttleBooking.Status.CONFIRMED)
        self.assertEqual(third.status, ShuttleBooking.Status.WAITLISTED)
        self.assertEqual((first.fare_snapshot_cents, second.fare_snapshot_cents), (300, 300))
        self.assertEqual(OperationLog.objects.filter(action="promote").count(), 1)

    def test_booking_before_open_and_after_close_is_denied(self):
        for when in (self.trip.booking_opens_at - timedelta(seconds=1), self.trip.booking_closes_at):
            with self.subTest(when=when), self.assertRaises(ValidationError):
                booking.reserve(self.first, self.trip.pk, now=when)
        self.assertFalse(self.trip.bookings.exists())

    def test_ownership_and_checkin_protect_existing_record(self):
        record = booking.reserve(self.first, self.trip.pk, now=self.now)
        with self.assertRaises(PermissionDenied):
            booking.cancel(self.second, record.pk, now=self.now)
        ShuttleCheckIn.objects.create(
            booking=record, operator=self.operator, verification_method=ShuttleCheckIn.Method.CAMPUS_ID,
        )
        with self.assertRaisesMessage(ValidationError, "已签到"):
            booking.cancel(self.first, record.pk, now=self.now)
        record.refresh_from_db()
        self.assertEqual(record.status, ShuttleBooking.Status.CONFIRMED)

    def test_student_web_flow_and_role_scoped_counts(self):
        self.client.force_login(self.first)
        url = reverse("shuttle:book", args=[self.trip.pk])
        with patch("apps.shuttle.services.booking.timezone.now", return_value=self.now):
            self.assertContains(self.client.get(url), "提交预约")
            self.assertFalse(self.trip.bookings.exists())
            response = self.client.post(url)
        record = self.trip.bookings.get()
        detail = reverse("shuttle:booking_detail", args=[record.pk])
        self.assertRedirects(response, detail)
        self.assertContains(self.client.get(detail), "¥3.00")
        self.assertContains(self.client.get(reverse("accounts:student")), self.route.name)
        self.client.force_login(self.second)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.post(reverse("shuttle:cancel_booking", args=[record.pk])).status_code, 404)
        self.client.force_login(self.operator)
        response = self.client.get(reverse("shuttle:ops_trip_detail", args=[self.trip.pk]))
        self.assertContains(response, "确认 1 人")
