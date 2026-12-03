# 文件用途：拼车发布与查询测试
# 所属模块：学生拼车
# 架构层次：测试
# 主要职责：验证按当前学生账号发布、时间和费用校验、当地日期和地点筛选及结果排序。

from datetime import UTC, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role

from . import services
from .models import CarpoolTrip


class PublishTripTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=Role.STUDENT)
        users = get_user_model().objects
        cls.publisher = users.create_user(username="publisher")
        cls.publisher.groups.add(group)
        cls.visitor = users.create_user(username="visitor")
        cls.visitor.groups.add(group)
        cls.operator = users.create_user(username="not_a_student")

    def form_data(self, **changes):
        data = {
            "origin": "教学楼东门", "destination": "客运枢纽", "waypoint": "图书馆",
            "departure_at": (timezone.localtime() + timedelta(hours=2)).isoformat(timespec="minutes"),
            "capacity": 2, "cost_mode": CarpoolTrip.CostMode.PER_PERSON,
            "cost_per_person_cents": 550, "description": "教学楼门口集合",
        }
        data.update(changes)
        return data

    def test_publish_persists_free_text_and_only_uses_session_actor(self):
        self.client.force_login(self.publisher)
        url = reverse("carpool:publish_trip")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertFalse(CarpoolTrip.objects.exists())
        response = self.client.post(url, self.form_data(publisher=self.visitor.pk, status="completed"))
        trip = CarpoolTrip.objects.get()
        self.assertRedirects(response, reverse("carpool:trip_detail", args=[trip.pk]))
        self.assertEqual((trip.publisher_id, trip.status, trip.waypoint), (self.publisher.pk, "open", "图书馆"))
        self.assertEqual(trip.cost_per_person_cents, 550)
        self.client.force_login(self.visitor)
        self.assertContains(self.client.get(reverse("carpool:trip_detail", args=[trip.pk])), "教学楼门口集合")

    def test_invalid_time_and_negotiable_terms_are_rejected_on_the_form(self):
        self.client.force_login(self.publisher)
        url = reverse("carpool:publish_trip")
        past = (timezone.localtime() - timedelta(minutes=5)).isoformat(timespec="minutes")
        self.assertContains(self.client.post(url, self.form_data(departure_at=past)), "晚于当前时间")
        self.assertContains(self.client.post(url, self.form_data(
            cost_mode=CarpoolTrip.CostMode.NEGOTIABLE, cost_per_person_cents="", cost_note="   ",
        )), "请填写费用协商说明")
        self.assertFalse(CarpoolTrip.objects.exists())

    def test_search_filters_local_date_keywords_and_keeps_earliest_first(self):
        now = timezone.now()
        departure = (timezone.localtime(now) + timedelta(days=2)).replace(hour=1, minute=0, second=0)
        trips = [
            services.publish(
                self.publisher, origin="东门", destination="客运站", waypoint="体育场",
                departure_at=when, capacity=1, cost_mode=CarpoolTrip.CostMode.NEGOTIABLE,
                cost_note="面议", now=now,
            )
            for when in (departure + timedelta(hours=1), departure)
        ]
        self.assertNotEqual(departure.date(), departure.astimezone(UTC).date())
        self.client.force_login(self.visitor)
        response = self.client.get(reverse("carpool:trip_list"), {
            "origin": "门", "destination": "客运", "date": departure.date(),
        })
        self.assertEqual([trip.pk for trip in response.context["trips"]], [trips[1].pk, trips[0].pk])
        self.assertNotContains(self.client.get(reverse("carpool:trip_list"), {"origin": "北门"}), "客运站")

    def test_non_students_cannot_publish(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.post(reverse("carpool:publish_trip"), self.form_data()).status_code, 403)
        self.assertFalse(CarpoolTrip.objects.exists())
