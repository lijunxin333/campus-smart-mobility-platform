# 文件用途：周期排班与班次回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：验证无写入预览、假日规则、临时班次防重、车辆冲突及已发布班次快照保护。

from datetime import date, datetime, time, timedelta
from io import StringIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse

from .models import OperationLog, ScheduleException, SchedulePlan, ShuttleRoute, ShuttleTrip
from .services import scheduling


class SchedulingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = date(2026, 11, 24)
        cls.now = datetime.combine(cls.day, time(6), tzinfo=ZoneInfo("Asia/Shanghai"))
        seed_legacy_fixtures(base_date=cls.day, stdout=StringIO())
        cls.actor = get_user_model().objects.get(username="demo_shuttle_admin")
        cls.plan = SchedulePlan.objects.select_related("default_vehicle").get(code="DEMO-HD-FT-PLAN")
        ShuttleRoute.objects.filter(pk=cls.plan.route_id).update(kind=ShuttleRoute.Kind.HUB)
        cls.hub = ShuttleRoute.objects.get(code="DEMO-HOLIDAY")
        ShuttleRoute.objects.filter(pk=cls.hub.pk).update(kind=ShuttleRoute.Kind.HUB)
        cls.hub.refresh_from_db()

    def test_preview_uses_30_days_without_writing_and_generation_is_idempotent(self):
        preview = scheduling.generate_trips(start=self.day, dry_run=True, now=self.now)
        self.assertEqual(max(item["date"] for item in preview), self.day + timedelta(days=29))
        self.assertFalse(ShuttleTrip.objects.exists())
        self.assertEqual(scheduling.generate_trips(start=self.day, now=self.now), preview)
        count = sum(row["status"] in ("created", "needs_attention") for row in preview)
        self.assertEqual(ShuttleTrip.objects.count(), count)
        scheduling.generate_trips(start=self.day, now=self.now)
        self.assertEqual(ShuttleTrip.objects.count(), count)

    def test_global_holiday_skip_and_weekend_plan_override(self):
        saturday = self.day + timedelta(days=4)
        for day in (self.day, saturday):
            ScheduleException.objects.create(
                operating_date=day, scope=ScheduleException.Scope.CAMPUS_WIDE,
                action=ScheduleException.Action.SUSPEND, reason="校历停运", updated_by=self.actor,
            )
        ScheduleException.objects.create(
            operating_date=saturday, scope=ScheduleException.Scope.PLAN, plan=self.plan,
            action=ScheduleException.Action.OPERATE, departure_time_override=time(10),
            fare_override_cents=0, reason="周末补班", updated_by=self.actor,
        )
        scheduling.generate_trips(start=self.day, days=5, now=self.now)
        self.assertFalse(ShuttleTrip.objects.filter(operating_date=self.day).exists())
        weekend = ShuttleTrip.objects.get(operating_date=saturday)
        self.assertEqual(weekend.plan_id, self.plan.pk)
        self.assertEqual(weekend.departure_at.astimezone(self.now.tzinfo).time(), time(10))
        self.assertEqual(weekend.fare_cents, 300)
        self.assertEqual(weekend.fare_source, ShuttleTrip.FareSource.ROUTE)

    def test_generated_hub_drafts_do_not_assign_plan_default_vehicles(self):
        ShuttleRoute.objects.filter(code="DEMO-PRACTICE").update(kind=ShuttleRoute.Kind.HUB)
        scheduling.generate_trips(start=self.day, days=1, now=self.now)
        first = ShuttleTrip.objects.get(plan=self.plan)
        other = ShuttleTrip.objects.exclude(plan=self.plan).get(plan__code="DEMO-PRACTICE-PLAN")
        self.assertIsNone(first.vehicle_id)
        self.assertIsNone(other.vehicle_id)
        self.assertEqual(scheduling.publish_trip(self.actor, other.pk, now=self.now).capacity, 50)

    def test_temporary_requests_are_idempotent_and_vehicle_overlap_uses_full_times(self):
        args = {
            "route": self.hub, "operating_date": self.day, "departure_time": time(23, 30),
            "request_id": uuid4(), "vehicle": self.plan.default_vehicle, "now": self.now,
        }
        trip = scheduling.create_temporary_trip(self.actor, **args)
        self.assertEqual(scheduling.create_temporary_trip(self.actor, **args).pk, trip.pk)
        self.assertEqual(trip.trip_stops.count(), 2)
        with self.assertRaisesMessage(ValidationError, "时段冲突"):
            scheduling.create_temporary_trip(self.actor, **{
                **args, "request_id": uuid4(), "operating_date": self.day + timedelta(days=1),
                "departure_time": time(0, 30),
            })
        adjacent = scheduling.create_temporary_trip(self.actor, **{
            **args, "request_id": uuid4(), "operating_date": self.day + timedelta(days=1),
            "departure_time": time(0, 40),
        })
        self.assertIsNotNone(adjacent.vehicle_id)

    def test_published_snapshot_is_protected_and_cancelled_plan_day_stays_unique(self):
        scheduling.generate_trips(start=self.day, days=1, now=self.now)
        trip = ShuttleTrip.objects.get(plan=self.plan)
        scheduling.publish_trip(self.actor, trip.pk, now=self.now)
        SchedulePlan.objects.filter(pk=self.plan.pk).update(departure_time=time(9), revision=2)
        self.plan.route.fare_rules.update(amount_cents=800)
        rows = scheduling.generate_trips(start=self.day, days=1, now=self.now)
        self.assertIn("protected", [row["status"] for row in rows])
        with self.assertRaisesMessage(ValidationError, "无预约的周期班次草稿"):
            scheduling.refresh_draft(self.actor, trip.pk, now=self.now)
        trip.refresh_from_db()
        self.assertEqual((trip.fare_cents, trip.plan_revision), (300, 1))
        self.assertEqual(trip.departure_at.astimezone(self.now.tzinfo).time(), time(8))
        scheduling.close_trip(self.actor, trip.pk, cancel=True, now=self.now)
        scheduling.generate_trips(start=self.day, days=1, now=self.now)
        self.assertEqual(ShuttleTrip.objects.filter(plan=self.plan).count(), 1)
        self.assertTrue(OperationLog.objects.filter(object_id=trip.pk, action="cancel_trip").exists())

    def test_operator_can_preview_and_post_generation(self):
        from unittest.mock import patch

        self.client.force_login(self.actor)
        with patch("apps.shuttle.services.scheduling.timezone.now", return_value=self.now):
            form = {"start": self.day, "days": 1}
            response = self.client.get(reverse("shuttle:preview"), form)
            self.assertContains(response, "确认生成")
            self.assertFalse(ShuttleTrip.objects.exists())
            self.assertEqual(self.client.get(reverse("shuttle:generate"), form).status_code, 405)
            self.assertRedirects(self.client.post(reverse("shuttle:generate"), form), reverse("shuttle:ops_trips"))
        self.assertTrue(ShuttleTrip.objects.filter(plan=self.plan).exists())
