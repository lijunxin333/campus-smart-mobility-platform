# 文件用途：关键业务的 SQLite 并发回归
# 所属模块：工程验证
# 架构层次：并发与事务测试
# 主要职责：验证并发排班、抢座、签到和拼车确认的唯一性及容量规则，并覆盖车辆冲突、事务回滚和锁超时。

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time, timedelta
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from tests.legacy_seed import seed_legacy_fixtures
from django.db import IntegrityError, connections
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.carpool import services as carpool
from apps.carpool.models import CarpoolApplication
from apps.shuttle.models import OperationLog, SchedulePlan, ShuttleBooking, ShuttleCheckIn, ShuttleRoute, ShuttleTrip, Vehicle
from apps.shuttle.services import booking, checkin, scheduling


class SQLiteConcurrencyTests(TransactionTestCase):
    def setUp(self):
        path = connections["default"].settings_dict["NAME"]
        if str(path) == ":memory:" or str(path).startswith("file:"):
            self.skipTest("Use --settings=tests.file_sqlite_settings for independent file connections.")
        self.path = Path(path)
        self.now = timezone.now()
        self.day = timezone.localdate(self.now) + timedelta(days=1)
        seed_legacy_fixtures(base_date=timezone.localdate(self.now), stdout=StringIO())
        users = get_user_model().objects
        self.operator = users.get(username="demo_shuttle_admin")
        self.first = users.get(username="demo_student_a")
        self.second = users.get(username="demo_student_b")
        self.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        self.route.kind = ShuttleRoute.Kind.HUB
        self.route.save(update_fields=["kind"])
        self.vehicle = Vehicle.objects.get(code="DEMO-VEHICLE")

    def _race(self, *operations):
        barrier = Barrier(len(operations))

        def worker(operation):
            db = connections["default"]
            try:
                db.ensure_connection()
                barrier.wait(timeout=10)
                try:
                    outcome = operation()
                except ValidationError as exc:
                    outcome = exc.message
                return id(db.connection), outcome
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=len(operations)) as pool:
            results = list(pool.map(worker, operations))
        self.assertEqual(len({connection for connection, _ in results}), len(operations))
        return [outcome for _, outcome in results]

    def _departure(self, clock, *, assigned=True):
        return scheduling.create_temporary_trip(
            self.operator, route=self.route, operating_date=self.day, departure_time=clock,
            request_id=uuid4(), vehicle=self.vehicle if assigned else None,
            capacity=1 if assigned else None, now=self.now,
        )

    def _published_trip(self):
        return scheduling.publish_trip(self.operator, self._departure(time(12)).pk, now=self.now)

    def test_concurrent_generation_writes_one_trip_and_one_stop_snapshot(self):
        plan = SchedulePlan.objects.get(route=self.route)
        SchedulePlan.objects.filter(pk=plan.pk).update(weekday_mask=127)

        def generate():
            results = scheduling.generate_trips(start=self.day, days=1, actor=self.operator, now=self.now)
            return next(row["status"] for row in results if row["plan"] == plan.code)

        self.assertCountEqual(self._race(generate, generate), ["created", "existing"])
        trip = ShuttleTrip.objects.get(plan=plan, operating_date=self.day)
        self.assertEqual(trip.trip_stops.count(), self.route.route_stops.count())

    def test_last_shuttle_seat_becomes_one_confirmation_and_one_waitlist(self):
        draft = scheduling.create_temporary_trip(
            self.operator, route=self.route, operating_date=self.day,
            departure_time=time(12), capacity=1, request_id=uuid4(), now=self.now,
        )
        trip = scheduling.publish_trip(self.operator, draft.pk, now=self.now)
        self.assertIsNone(trip.vehicle_id)

        def reserve(student):
            return booking.reserve(student, trip.pk, now=self.now).status

        expected = [ShuttleBooking.Status.CONFIRMED, ShuttleBooking.Status.WAITLISTED]
        self.assertCountEqual(self._race(lambda: reserve(self.first), lambda: reserve(self.second)), expected)
        self.assertCountEqual(trip.bookings.values_list("status", flat=True), expected)

    def test_duplicate_checkin_creates_one_checkin_and_one_audit_event(self):
        trip = self._published_trip()
        record = booking.reserve(self.first, trip.pk, now=self.now)

        trip.route.kind = ShuttleRoute.Kind.HUB
        trip.route.save(update_fields=["kind"])
        site = checkin.issue_onsite_code(self.operator, trip.pk, now=self.now)

        def mark():
            checkin.self_check_in(self.first, trip.pk, code=site.onsite_checkin_code,
                                  now=trip.departure_at - timedelta(minutes=10))
            return "saved"

        self.assertCountEqual(self._race(mark, mark), ["saved", "该预约已签到，请勿重复办理。"])
        self.assertEqual(ShuttleCheckIn.objects.filter(booking=record).count(), 1)
        self.assertEqual(OperationLog.objects.filter(action="checkin", object_id=record.pk).count(), 1)

    def test_carpool_confirmation_competes_for_last_seat(self):
        student_role = self.second.groups.get(name=Role.STUDENT)
        third = get_user_model().objects.create_user(username="stage9_student")
        third.groups.add(student_role)
        departure = timezone.make_aware(datetime.combine(self.day, time(16)))
        trip = carpool.publish(
            self.first, origin="海淀", destination="丰台", departure_at=departure, capacity=1,
            cost_mode="negotiable", cost_note="合成并发测试", now=self.now,
        )
        application_a = carpool.apply(self.second, trip.pk, now=self.now)
        application_b = carpool.apply(third, trip.pk, now=self.now)

        def confirm(application):
            return carpool.review(self.first, application.pk, confirm=True, now=self.now).status

        self.assertCountEqual(self._race(lambda: confirm(application_a), lambda: confirm(application_b)),
                              [CarpoolApplication.Status.CONFIRMED, "余位不足，无法确认该申请。"])
        self.assertCountEqual(trip.applications.values_list("status", flat=True),
                              [CarpoolApplication.Status.CONFIRMED, CarpoolApplication.Status.PENDING])

    def test_vehicle_collision_keeps_only_one_assignment(self):
        first = self._departure(time(12), assigned=False)
        second = self._departure(time(12), assigned=False)

        def assign(trip):
            scheduling.assign_vehicle(self.operator, trip.pk, self.vehicle, now=self.now)
            return "assigned"

        results = self._race(lambda: assign(first), lambda: assign(second))
        self.assertEqual(results.count("assigned"), 1)
        self.assertIn("车辆", next(result for result in results if result != "assigned"))
        self.assertEqual(ShuttleTrip.objects.filter(pk__in=(first.pk, second.pk), vehicle=self.vehicle).count(), 1)
        self.assertEqual(OperationLog.objects.filter(action="assign_vehicle", object_id__in=(first.pk, second.pk)).count(), 1)

    def test_failed_audit_rolls_back_booking_and_retry_can_commit(self):
        trip = self._published_trip()
        with patch.object(booking.repositories, "log_shuttle_change", side_effect=IntegrityError("audit failure")):
            with self.assertRaises(IntegrityError):
                booking.reserve(self.first, trip.pk, now=self.now)
        self.assertFalse(trip.bookings.exists())
        record = booking.reserve(self.first, trip.pk, now=self.now)
        self.assertEqual(record.status, ShuttleBooking.Status.CONFIRMED)
        self.assertEqual(trip.bookings.count(), 1)

    def test_sqlite_lock_timeout_returns_retry_without_partial_booking(self):
        trip = self._published_trip()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.first)
        url = reverse("shuttle:book", args=[trip.pk])
        response = client.get(url)
        csrf = response.cookies["csrftoken"].value
        django_db = connections["default"]
        with closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with django_db.cursor() as cursor:
                old_timeout = cursor.execute("PRAGMA busy_timeout").fetchone()[0]
                cursor.execute("PRAGMA busy_timeout = 75")
            try:
                response = client.post(url, HTTP_X_CSRFTOKEN=csrf)
                self.assertContains(response, "请稍后重试")
                self.assertFalse(trip.bookings.exists())
            finally:
                blocker.rollback()
                with django_db.cursor() as cursor:
                    cursor.execute(f"PRAGMA busy_timeout = {old_timeout}")
        self.assertEqual(client.post(url, HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        self.assertEqual(trip.bookings.count(), 1)
