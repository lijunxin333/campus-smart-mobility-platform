"""周时刻、无车发布和官方图片的回归测试。"""

from datetime import timedelta
from io import BytesIO, StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .forms import MAX_TIMETABLE_IMAGE_BYTES
from .models import SchedulePlan, ShuttleRoute, ShuttleTrip
from .services import booking


class WeeklyScheduleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.localtime().replace(hour=8, minute=0, second=0, microsecond=0)
        cls.day = cls.now.date()
        call_command("seed_demo", "--accounts-only", base_date=cls.day, stdout=StringIO())
        with patch("apps.shuttle.services.scheduling.timezone.now", return_value=cls.now):
            call_command("replace_campus_timetable", "--apply", days=1, stdout=StringIO())
        users = get_user_model().objects
        cls.student = users.get(username="demo_student_a")
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.route = ShuttleRoute.objects.get(code="DEMO-HD-FT")

    def image(self, color="white"):
        output = BytesIO()
        Image.new("RGB", (40, 25), color).save(output, format="PNG")
        return SimpleUploadedFile("schedule.png", output.getvalue(), content_type="image/png")

    def test_weekly_renders_38_rows_and_admin_updates_the_same_plan(self):
        self.client.force_login(self.student)
        url = reverse("shuttle:timetable")
        page = self.client.get(url)
        self.assertContains(page, "data-plan=", count=38)
        self.assertContains(page, "工作日")
        self.assertContains(page, "休息日")
        self.assertContains(page, "¥10.00")
        self.assertContains(page, "¥2.00")
        self.assertNotContains(page, "前往预约")
        self.assertFalse(ShuttleTrip.objects.exclude(route__kind="hub").exists())
        plan = self.route.schedule_plans.filter(weekday_mask=31).order_by("departure_time").first()
        self.client.force_login(self.operator)
        change = reverse("shuttle_catalog:shuttle_scheduleplan_change", args=[plan.pk])
        result = self.client.post(change, {
            "code": plan.code, "name": plan.name, "route": self.route.pk, "audience": plan.audience,
            "weekdays": [0, 1, 2, 3, 4], "departure_time": "06:38",
            "effective_from": plan.effective_from.isoformat(), "booking_lead_hours": 48,
            "is_active": "on", "_save": "save",
        })
        self.assertEqual(result.status_code, 302, getattr(result, "context", None))
        self.client.force_login(self.student)
        self.assertContains(self.client.get(url), "06:38")
        self.assertFalse(ShuttleTrip.objects.exclude(route__kind="hub").exists())

    def test_timetable_navigation_marks_the_right_page_and_uses_existing_admin_links(self):
        timetable = reverse("shuttle:ops_timetable")
        image_upload = reverse("shuttle:timetable_image_upload", args=[self.route.pk])
        route_edit = reverse("shuttle_catalog:shuttle_shuttleroute_change", args=[self.route.pk])
        self.client.force_login(self.student)
        for page in (timetable, image_upload, route_edit):
            self.assertEqual(self.client.get(page).status_code, 403)
        self.client.force_login(self.operator)
        dashboard = self.client.get(reverse("accounts:operations"))
        for target in (timetable, reverse("shuttle:ops_trips"), reverse("shuttle_catalog:index"),
                       reverse("shuttle_catalog:shuttle_scheduleplan_changelist"),
                       reverse("shuttle_catalog:shuttle_scheduleexception_changelist")):
            self.assertContains(dashboard, f'href="{target}"', count=1)
        for page in (timetable, image_upload):
            response = self.client.get(page)
            self.assertContains(response, f'href="{timetable}" aria-current="page"', count=1)
            self.assertNotContains(response, f'href="{reverse("shuttle:ops_trips")}" aria-current="page"')
        self.assertContains(self.client.get(timetable), f'href="{route_edit}"')
        self.assertContains(self.client.get(route_edit), f'href="{timetable}"')

    def test_publish_from_operator_form_without_driver_or_vehicle(self):
        self.client.force_login(self.operator)
        route = ShuttleRoute.objects.get(code="CAMPUS-TT-LBF-FT")
        departure = self.now + timedelta(minutes=20)
        with patch("apps.shuttle.ops_views.timezone.now", return_value=self.now):
            url = reverse("shuttle:new_trip")
            initial = self.client.get(url).context["form"].initial
            data = {
                "route": route.pk, "request_id": initial["request_id"], "capacity": 50,
                "operating_date": departure.date(), "departure_time": departure.time().isoformat(),
            }
            self.assertContains(self.client.post(url, {**data, "action": "preview"}), "¥5.00")
            result = self.client.post(url, {**data, "action": "publish", "expected_fare_cents": 500})
        trip = ShuttleTrip.objects.get(temporary_request_id=initial["request_id"])
        self.assertRedirects(result, reverse("shuttle:ops_trip_detail", args=[trip.pk]))
        self.assertEqual((trip.status, trip.vehicle_id, trip.driver_id, trip.capacity, trip.fare_cents),
                         ("published", None, None, 50, 500))
        self.assertEqual(booking.reserve(self.student, trip.pk, now=self.now).fare_snapshot_cents, 500)
        self.assertEqual(SchedulePlan.objects.filter(route__kind="hub").count(), 18)

    def test_upload_and_replace_image_with_access_control(self):
        upload = reverse("shuttle:timetable_image_upload", args=[self.route.pk])
        image = reverse("shuttle:timetable_image", args=[self.route.pk])
        self.assertEqual(self.client.get(image).status_code, 302)
        self.client.force_login(self.student)
        self.assertEqual(self.client.post(upload, {"image": self.image()}).status_code, 403)
        self.assertEqual(self.client.get(image).status_code, 404)
        self.client.force_login(self.operator)
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            self.assertContains(self.client.post(upload, {"image": SimpleUploadedFile("bad.png", b"invalid")}),
                                "无法读取有效")
            self.assertContains(self.client.post(upload, {"image": SimpleUploadedFile("big.png",
                                b"x" * (MAX_TIMETABLE_IMAGE_BYTES + 1))}), "不能超过")
            self.assertRedirects(self.client.post(upload, {"image": self.image()}), reverse("shuttle:ops_timetable"))
            self.route.refresh_from_db()
            first = self.route.timetable_image.name
            self.assertTrue(first.endswith(".png"))
            with self.captureOnCommitCallbacks(execute=True):
                self.assertRedirects(self.client.post(upload, {"image": self.image("black")}),
                                     reverse("shuttle:ops_timetable"))
            self.route.refresh_from_db()
            self.assertNotEqual(first, self.route.timetable_image.name)
            self.assertFalse(self.route.timetable_image.storage.exists(first))
            self.client.force_login(self.student)
            self.assertContains(self.client.get(reverse("shuttle:timetable")), image)
            response = self.client.get(image)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertTrue(b"".join(response.streaming_content).startswith(b"\x89PNG"))
