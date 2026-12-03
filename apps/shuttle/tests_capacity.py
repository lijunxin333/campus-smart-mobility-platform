# 文件用途：动态运力与增班回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：验证可预约余位、候补去重、时段范围、运力建议、增班防重和访问控制。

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

from .models import ShuttleBooking, ShuttleRoute, ShuttleTrip, Vehicle
from .services import booking, capacity, scheduling


class CapacityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.make_aware(datetime(2026, 11, 24, 7, 30))
        cls.day = timezone.localdate(cls.now)
        seed_legacy_fixtures(base_date=cls.day, stdout=StringIO())
        users = get_user_model().objects
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.student = users.get(username="demo_student_a")
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        cls.route.kind = ShuttleRoute.Kind.HUB
        cls.route.save(update_fields=["kind"])
        cls.window = capacity.CapacityWindow(cls.day, cls.route, time(8), time(10))
        cls.standard_vehicle = Vehicle.objects.get(code="DEMO-VEHICLE")
        cls.extra_vehicle = Vehicle.objects.create(
            code="TEST-EXTRA", plate_number="TEST-EXTRA", passenger_capacity=2, kind="小巴",
            default_driver=cls.standard_vehicle.default_driver,
        )
        trip = scheduling.create_temporary_trip(
            cls.operator, route=cls.route, operating_date=cls.day, departure_time=time(8),
            vehicle=cls.standard_vehicle, capacity=2, request_id=uuid4(), now=cls.now,
        )
        cls.trip = scheduling.publish_trip(cls.operator, trip.pk, now=cls.now)
        cls.candidates = [cls.student, users.get(username="demo_student_b")]
        student_group = cls.student.groups.get(name=Role.STUDENT)
        for i in range(3):
            user = users.create_user(username=f"capacity_student_{i}")
            user.groups.add(student_group)
            cls.candidates.append(user)
        for actor in cls.candidates:
            booking.reserve(actor, cls.trip.pk, now=cls.now)

    def estimate(self):
        return capacity.estimate(self.operator, self.window, vehicle_capacity=2, now=self.now)

    def test_shortage_counts_current_bookable_seats_and_rounds_up(self):
        result = self.estimate()
        self.assertEqual(
            tuple(result[key] for key in ("capacity", "confirmed", "remaining", "unserved", "shortage", "suggested_trips")),
            (2, 2, 0, 3, 3, 2),
        )

    def test_scoping_ignores_other_dates_routes_directions_and_time_windows(self):
        create = scheduling.create_temporary_trip
        other_route = ShuttleRoute.objects.get(code="DEMO-FT-HD")
        other_route.kind = ShuttleRoute.Kind.HUB
        other_route.save(update_fields=["kind"])
        for day, route, departure, vehicle in (
            (self.day + timedelta(days=1), self.route, time(8), self.standard_vehicle),
            (self.day, other_route, time(8), self.extra_vehicle),
            (self.day, self.route, time(10), self.standard_vehicle),
        ):
            trip = create(
                self.operator, route=route, operating_date=day, departure_time=departure,
                vehicle=vehicle, request_id=uuid4(), now=self.now,
            )
            scheduling.publish_trip(self.operator, trip.pk, now=self.now)
        another_direction = create(
            self.operator, route=self.route, operating_date=self.day, departure_time=time(9),
            vehicle=self.extra_vehicle, request_id=uuid4(), now=self.now,
        )
        another_direction.direction_snapshot = "其他方向"
        another_direction.save(update_fields=["direction_snapshot"])
        scheduling.publish_trip(self.operator, another_direction.pk, now=self.now)
        self.assertEqual(self.estimate()["capacity"], 2)
        self.assertEqual(self.estimate()["shortage"], 3)

    def test_waitlist_deduplicates_and_excludes_students_confirmed_elsewhere_in_group(self):
        trip = scheduling.create_temporary_trip(
            self.operator, route=self.route, operating_date=self.day, departure_time=time(8),
            vehicle=self.extra_vehicle, capacity=1, request_id=uuid4(), now=self.now,
        )
        scheduling.publish_trip(self.operator, trip.pk, now=self.now)
        booking.reserve(self.candidates[2], trip.pk, now=self.now)
        booking.reserve(self.candidates[3], trip.pk, now=self.now)
        result = self.estimate()
        self.assertEqual((result["unserved"], result["shortage"]), (2, 2))

    def test_expired_and_not_yet_bookable_trips_are_excluded(self):
        ShuttleTrip.objects.filter(pk=self.trip.pk).update(
            booking_opens_at=self.now - timedelta(hours=2), booking_closes_at=self.now,
        )
        self.assertEqual(self.estimate()["capacity"], 0)
        ShuttleTrip.objects.filter(pk=self.trip.pk).update(
            booking_opens_at=self.now + timedelta(minutes=5), booking_closes_at=self.trip.departure_at,
        )
        self.assertEqual(self.estimate()["unserved"], 0)

    def test_confirmed_addition_is_published_idempotent_and_keeps_waiting_students(self):
        inputs = {
            "departure_time": time(8, 20), "vehicle": self.extra_vehicle, "capacity": 2,
            "request_id": uuid4(), "now": self.now,
        }
        trip = capacity.add_trip(self.operator, self.window, **inputs)
        self.assertEqual(trip.status, ShuttleTrip.Status.PUBLISHED)
        self.assertEqual(trip.trip_stops.count(), 2)
        self.assertEqual(capacity.add_trip(self.operator, self.window, **inputs).pk, trip.pk)
        self.assertEqual(self.trip.bookings.filter(status=ShuttleBooking.Status.WAITLISTED).count(), 3)
        self.assertEqual(self.estimate()["shortage"], 1)

    def test_invalid_addition_or_unauthorized_request_creates_no_trip(self):
        params = {
            "departure_time": time(8, 20), "vehicle": self.extra_vehicle, "capacity": 2,
            "request_id": uuid4(), "now": self.now,
        }
        with self.assertRaises(PermissionDenied):
            capacity.add_trip(self.student, self.window, **params)
        with self.assertRaises(ValidationError):
            capacity.add_trip(self.operator, self.window, **{**params, "departure_time": time(10)})
        with self.assertRaises(ValidationError):
            capacity.add_trip(self.operator, self.window, **{**params, "vehicle": self.standard_vehicle})
        self.assertEqual(ShuttleTrip.objects.count(), 1)

    def test_capacity_page_advises_and_posts_addition(self):
        query = {
            "route": self.route.pk, "operating_date": self.day.isoformat(), "start_time": "08:00",
            "end_time": "10:00", "vehicle_capacity": 2,
        }
        self.client.force_login(self.operator)
        page = reverse("shuttle:capacity_overview")
        add = reverse("shuttle:add_capacity_trip")
        with patch("apps.shuttle.services.capacity.timezone.now", return_value=self.now):
            self.assertContains(self.client.get(page, query), "2 个车次")
            self.assertEqual(self.client.get(add, query).status_code, 405)
            response = self.client.post(add, {
                **query, "direction": self.route.direction_label, "departure_time": "08:20",
                "vehicle": self.extra_vehicle.pk, "capacity": 2, "request_id": uuid4(),
            }, follow=True)
            self.assertContains(response, "1 个车次")
        self.assertEqual(ShuttleTrip.objects.filter(status=ShuttleTrip.Status.PUBLISHED).count(), 2)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(page, query).status_code, 403)
