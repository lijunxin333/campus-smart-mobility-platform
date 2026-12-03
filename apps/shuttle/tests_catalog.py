# 文件用途：班车档案后台回归测试
# 所属模块：班车管理
# 架构层次：测试
# 主要职责：验证运营角色访问、票价有效期、周期计划表单和线路上下车站的校验。

from datetime import date

from django.contrib.auth import get_user_model
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse

from .models import FareRule, SchedulePlan, ShuttleRoute


class CatalogOperationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_legacy_fixtures(base_date=date(2026, 11, 24), verbosity=0)
        users = get_user_model().objects
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.student = users.get(username="demo_student_a")
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")

    def test_operator_can_edit_catalog_and_student_cannot(self):
        url = reverse("shuttle_catalog:shuttle_vehicle_changelist")
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_price_form_rejects_overlap_and_allows_back_to_back_prices(self):
        self.client.force_login(self.operator)
        url = reverse("shuttle_catalog:shuttle_farerule_add")
        data = {
            "route": self.route.pk, "amount_cents": 450,
            "effective_from": "2026-12-01", "effective_until": "", "_save": "1",
        }
        response = self.client.post(url, data)
        self.assertContains(response, "票价有效期不能重叠")
        self.assertEqual(self.route.fare_rules.count(), 1)
        old_fare = self.route.fare_rules.get()
        response = self.client.post(
            reverse("shuttle_catalog:shuttle_farerule_change", args=[old_fare.pk]),
            {"effective_until": "2026-12-01", "_save": "1"},
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(FareRule.objects.filter(route=self.route, amount_cents=450).exists())

    def test_operator_creates_a_workday_plan_with_weekday_checkboxes(self):
        self.client.force_login(self.operator)
        url = reverse("shuttle_catalog:shuttle_scheduleplan_add")
        response = self.client.post(url, {
            "code": "TEST-PLAN", "name": "验收通勤班次", "route": self.route.pk,
            "weekdays": ["0", "1", "2", "3", "4"], "is_active": "on",
            "departure_time": "09:30:00", "effective_from": "2026-11-24",
            "booking_lead_hours": 48, "_save": "1",
        })
        self.assertEqual(response.status_code, 302, response.context and response.context["adminform"].form.errors)
        self.assertEqual(SchedulePlan.objects.get(code="TEST-PLAN").weekday_mask, 0b0011111)

    def test_route_admin_checks_boarding_and_alighting_on_create(self):
        self.client.force_login(self.operator)
        old_stops = list(self.route.route_stops.all())
        url = reverse("shuttle_catalog:shuttle_shuttleroute_add")
        data = {
            "code": "TEST-ROUTE", "name": "测试线路", "kind": self.route.kind,
            "origin_campus": self.route.origin_campus_id, "destination_campus": self.route.destination_campus_id,
            "boarding_sequence": 1, "alighting_sequence": 2, "is_active": "on",
            "route_stops-TOTAL_FORMS": 2, "route_stops-INITIAL_FORMS": 0, "_save": "1",
            "route_stops-0-stop": old_stops[0].stop_id, "route_stops-0-sequence": 1,
            "route_stops-0-arrival_offset_minutes": 0, "route_stops-0-dwell_minutes": 0,
            "route_stops-1-stop": old_stops[1].stop_id, "route_stops-1-sequence": 2,
            "route_stops-1-arrival_offset_minutes": 45, "route_stops-1-dwell_minutes": 0,
            "route_stops-1-allows_alighting": "on",
        }
        self.assertContains(self.client.post(url, data), "请指定允许上车的站点")
        data["route_stops-0-allows_boarding"] = "on"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ShuttleRoute.objects.get(code="TEST-ROUTE").route_stops.count(), 2)
