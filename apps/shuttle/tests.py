# 文件用途：班车数据库约束与初始化回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：检查班次、站序、票价、容量、预约与签到约束，并验证演示数据初始化可重复执行。

import uuid
from datetime import date, datetime, time, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from tests.legacy_seed import seed_legacy_fixtures
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.roles import Role

from .models import (
    FareRule,
    RouteStop,
    ScheduleException,
    SchedulePlan,
    ShuttleBooking,
    ShuttleCheckIn,
    ShuttleRoute,
    ShuttleTrip,
    TripStop,
    Vehicle,
)


class ShuttleConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.base_date = date(2026, 11, 24)
        seed_legacy_fixtures(base_date=cls.base_date, stdout=StringIO())
        users = get_user_model().objects
        cls.student = users.get(username="demo_student_a")
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.plan = SchedulePlan.objects.get(code="DEMO-HD-FT-PLAN")
        cls.departure = datetime.combine(cls.base_date, time(8), tzinfo=ZoneInfo("Asia/Shanghai"))

    def create_trip(self, **changes):
        attributes = {
            "code": "TEST-TRIP",
            "route": self.plan.route,
            "plan": self.plan,
            "source": ShuttleTrip.Source.SCHEDULED,
            "plan_revision": 1,
            "operating_date": self.base_date,
            "departure_at": self.departure,
            "vehicle_release_at": self.departure + timedelta(hours=1),
            "booking_opens_at": self.departure - timedelta(days=1),
            "booking_closes_at": self.departure,
            "route_name_snapshot": self.plan.route.name,
            "direction_snapshot": "海淀 → 丰台",
        }
        attributes.update(changes)
        return ShuttleTrip.objects.create(**attributes)

    def make_booking(self, trip):
        boarding = TripStop.objects.create(
            trip=trip, sequence=1, name_snapshot="海淀站", allows_boarding=True,
            is_booking_boarding_stop=True, estimated_arrival_at=self.departure,
            estimated_departure_at=self.departure,
        )
        alighting = TripStop.objects.create(
            trip=trip, sequence=2, name_snapshot="丰台站", allows_alighting=True,
            is_booking_alighting_stop=True,
            estimated_arrival_at=self.departure + timedelta(minutes=45),
            estimated_departure_at=self.departure + timedelta(minutes=45),
        )
        return ShuttleBooking.objects.create(
            trip=trip, student=self.student, boarding_stop=boarding, alighting_stop=alighting,
            status=ShuttleBooking.Status.CONFIRMED, confirmed_at=self.departure - timedelta(hours=1),
            fare_snapshot_cents=300,
        )

    def test_scheduled_trip_stays_unique_after_cancellation(self):
        self.create_trip(status=ShuttleTrip.Status.CANCELLED)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_trip(code="TEST-DUPLICATE")

    def test_temporary_trip_uses_unique_request_id(self):
        attributes = {
            "plan": None, "plan_revision": None, "source": ShuttleTrip.Source.TEMPORARY,
            "temporary_request_id": uuid.uuid4(),
        }
        self.create_trip(**attributes)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_trip(code="TEST-DUPLICATE", **attributes)
        self.create_trip(code="TEST-OTHER", **{**attributes, "temporary_request_id": uuid.uuid4()})

    def test_incomplete_draft_cannot_be_published(self):
        trip = self.create_trip()
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShuttleTrip.objects.filter(pk=trip.pk).update(status=ShuttleTrip.Status.PUBLISHED)

    def test_date_exceptions_are_unique_within_their_own_scope(self):
        common = {"operating_date": self.base_date, "reason": "演示", "updated_by": self.operator}
        global_suspend = dict(common, scope=ScheduleException.Scope.CAMPUS_WIDE,
                              action=ScheduleException.Action.SUSPEND)
        plan_operate = dict(common, scope=ScheduleException.Scope.PLAN, plan=self.plan,
                            action=ScheduleException.Action.OPERATE)
        for values in (global_suspend, plan_operate):
            ScheduleException.objects.create(**values)
            with self.subTest(scope=values["scope"]), self.assertRaises(IntegrityError), transaction.atomic():
                ScheduleException.objects.create(**values)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ScheduleException.objects.create(**{**plan_operate, "plan": None})

    def test_same_route_cannot_reuse_a_stop_sequence(self):
        existing = self.plan.route.route_stops.first()
        with self.assertRaises(IntegrityError), transaction.atomic():
            RouteStop.objects.create(
                route=self.plan.route, stop=existing.stop, sequence=existing.sequence,
                arrival_offset_minutes=10,
            )

    def test_capacity_and_fare_date_bounds_are_enforced(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Vehicle.objects.create(code="INVALID", plate_number="INVALID", kind="演示", passenger_capacity=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            FareRule.objects.create(
                route=self.plan.route, effective_from=self.base_date + timedelta(days=1),
                effective_until=self.base_date, amount_cents=0, updated_by=self.operator,
            )

    def test_booking_and_checkin_backstops(self):
        booking = self.make_booking(self.create_trip())
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShuttleBooking.objects.create(
                trip=booking.trip, student=booking.student, boarding_stop=booking.boarding_stop,
                alighting_stop=booking.alighting_stop, status=ShuttleBooking.Status.CANCELLED,
            )
        ShuttleCheckIn.objects.create(
            booking=booking, operator=self.operator,
            verification_method=ShuttleCheckIn.Method.CAMPUS_ID,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShuttleCheckIn.objects.create(
                booking=booking, operator=self.operator,
                verification_method=ShuttleCheckIn.Method.SIGNED_IN_PAGE,
            )

    def test_seed_is_idempotent_and_preserves_existing_booking_and_fare(self):
        booking = self.make_booking(self.create_trip())
        self.plan.route.fare_rules.update(amount_cents=550)
        output = StringIO()
        seed_legacy_fixtures(base_date=self.base_date + timedelta(days=1), stdout=output)
        self.assertIn("Created 0 records", output.getvalue())
        self.assertEqual(self.plan.route.fare_rules.get().amount_cents, 550)
        booking.refresh_from_db()
        self.assertEqual(booking.fare_snapshot_cents, 300)
        self.assertTrue(self.student.groups.filter(name=Role.STUDENT).exists())
        self.assertFalse(self.student.has_usable_password())
        self.assertEqual(set(ShuttleRoute.objects.values_list("kind", flat=True)), {
            ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.HOLIDAY, ShuttleRoute.Kind.PRACTICE,
        })
