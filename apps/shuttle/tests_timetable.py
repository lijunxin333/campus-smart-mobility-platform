# 文件用途：新校园时刻表和旧演示排班替换回归测试
# 所属模块：班车运营
# 架构层次：测试
# 主要职责：验证配置数量、免预约入口、日期例外、取价快照及清理边界。

from datetime import datetime, time, timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import FareRule, ScheduleException, SchedulePlan, ShuttleBooking, ShuttleCheckIn, ShuttleRoute, ShuttleTrip, Vehicle
from .services import booking, checkin, scheduling
from .services.course_demo import configure_course_schedule, prepare_hub_demo
from .services.timetable import LEGACY_PLAN_CODES, PREFIX, preview_replacement, replace_timetable


class CampusTimetableTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate() + timedelta(days=7 - timezone.localdate().weekday())
        cls.now = timezone.make_aware(datetime.combine(cls.day, time(0)))
        seed_legacy_fixtures(base_date=cls.day, stdout=StringIO())
        users = get_user_model().objects
        cls.actor = users.get(username="demo_shuttle_admin")
        cls.student = users.get(username="demo_student_a")

    def install(self, days=7):
        with patch("apps.shuttle.services.scheduling.timezone.now", return_value=self.now):
            return replace_timetable(self.actor, first_day=self.day, days=days, created_on=self.day)

    def historic_display_trip(self, plan, *, scheduled=True):
        trip, stops = scheduling._draft(plan.route, self.day, plan.departure_time, 48)
        trip.code = "historical-" + uuid4().hex[:15]
        trip.fare_cents = 200
        trip.fare_source = "route"
        trip.status = ShuttleTrip.Status.PUBLISHED
        if scheduled:
            trip.source, trip.plan, trip.plan_revision = ShuttleTrip.Source.SCHEDULED, plan, plan.revision
        else:
            trip.source, trip.temporary_request_id = ShuttleTrip.Source.TEMPORARY, uuid4()
        trip.save()
        scheduling._store_stops(trip, stops)
        return trip

    def test_preview_replace_and_rerun_preserve_users_vehicle_and_historical_trips(self):
        legacy = SchedulePlan.objects.get(code="DEMO-HD-FT-PLAN")
        old = self.historic_display_trip(legacy)
        self.assertEqual(preview_replacement()["日期班次"], 1)
        account_ids = list(get_user_model().objects.values_list("pk", flat=True))
        vehicle = Vehicle.objects.get(code="DEMO-VEHICLE")
        self.install()
        old.refresh_from_db()
        self.assertEqual(old.fare_cents, 200)
        self.assertFalse(SchedulePlan.objects.filter(code__in=LEGACY_PLAN_CODES, is_active=True).exists())
        self.assertEqual(SchedulePlan.objects.filter(is_active=True, weekday_mask=31).count(), 29)
        self.assertEqual(SchedulePlan.objects.filter(is_active=True, weekday_mask=96).count(), 27)
        self.assertEqual(ShuttleTrip.objects.exclude(route__kind="hub").count(), 1)
        self.assertEqual(ShuttleTrip.objects.filter(route__kind="hub").count(), 36)
        self.assertEqual(list(get_user_model().objects.values_list("pk", flat=True)), account_ids)
        self.assertTrue(Vehicle.objects.filter(pk=vehicle.pk).exists())
        self.install()
        seed_legacy_fixtures(base_date=self.day, stdout=StringIO())
        self.assertEqual(SchedulePlan.objects.filter(is_active=True).count(), 56)
        self.assertEqual(ShuttleTrip.objects.count(), 37)

    def test_display_archive_is_not_bookable_and_hub_draft_is_not_listed(self):
        self.install()
        plan = SchedulePlan.objects.filter(route__kind="commuter", is_active=True).first()
        legacy = self.historic_display_trip(plan)
        self.client.force_login(self.student)
        self.assertRedirects(self.client.get(reverse("shuttle:trip_detail", args=[legacy.pk])),
                             reverse("shuttle:timetable") + "?kind=commuter")
        self.assertEqual(self.client.post(reverse("shuttle:book", args=[legacy.pk])).status_code, 404)
        self.assertFalse(ShuttleBooking.objects.exists())
        with self.assertRaisesMessage(ValidationError, "免预约"):
            booking.reserve(self.student, legacy.pk, now=self.now)
        hub = ShuttleTrip.objects.filter(route__code="CAMPUS-TT-FT-WKS").first()
        self.assertEqual(self.client.get(reverse("shuttle:trip_detail", args=[hub.pk])).status_code, 404)
        self.client.force_login(self.actor)
        self.assertEqual(self.client.get(reverse("shuttle:checkin_trip", args=[legacy.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("shuttle:trip_action", args=[legacy.pk, "cancel"])).status_code, 404)

    def test_publish_checklist_reports_missing_address_and_capacity_but_not_resources(self):
        self.install()
        trip = ShuttleTrip.objects.filter(route__code="CAMPUS-TT-FT-WKS").first()
        trip.trip_stops.filter(is_booking_boarding_stop=True).update(address_hint_snapshot="")
        ShuttleTrip.objects.filter(pk=trip.pk).update(capacity=None)
        self.client.force_login(self.actor)
        with patch("apps.shuttle.ops_views.timezone.now", return_value=self.now):
            response = self.client.get(reverse("shuttle:ops_trip_detail", args=[trip.pk]))
        for label in ("发布资料检查", "缺少有效上下车站", "预约容量必须介于"):
            self.assertContains(response, label)
        self.assertNotContains(response, "分配车辆")
        with self.assertRaisesMessage(ValidationError, "具体上车位置"):
            scheduling.publish_trip(self.actor, trip.pk, now=self.now)

    def test_configure_and_publish_reverts_when_publication_fails(self):
        self.install()
        trip = ShuttleTrip.objects.filter(route__code="CAMPUS-TT-FT-WKS").first()
        self.client.force_login(self.actor)
        url = reverse("shuttle:trip_action", args=[trip.pk, "configure-publish"])
        with patch("apps.shuttle.ops_views.timezone.now", return_value=self.now):
            ShuttleTrip.objects.filter(pk=trip.pk).update(fare_cents=None, fare_source="")
            self.client.post(url, {"capacity": 40, "boarding_address": "测试上车点", "plate": ""})
            trip.refresh_from_db()
            self.assertEqual((trip.status, trip.capacity), ("draft", 50))
            self.assertNotEqual(trip.trip_stops.get(is_booking_boarding_stop=True).address_hint_snapshot, "测试上车点")
            ShuttleTrip.objects.filter(pk=trip.pk).update(fare_cents=800, fare_source="route")
            self.client.post(url, {"capacity": 40, "boarding_address": "测试上车点", "plate": ""})
        trip.refresh_from_db()
        self.assertEqual((trip.status, trip.capacity, trip.vehicle_id, trip.driver_id, trip.fare_cents),
                         ("published", 40, None, None, 800))

    def test_marked_holiday_uses_weekend_patterns_but_does_not_rewrite_other_days(self):
        holiday = self.day + timedelta(days=1)
        ScheduleException.objects.create(
            operating_date=holiday, scope=ScheduleException.Scope.CAMPUS_WIDE,
            action=ScheduleException.Action.WEEKEND, updated_by=self.actor, reason="假日",
        )
        self.install(days=3)
        self.assertEqual(ShuttleTrip.objects.filter(operating_date=self.day).count(), 0)
        self.assertEqual(ShuttleTrip.objects.filter(operating_date=holiday).count(), 18)
        self.assertEqual(ShuttleTrip.objects.filter(operating_date=self.day + timedelta(days=2)).count(), 0)
        self.assertFalse(ShuttleTrip.objects.exclude(route__kind="hub").exists())

    def test_creation_date_fare_and_existing_draft_snapshot(self):
        self.install()
        route = ShuttleRoute.objects.get(code="CAMPUS-TT-FT-WKS")
        old = ShuttleTrip.objects.filter(route=route).first()
        FareRule.objects.filter(route=route).update(effective_until=self.day + timedelta(days=2))
        FareRule.objects.create(route=route, amount_cents=300, effective_from=self.day + timedelta(days=2),
                                updated_by=self.actor)
        old_now = self.now + timedelta(days=1)
        scheduling.generate_trips(start=self.day + timedelta(days=12), days=1, now=old_now)
        old_future = ShuttleTrip.objects.filter(route=route, operating_date=self.day + timedelta(days=12)).first()
        self.assertEqual(old_future.fare_cents, 800)
        new_now = self.now + timedelta(days=2)
        scheduling.generate_trips(start=self.day + timedelta(days=13), days=1, now=new_now)
        new_future = ShuttleTrip.objects.filter(route=route, operating_date=self.day + timedelta(days=13)).first()
        self.assertEqual(new_future.fare_cents, 300)
        scheduling.refresh_draft(self.actor, old_future.pk, now=new_now)
        old_future.refresh_from_db()
        self.assertEqual((old.fare_cents, old_future.fare_cents), (800, 800))

    def test_confirmed_bookable_route_preserves_reservation_and_checkin_workflow(self):
        self.install()
        trip = ShuttleTrip.objects.filter(route__code="CAMPUS-TT-FT-WKS").first()
        route = trip.route
        # 合成的行程时间和车辆仅用于隔离测试库。
        route.route_stops.filter(sequence=2).update(arrival_offset_minutes=25)
        route.timings_confirmed = True
        route.save(update_fields=["timings_confirmed"])
        trip.plan.default_vehicle = Vehicle.objects.get(code="DEMO-VEHICLE")
        trip.plan.save(update_fields=["default_vehicle"])
        scheduling.refresh_draft(self.actor, trip.pk, now=self.now)
        trip = scheduling.publish_trip(self.actor, trip.pk, now=self.now)
        reservation = booking.reserve(self.student, trip.pk, now=trip.departure_at - timedelta(hours=1))
        self.assertEqual(reservation.fare_snapshot_cents, 800)
        site = checkin.issue_onsite_code(self.actor, trip.pk, now=self.now)
        record = checkin.self_check_in(self.student, trip.pk, code=site.onsite_checkin_code,
                                       now=trip.departure_at - timedelta(minutes=10))
        self.assertEqual(record.booking_id, reservation.pk)

    def test_replacement_refuses_unclassified_record_in_legacy_route(self):
        plan = SchedulePlan.objects.get(code="DEMO-HD-FT-PLAN")
        trip = self.historic_display_trip(plan, scheduled=False)
        with self.assertRaisesMessage(ValidationError, "非预期"):
            self.install()
        self.assertTrue(ShuttleTrip.objects.filter(pk=trip.pk).exists())
        self.assertEqual(SchedulePlan.objects.count(), 3)
        self.assertFalse(SchedulePlan.objects.filter(code__startswith=PREFIX).exists())

    def test_course_configuration_changes_only_practice_plan_not_archived_trips(self):
        self.install()
        plan = SchedulePlan.objects.filter(route__kind="practice", route__is_active=True).first()
        trip = self.historic_display_trip(plan)
        end = self.day + timedelta(days=10)
        existing_trips = ShuttleTrip.objects.count()
        configure_course_schedule(self.actor, practice_until=end, now=self.now)
        plan.refresh_from_db()
        trip.refresh_from_db()
        self.assertEqual((trip.status, trip.timetable_only, trip.fare_cents), ("published", True, 200))
        self.assertEqual(plan.effective_until, end)
        self.assertEqual(ShuttleTrip.objects.count(), existing_trips)

    def test_expired_course_demo_is_preserved_when_preparing_another(self):
        self.install()
        old = prepare_hub_demo(self.actor, minutes=20, now=self.now, attendance=True)
        later = self.now + timedelta(hours=2)
        fresh = prepare_hub_demo(self.actor, minutes=20, now=later, attendance=True)
        self.assertNotEqual(old.pk, fresh.pk)
        self.assertEqual(fresh.capacity, 50)
        self.assertEqual(prepare_hub_demo(self.actor, minutes=20, now=later, attendance=True).pk, fresh.pk)
        old.refresh_from_db()
        self.assertLess(old.departure_at, later)
        self.assertFalse(booking.booking_is_open(old, later))
        self.assertEqual(old.capacity, 50)

    def test_hub_demo_enforces_fifty_and_waitlist_then_only_redeems_once(self):
        self.install()
        trip = prepare_hub_demo(self.actor, minutes=20, now=self.now, attendance=True)
        self.assertEqual(prepare_hub_demo(self.actor, minutes=20, now=self.now, attendance=True).pk, trip.pk)
        self.assertEqual((trip.capacity, trip.vehicle_id, trip.driver_id), (50, None, None))
        with self.assertRaisesMessage(ValidationError, "1 和 50"):
            scheduling.create_temporary_trip(
                self.actor, route=trip.route, operating_date=self.day, departure_time=time(12),
                request_id=uuid4(), capacity=51, now=self.now,
            )
        User = get_user_model()
        passengers = User.objects.bulk_create([User(username=f"capacity-test-{i}") for i in range(51)])
        group = Group.objects.get(name="student")
        User.groups.through.objects.bulk_create([
            User.groups.through(user=user, group=group) for user in passengers
        ])
        records = [booking.reserve(user, trip.pk, now=self.now) for user in passengers]
        self.assertEqual(trip.bookings.filter(status="confirmed").count(), 50)
        waiting = records[-1]
        self.assertEqual(waiting.status, "waitlisted")
        self.assertIsNone(waiting.checkin_code)
        booking.cancel(passengers[0], records[0].pk, now=self.now)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "confirmed")
        site = checkin.issue_onsite_code(self.actor, trip.pk, now=self.now)
        self.assertEqual(checkin.self_check_in(passengers[-1], trip.pk, code=site.onsite_checkin_code,
                                               now=self.now).booking_id, waiting.pk)
        with self.assertRaisesMessage(ValidationError, "已签到"):
            checkin.self_check_in(passengers[-1], trip.pk, code=site.onsite_checkin_code, now=self.now)
        with self.assertRaisesMessage(ValidationError, "1 和 12"):
            scheduling.assign_vehicle(self.actor, trip.pk, Vehicle.objects.get(code="DEMO-VEHICLE"),
                                      capacity=13, now=self.now)
