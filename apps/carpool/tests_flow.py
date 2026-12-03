# 文件用途：拼车申请与状态流转测试
# 所属模块：学生拼车
# 架构层次：测试
# 主要职责：验证申请资格、座位确认、撤回及行程收尾，并覆盖网页提交方式与申请信息可见范围。

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role

from . import queries, services
from .models import CarpoolApplication, CarpoolTrip


class CarpoolFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        student = Group.objects.create(name=Role.STUDENT)
        users = get_user_model().objects
        cls.publisher = users.create_user(username="student_publisher")
        cls.first = users.create_user(username="student_first")
        cls.second = users.create_user(username="student_second")
        cls.outsider = users.create_user(username="student_outsider")
        for actor in (cls.publisher, cls.first, cls.second, cls.outsider):
            actor.groups.add(student)
        cls.now = timezone.now()
        cls.trip = services.publish(
            cls.publisher, origin="东校门", destination="高铁站", waypoint="商业街",
            departure_at=cls.now + timedelta(hours=1), capacity=1,
            cost_mode=CarpoolTrip.CostMode.NEGOTIABLE, cost_note="出发前协商", now=cls.now,
        )

    def confirm(self, application):
        return services.review(self.publisher, application.pk, confirm=True, now=self.now)

    def test_pending_applications_take_no_seat_and_only_one_can_be_confirmed(self):
        first = services.apply(self.first, self.trip.pk, now=self.now)
        second = services.apply(self.second, self.trip.pk, now=self.now)
        self.assertEqual(queries.trips_with_availability().get(pk=self.trip.pk).available_seats, 1)
        self.assertEqual(self.confirm(first).status, CarpoolApplication.Status.CONFIRMED)
        self.assertEqual(self.confirm(first).pk, first.pk)
        with self.assertRaisesMessage(ValidationError, "余位不足"):
            self.confirm(second)
        with self.assertRaisesMessage(ValidationError, "已满员"):
            services.apply(self.outsider, self.trip.pk, now=self.now)
        second.refresh_from_db()
        self.assertEqual(second.status, CarpoolApplication.Status.PENDING)
        self.assertEqual(queries.trips_with_availability().get(pk=self.trip.pk).available_seats, 0)

    def test_self_application_duplicate_and_foreign_accounts_are_rejected(self):
        with self.assertRaisesMessage(ValidationError, "不能申请加入自己的行程"):
            services.apply(self.publisher, self.trip.pk, now=self.now)
        record = services.apply(self.first, self.trip.pk, now=self.now)
        with self.assertRaisesMessage(ValidationError, "已申请过"):
            services.apply(self.first, self.trip.pk, now=self.now)
        with self.assertRaises(PermissionDenied):
            services.review(self.second, record.pk, confirm=True, now=self.now)
        with self.assertRaises(PermissionDenied):
            services.withdraw(self.second, record.pk, now=self.now)
        with self.assertRaises(PermissionDenied):
            services.close_trip(self.second, self.trip.pk, complete=False, now=self.now)
        self.assertEqual(self.trip.applications.count(), 1)
        record.refresh_from_db()
        self.assertEqual(record.status, CarpoolApplication.Status.PENDING)
        self.assertIsNone(record.reviewed_by_id)
        self.assertIsNone(record.withdrawn_at)

    def test_withdrawing_confirmed_application_returns_seat_without_deletion(self):
        first = services.apply(self.first, self.trip.pk, now=self.now)
        second = services.apply(self.second, self.trip.pk, now=self.now)
        self.confirm(first)
        withdrawn = services.withdraw(self.first, first.pk, now=self.now + timedelta(minutes=1))
        self.assertEqual(withdrawn.status, CarpoolApplication.Status.WITHDRAWN)
        self.assertIsNotNone(withdrawn.withdrawn_at)
        self.assertEqual(withdrawn.reviewed_by_id, self.publisher.pk)
        self.assertEqual(self.confirm(second).status, CarpoolApplication.Status.CONFIRMED)
        self.assertEqual(queries.application_history(self.first).get().pk, first.pk)

    def test_cancel_updates_confirmed_and_pending_but_preserves_rejection(self):
        first = services.apply(self.first, self.trip.pk, now=self.now)
        second = services.apply(self.second, self.trip.pk, now=self.now)
        third = services.apply(self.outsider, self.trip.pk, now=self.now)
        self.confirm(first)
        services.review(self.publisher, third.pk, confirm=False, now=self.now)
        services.close_trip(self.publisher, self.trip.pk, complete=False, now=self.now)
        self.trip.refresh_from_db()
        self.assertEqual(self.trip.status, CarpoolTrip.Status.CANCELLED)
        for application in (first, second):
            application.refresh_from_db()
            self.assertEqual(application.status, CarpoolApplication.Status.TRIP_CANCELLED)
        third.refresh_from_db()
        self.assertEqual(third.status, CarpoolApplication.Status.REJECTED)
        self.assertFalse(queries.search_open_trips(now=self.now).exists())

    def test_after_departure_completion_preserves_confirmed_and_closes_pending(self):
        first = services.apply(self.first, self.trip.pk, now=self.now)
        second = services.apply(self.second, self.trip.pk, now=self.now)
        self.confirm(first)
        with self.assertRaisesMessage(ValidationError, "发车时间后"):
            services.close_trip(self.publisher, self.trip.pk, complete=True, now=self.now)
        for operation in (
            lambda: services.apply(self.outsider, self.trip.pk, now=self.trip.departure_at),
            lambda: services.withdraw(self.first, first.pk, now=self.trip.departure_at),
            lambda: services.review(self.publisher, second.pk, confirm=False, now=self.trip.departure_at),
        ):
            with self.assertRaisesMessage(ValidationError, "已结束申请和处理"):
                operation()
        services.close_trip(self.publisher, self.trip.pk, complete=True, now=self.trip.departure_at)
        self.trip.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(self.trip.status, CarpoolTrip.Status.COMPLETED)
        self.assertEqual(first.status, CarpoolApplication.Status.CONFIRMED)
        self.assertEqual(second.status, CarpoolApplication.Status.CLOSED)

    def test_web_actions_require_post_and_do_not_expose_other_applicants(self):
        self.client.force_login(self.first)
        trip_url = reverse("carpool:trip_detail", args=[self.trip.pk])
        apply_url = reverse("carpool:apply", args=[self.trip.pk])
        self.assertEqual(self.client.get(apply_url).status_code, 405)
        self.assertFalse(self.trip.applications.exists())
        self.assertRedirects(self.client.post(apply_url), trip_url)
        application = self.trip.applications.get()
        confirm_url = reverse("carpool:application_action", args=[application.pk, "confirm"])
        my_url = reverse("carpool:my_trips")
        self.assertContains(self.client.get(my_url), "待确认")
        self.client.force_login(self.second)
        self.assertEqual(self.client.post(confirm_url).status_code, 403)
        self.assertNotContains(self.client.get(trip_url), self.first.username)
        self.assertNotContains(self.client.get(my_url), "高铁站")
        self.client.force_login(self.publisher)
        self.assertContains(self.client.get(trip_url), self.first.username)
        self.assertRedirects(self.client.post(confirm_url), trip_url)
        self.assertContains(self.client.get(my_url), "已确认 1 / 1")
        self.client.force_login(self.first)
        self.assertContains(self.client.get(my_url), "已确认")
        self.client.force_login(self.publisher)
        self.assertRedirects(self.client.post(reverse("carpool:close_trip", args=[self.trip.pk, "cancel"])), trip_url)
        self.client.force_login(self.first)
        self.assertContains(self.client.get(trip_url), "随行程取消")
        self.client.force_login(self.second)
        self.assertEqual(self.client.get(trip_url).status_code, 404)
