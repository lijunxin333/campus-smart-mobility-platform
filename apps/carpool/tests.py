# 文件用途：拼车模型约束测试
# 所属模块：学生拼车
# 架构层次：测试
# 主要职责：验证费用方式与字段匹配、容量为正，以及同一学生在同一行程仅能保留一条申请。

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import CarpoolApplication, CarpoolTrip


class CarpoolConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.publisher = users.create_user(username="publisher")
        cls.applicant = users.create_user(username="applicant")

    def create_trip(self, **changes):
        attributes = {
            "publisher": self.publisher,
            "origin": "教学楼东门",
            "destination": "市中心",
            "departure_at": timezone.now(),
            "capacity": 1,
            "cost_mode": CarpoolTrip.CostMode.NEGOTIABLE,
            "cost_note": "见面后协商",
        }
        attributes.update(changes)
        return CarpoolTrip.objects.create(**attributes)

    def test_cost_fields_follow_cost_mode(self):
        self.create_trip()
        self.create_trip(
            cost_mode=CarpoolTrip.CostMode.PER_PERSON, cost_per_person_cents=0, cost_note=""
        )
        for invalid in (
            {"cost_note": ""},
            {"cost_mode": CarpoolTrip.CostMode.PER_PERSON},
            {"cost_per_person_cents": 500},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(IntegrityError), transaction.atomic():
                self.create_trip(**invalid)

    def test_capacity_must_be_positive(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_trip(capacity=0)

    def test_student_can_only_have_one_application_per_trip(self):
        trip = self.create_trip()
        CarpoolApplication.objects.create(trip=trip, applicant=self.applicant)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CarpoolApplication.objects.create(trip=trip, applicant=self.applicant)
