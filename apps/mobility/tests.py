# 文件用途：首页与个人中心集成测试
# 所属模块：综合出行
# 架构层次：测试
# 主要职责：验证班车拼车联合查询、筛选条件传递、记录隔离和个人中心的角色限制。

from datetime import time, timedelta
from io import StringIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.carpool import services as carpool
from apps.carpool.models import CarpoolTrip
from apps.shuttle.models import ShuttleRoute, Vehicle
from apps.shuttle.services import booking, scheduling


class MobilityWiringTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.day = timezone.localdate(cls.now) + timedelta(days=1)
        seed_legacy_fixtures(base_date=timezone.localdate(cls.now), stdout=StringIO())
        users = get_user_model().objects
        cls.first = users.get(username="demo_student_a")
        cls.second = users.get(username="demo_student_b")
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        cls.route.kind = ShuttleRoute.Kind.HUB
        cls.route.save(update_fields=["kind"])
        draft = scheduling.create_temporary_trip(
            cls.operator, route=cls.route, operating_date=cls.day, departure_time=time(11),
            request_id=uuid4(), vehicle=Vehicle.objects.get(code="DEMO-VEHICLE"), capacity=1, now=cls.now,
        )
        cls.trip = scheduling.publish_trip(cls.operator, draft.pk, now=cls.now)
        cls.reservation = booking.reserve(cls.first, cls.trip.pk, now=cls.now)
        fields = {
            "origin": "海淀校区东门", "destination": "丰台校区南门",
            "departure_at": cls.trip.departure_at, "capacity": 2,
            "cost_mode": CarpoolTrip.CostMode.NEGOTIABLE, "cost_note": "线下协商",
        }
        cls.carpool = carpool.publish(cls.first, **fields)
        cls.private_name = "仅乙发布记录"
        cls.other_trip = carpool.publish(cls.second, **{**fields, "destination": cls.private_name})
        cls.request = carpool.apply(cls.second, cls.carpool.pk, now=cls.now)

    def test_home_connects_to_both_domains_and_keeps_filters(self):
        self.client.force_login(self.first)
        params = {"origin": "海淀", "destination": "丰台", "date": self.day.isoformat()}
        response = self.client.get(reverse("mobility:home"), params)
        self.assertEqual([trip.pk for trip in response.context["shuttle_trips"]], [self.trip.pk])
        self.assertEqual([trip.pk for trip in response.context["carpool_trips"]], [self.carpool.pk])
        search_query = response.context["search_query"]
        self.assertIn("date=" + self.day.isoformat(), search_query)
        self.assertContains(response, "近期预约")
        self.assertContains(response, "通勤时刻摘要")
        self.assertNotContains(response, "出行快捷入口")
        self.assertNotContains(response, reverse("shuttle:ops_timetable"))
        self.assertContains(response, f'href="{reverse("accounts:student")}?section=bookings#shuttle-records"')
        self.assertContains(response, "近期出行")
        self.assertContains(response, "乘车提醒")
        self.assertContains(response, self.carpool.destination)
        self.assertContains(response, reverse("shuttle:trip_detail", args=[self.trip.pk]))
        self.assertNotContains(response, 'id="travel-search"')
        self.assertNotContains(response, 'name="origin"')
        self.assertNotContains(response, "查看符合条件的接驳")
        self.assertNotContains(response, "查看符合条件的拼车")
        for page in ("shuttle:timetable", "shuttle:trip_list", "carpool:trip_list"):
            url = reverse(page)
            self.assertContains(response, f'href="{url}"')
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse("carpool:trip_list"), params), self.carpool.destination)
        self.assertNotContains(self.client.get(reverse("mobility:home")), 'id="travel-search"')
        reversed_params = {**params, "origin": "丰台", "destination": "海淀"}
        self.assertFalse(self.client.get(reverse("shuttle:trip_list"), reversed_params).context["trips"])
        self.assertContains(
            self.client.get(reverse("shuttle:trip_detail", args=[self.trip.pk])),
            "查看同方向拼车",
        )

    def test_my_records_are_private_and_filters_preserve_role_state(self):
        url = reverse("accounts:student")
        self.client.force_login(self.first)
        response = self.client.get(url, {"date": self.day.isoformat()})
        self.assertContains(response, self.carpool.destination)
        self.assertNotContains(response, self.private_name)
        self.assertContains(response, reverse("shuttle:booking_detail", args=[self.reservation.pk]))
        self.assertNotContains(response, "预约凭证")
        self.client.force_login(self.second)
        response = self.client.get(url, {"status": "pending"})
        self.assertContains(response, "待确认")
        self.assertContains(response, self.carpool.destination)
        self.assertNotContains(response, reverse("shuttle:booking_detail", args=[self.reservation.pk]))
        self.assertNotContains(response, self.private_name)
        self.assertEqual(self.client.get(reverse("shuttle:booking_detail", args=[self.reservation.pk])).status_code, 404)

    def test_anonymous_no_records_and_non_student_lacks_student_history(self):
        response = self.client.get(reverse("mobility:home"))
        self.assertNotContains(response, self.carpool.destination)
        self.assertNotContains(response, 'id="travel-search"')
        self.assertContains(response, "校园智慧通勤与共享出行管理平台")
        self.assertContains(response, "登录后查询出行")
        self.assertContains(response, 'aria-label="服务说明"')
        self.assertRedirects(self.client.get(reverse("accounts:student")), "/login/?next=/me/")
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("accounts:student")).status_code, 403)
