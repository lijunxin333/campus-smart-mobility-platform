# 文件用途：后台拼车处置回归测试
# 所属模块：学生拼车
# 架构层次：测试
# 主要职责：验证管理入口、CSRF、取消原因、操作权限和重复提交下的处置记录。

from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from tests.legacy_seed import seed_legacy_fixtures
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.shuttle.models import OperationLog

from . import services
from .models import CarpoolApplication, CarpoolTrip


class ModerationWiringTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        seed_legacy_fixtures(base_date=timezone.localdate(now), stdout=StringIO())
        users = get_user_model().objects
        cls.admin = users.get(username="demo_system_admin")
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.publisher = users.get(username="demo_student_a")
        cls.applicant = users.get(username="demo_student_b")
        cls.trip = services.publish(
            cls.publisher, origin="校门", destination="枢纽",
            departure_at=now + timedelta(hours=2), capacity=1,
            cost_mode=CarpoolTrip.CostMode.NEGOTIABLE, cost_note="线下协商", now=now,
        )
        cls.application = services.apply(cls.applicant, cls.trip.pk, now=now)

    def test_admin_entry_post_csrf_and_idempotent_cancellation(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        page = reverse("carpool:ops_trips")
        cancel = reverse("carpool:moderate_cancel", args=[self.trip.pk])
        self.assertContains(client.get(reverse("admin:index")), page)
        open_page = client.get(page)
        self.assertContains(open_page, cancel)
        self.assertContains(open_page, "待确认 1 · 已确认 0")
        self.assertEqual(client.get(cancel).status_code, 405)
        data = {"reason": "校方已核实该演示行程需下架"}
        self.assertEqual(client.post(cancel, data).status_code, 403)
        self.assertEqual(CarpoolTrip.objects.get(pk=self.trip.pk).status, CarpoolTrip.Status.OPEN)
        data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        cancelled_page = client.post(cancel, data, follow=True)
        self.assertContains(cancelled_page, data["reason"])
        self.assertContains(cancelled_page, "待确认 0 · 已确认 0")
        self.assertContains(cancelled_page, "收到 1")
        self.assertRedirects(client.post(cancel, data), page)
        self.trip.refresh_from_db()
        self.application.refresh_from_db()
        self.assertEqual(self.trip.status, CarpoolTrip.Status.CANCELLED)
        self.assertEqual(self.application.status, CarpoolApplication.Status.TRIP_CANCELLED)
        entry = OperationLog.objects.get(domain=OperationLog.Domain.CARPOOL, action="moderate_cancel")
        self.assertEqual((entry.actor, entry.object_id, entry.after["reason"]), (
            self.admin, self.trip.pk, data["reason"],
        ))

    def test_blank_reason_and_wrong_roles_have_no_side_effect(self):
        url = reverse("carpool:moderate_cancel", args=[self.trip.pk])
        self.client.force_login(self.admin)
        self.assertContains(self.client.post(url, {"reason": "  "}, follow=True), "请填写处置原因")
        for actor in (self.operator, self.publisher, self.applicant):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(reverse("carpool:ops_trips")).status_code, 403)
            self.assertEqual(self.client.post(url, {"reason": "伪造"}).status_code, 403)
        self.trip.refresh_from_db()
        self.application.refresh_from_db()
        self.assertEqual(self.trip.status, CarpoolTrip.Status.OPEN)
        self.assertEqual(self.application.status, CarpoolApplication.Status.PENDING)
        self.assertFalse(OperationLog.objects.filter(domain=OperationLog.Domain.CARPOOL).exists())
