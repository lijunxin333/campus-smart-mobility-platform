# 文件用途：接驳现场二维码与多角色权限回归
# 所属模块：班车管理
# 架构层次：测试

from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command

from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import ShuttleCheckIn
from .services import booking, checkin, scheduling
from .services.course_demo import prepare_hub_demo


class OnsiteCheckInTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.localtime().replace(hour=8, minute=0, second=0, microsecond=0)
        cls.day = cls.now.date()
        seed_legacy_fixtures(base_date=cls.day, stdout=StringIO())
        users = get_user_model().objects
        cls.admin = users.get(username="demo_shuttle_admin")
        cls.driver = users.get(username="demo_driver")
        cls.student_a = users.get(username="demo_student_a")
        cls.student_b = users.get(username="demo_student_b")
        with patch("apps.shuttle.services.scheduling.timezone.now", return_value=cls.now):
            call_command("replace_campus_timetable", "--apply", days=1, stdout=StringIO())
        cls.trip = prepare_hub_demo(cls.admin, minutes=20, now=cls.now, attendance=True)

    def link(self, name):
        return reverse(f"shuttle:{name}", args=[self.trip.pk])

    @patch("apps.shuttle.checkin_views.timezone.now")
    def test_admin_issues_qr_driver_is_denied_and_two_students_self_check_in(self, current_time):
        current_time.return_value = self.now
        self.assertEqual(self.trip.capacity, 50)
        self.assertEqual(self.trip.display_code, f"T-{self.trip.pk:06d}")
        self.assertEqual(len(self.trip.code), 34)
        records = [booking.reserve(student, self.trip.pk, now=self.now)
                   for student in (self.student_a, self.student_b)]
        self.client.force_login(self.driver)
        self.assertEqual(self.client.get(reverse("accounts:driver")).status_code, 410)
        self.assertEqual(self.client.post(f"/driver/trips/{self.trip.pk}/arrive/").status_code, 404)
        self.assertEqual(self.client.post(self.link("issue_onsite_code")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(self.link("issue_onsite_code")), self.link("checkin_trip"))
        admin_page = self.client.get(self.link("checkin_trip"))
        self.assertContains(admin_page, "data:image/svg+xml;base64,")
        qr_link = admin_page.context["scan_url"]
        code = admin_page.context["trip"].onsite_checkin_code
        self.assertIn(code, qr_link)
        self.assertEqual(self.client.post(self.link("onsite_checkin"), {"code": code}).status_code, 403)
        self.assertEqual(self.client.post(self.link("checkin_trip"), {"code": code}).status_code, 405)
        self.client.force_login(self.driver)
        roster = self.client.get(self.link("checkin_trip"))
        self.assertEqual(roster.status_code, 403)
        self.assertEqual(self.client.post(self.link("onsite_checkin"), {"code": code}).status_code, 403)
        self.client.logout()
        login_response = self.client.get(qr_link)
        self.assertEqual(login_response.status_code, 302)
        self.assertIn("next=", login_response["Location"])
        for rec in records:
            self.client.force_login(rec.student)
            scanned = self.client.get(qr_link)
            self.assertEqual(scanned.context["form"]["code"].value(), code)
            detail = reverse("shuttle:booking_detail", args=[rec.pk])
            self.assertRedirects(self.client.post(self.link("onsite_checkin"), {"code": code}), detail)
            self.assertContains(self.client.get(detail), "已签到")
            self.assertContains(self.client.post(self.link("onsite_checkin"), {"code": code}),
                                "请勿重复", status_code=409)
        self.assertEqual(ShuttleCheckIn.objects.filter(
            booking__trip=self.trip, verification_method=ShuttleCheckIn.Method.SELF_SCAN,
        ).count(), 2)
        self.client.force_login(self.admin)
        page = self.client.get(self.link("checkin_trip"))
        self.assertContains(page, "确认 2 人 · 已签到 2 人 · 待签到 0 人 · 签到率 100%")
        self.assertContains(page, "学生现场自主签到", count=2)
        dashboard = self.client.get(reverse("accounts:operations"), {"date": self.day.isoformat(), "route": self.trip.route_id})
        self.assertEqual(dashboard.context["summary"]["attendance"]["boarded"], 2)

    def test_rotated_wrong_trip_and_missing_or_cancelled_reservation_rejected(self):
        old = checkin.issue_onsite_code(self.admin, self.trip.pk, now=self.now).onsite_checkin_code
        code = checkin.issue_onsite_code(self.admin, self.trip.pk, rotate=True, now=self.now).onsite_checkin_code
        self.assertNotEqual(old, code)
        rec = booking.reserve(self.student_a, self.trip.pk, now=self.now)
        other = scheduling.create_temporary_trip(
            self.admin, route=self.trip.route, operating_date=self.day,
            departure_time=(self.now+timedelta(hours=2)).time(), request_id=uuid4(),
            capacity=2, now=self.now,
        )
        scheduling.publish_trip(self.admin, other.pk, now=self.now)
        booking.reserve(self.student_b, other.pk, now=self.now)
        with self.assertRaisesMessage(ValidationError, "不匹配"):
            checkin.self_check_in(self.student_a, self.trip.pk, code=old, now=self.now)
        with self.assertRaisesMessage(ValidationError, "没有该班次"):
            checkin.self_check_in(self.student_b, self.trip.pk, code=code, now=self.now)
        booking.cancel(self.student_a, rec.pk, now=self.now)
        with self.assertRaisesMessage(ValidationError, "没有该班次"):
            checkin.self_check_in(self.student_a, self.trip.pk, code=code, now=self.now)
        self.assertFalse(ShuttleCheckIn.objects.exists())

    def test_time_window_and_cancelled_trip(self):
        booking.reserve(self.student_a, self.trip.pk, now=self.now)
        code = checkin.issue_onsite_code(self.admin, self.trip.pk, now=self.now).onsite_checkin_code
        for when in (self.now-timedelta(minutes=11), self.trip.departure_at):
            with self.assertRaisesMessage(ValidationError, "30 分钟"):
                checkin.self_check_in(self.student_a, self.trip.pk, code=code, now=when)
        scheduling.close_trip(self.admin, self.trip.pk, cancel=True, now=self.now)
        with self.assertRaises(ValidationError):
            checkin.self_check_in(self.student_a, self.trip.pk, code=code, now=self.now)
