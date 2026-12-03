# 文件用途：工作台与统计回归测试
# 所属模块：运营统计
# 架构层次：测试
# 主要职责：验证统计口径、日期和线路筛选、预约与拼车状态变化、空数据和访问权限。

import json
from datetime import datetime, time, timedelta
from io import StringIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from tests.legacy_seed import seed_legacy_fixtures
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.carpool import services as carpool
from apps.shuttle.models import ShuttleRoute, Vehicle
from apps.shuttle.services import booking, checkin, scheduling


class OperationsWiringTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.day = timezone.localdate(cls.now) + timedelta(days=1)
        seed_legacy_fixtures(base_date=timezone.localdate(cls.now), stdout=StringIO())
        users = get_user_model().objects
        cls.operator = users.get(username="demo_shuttle_admin")
        cls.student = users.get(username="demo_student_a")
        route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
        route.kind = ShuttleRoute.Kind.HUB
        route.save(update_fields=["kind"])
        draft = scheduling.create_temporary_trip(
            cls.operator, route=route, operating_date=cls.day, departure_time=time(12),
            vehicle=Vehicle.objects.get(code="DEMO-VEHICLE"), capacity=2, request_id=uuid4(), now=cls.now,
        )
        cls.trip = scheduling.publish_trip(cls.operator, draft.pk, now=cls.now)
        cls.booking = booking.reserve(cls.student, cls.trip.pk, now=cls.now)

    def test_dashboard_links_to_workflows_and_counts_actual_bookings(self):
        self.client.force_login(self.operator)
        url = reverse("accounts:operations")
        response = self.client.get(url, {"date": self.day.isoformat()})
        summary = response.context["summary"]
        self.assertEqual((summary["operating_count"], summary["confirmed"], summary["capacity"]), (1, 1, 2))
        for name in ("shuttle:ops_trips", "shuttle:ops_timetable", "shuttle_catalog:index"):
            self.assertContains(response, reverse(name))
        for name in ("shuttle:ops_bookings", "shuttle:checkin_trip"):
            self.assertContains(response, reverse(name, args=[self.trip.pk]))
        self.assertEqual(self.client.get(url, {"date": "invalid"}).context["summary"], None)

    def test_missed_card_counts_only_completed_trips(self):
        self.client.force_login(self.operator)
        url = reverse("accounts:operations")
        filters = {"date": self.day.isoformat()}
        label = "<dt>未签到（已结束班次）</dt>"
        self.assertContains(self.client.get(url, filters), f"{label}<dd>0</dd>", html=True)

        scheduling.close_trip(self.operator, self.trip.pk, cancel=False, now=self.trip.departure_at)
        self.assertContains(self.client.get(url, filters), f"{label}<dd>1</dd>", html=True)

    def test_roster_filters_and_requires_operator(self):
        url = reverse("shuttle:ops_bookings", args=[self.trip.pk])
        self.client.force_login(self.operator)
        response = self.client.get(url, {"status": "confirmed"})
        self.assertEqual([item.pk for item in response.context["bookings"]], [self.booking.pk])
        self.assertFalse(self.client.get(url, {"status": "waitlisted"}).context["bookings"])
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounts:operations")).status_code, 403)

    def test_confirmation_and_cancellation_change_both_daily_series(self):
        other_student = get_user_model().objects.get(username="demo_student_b")
        self.client.force_login(self.operator)
        url = reverse("accounts:operations")
        filters = {"date": self.day.isoformat(), "origin": "海淀", "destination": "丰台"}
        departure_at = timezone.make_aware(datetime.combine(self.day, time(0, 15)))
        # The departure is on the previous day in UTC.
        trip = carpool.publish(
            self.student, origin="海淀校区东门", destination="丰台校区南门",
            departure_at=departure_at, capacity=2, cost_mode="negotiable", cost_note="线下协商", now=self.now,
        )
        application = carpool.apply(other_student, trip.pk, now=self.now)
        for origin, destination, departure in (
            ("丰台南门", "海淀东门", departure_at),
            ("海淀东门", "丰台南门", departure_at + timedelta(days=1)),
        ):
            carpool.publish(
                self.student, origin=origin, destination=destination, departure_at=departure,
                capacity=2, cost_mode="negotiable", cost_note="线下协商", now=self.now,
            )

        def verify_rows(confirmed, occupancy, passengers):
            response = self.client.get(url, filters)
            html = response.content.decode()
            node = html.split('<script id="operations-data" type="application/json">')[1].split("</script>")[0]
            data = json.loads(node)
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0], {
                "date": self.day.isoformat(), "operating_count": 1, "capacity": 2,
                "confirmed": confirmed, "occupancy": occupancy, "checkins": 0,
                "carpool_trips": 1, "carpool_applications": 1, "carpool_confirmed": passengers,
            })
            self.assertContains(
                response,
                f'<tr><th scope="row">{self.day.isoformat()}</th><td>1</td><td>2</td>'
                f'<td>{confirmed}</td><td>{occupancy}%</td><td>0</td><td>1</td><td>1</td><td>{passengers}</td></tr>',
                html=True,
            )

        verify_rows(1, 50, 0)
        extra_booking = booking.reserve(other_student, self.trip.pk, now=self.now)
        carpool.review(self.student, application.pk, confirm=True, now=self.now)
        verify_rows(2, 100, 1)
        booking.cancel(other_student, extra_booking.pk, now=self.now)
        carpool.withdraw(other_student, application.pk, now=self.now)
        verify_rows(1, 50, 0)

    def test_multiple_days_include_completed_omit_cancelled_and_keep_zero_days(self):
        day_after = self.day + timedelta(days=1)
        draft = scheduling.create_temporary_trip(
            self.operator, route=self.trip.route, operating_date=day_after, departure_time=time(12),
            vehicle=self.trip.vehicle, capacity=2, request_id=uuid4(), now=self.now,
        )
        other = scheduling.create_temporary_trip(
            self.operator, route=self.trip.route, operating_date=self.day, departure_time=time(18),
            vehicle=self.trip.vehicle, capacity=2, request_id=uuid4(), now=self.now,
        )
        scheduling.close_trip(self.operator, other.pk, cancel=True, now=self.now)
        self.trip.route.kind = ShuttleRoute.Kind.HUB
        self.trip.route.save(update_fields=["kind"])
        site = checkin.issue_onsite_code(self.operator, self.trip.pk, now=self.now)
        checkin.self_check_in(self.student, self.trip.pk, code=site.onsite_checkin_code,
                              now=self.trip.departure_at - timedelta(minutes=10))
        scheduling.close_trip(self.operator, self.trip.pk, cancel=False, now=self.trip.departure_at)
        self.client.force_login(self.operator)
        response = self.client.get(reverse("accounts:operations"), {
            "date": self.day.isoformat(), "end_date": day_after.isoformat(),
        })
        summary = response.context["summary"]
        self.assertEqual(summary["occupancy"], 50)
        self.assertEqual([row["checkins"] for row in summary["daily"]], [1, 0])
        self.assertEqual([row["occupancy"] for row in summary["daily"]], [50, None])
        self.assertEqual({trip.pk for trip in summary["trips"]}, {self.trip.pk, draft.pk, other.pk})
        self.assertContains(response, "无班次")

    def test_no_data_invalid_range_and_role_restrictions(self):
        url = reverse("accounts:operations")
        self.assertEqual(self.client.get(url).status_code, 302)
        users = get_user_model().objects
        for username in ("demo_student_a", "demo_driver", "demo_system_admin"):
            self.client.force_login(users.get(username=username))
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.operator)
        empty = self.client.get(url, {"date": self.day.isoformat(), "origin": "没有匹配的地点"})
        self.assertEqual(empty.context["summary"]["capacity"], 0)
        self.assertIsNone(empty.context["summary"]["occupancy"])
        self.assertContains(empty, "无班次")
        self.assertNotContains(empty, 'id="shuttle-chart"')
        date_range = {"date": self.day.isoformat(), "end_date": (self.day + timedelta(days=31)).isoformat()}
        response = self.client.get(url, date_range)
        self.assertIn("end_date", response.context["filter_form"].errors)
        self.assertIsNone(response.context["summary"])
        self.assertEqual(self.client.post(url, date_range).status_code, 405)
