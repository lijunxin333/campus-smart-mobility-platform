# 文件用途：拼车行程与加入申请
# 所属模块：学生拼车
# 架构层次：数据访问层（ORM 模型）
# 主要职责：定义行程、申请及留言，维护费用、座位和申请约束。

from django.conf import settings
from django.db import models
from django.db.models import Q


class CarpoolTrip(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "开放"
        CANCELLED = "cancelled", "已取消"
        COMPLETED = "completed", "已完成"

    class CostMode(models.TextChoices):
        PER_PERSON = "per_person", "人均金额"
        NEGOTIABLE = "negotiable", "协商说明"

    publisher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    origin = models.CharField(max_length=120)
    destination = models.CharField(max_length=120)
    waypoint = models.CharField(max_length=200, blank=True)
    departure_at = models.DateTimeField()
    capacity = models.PositiveSmallIntegerField()
    cost_mode = models.CharField(max_length=16, choices=CostMode.choices)
    cost_per_person_cents = models.PositiveIntegerField(null=True, blank=True)
    cost_note = models.CharField(max_length=240, blank=True)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)

    class Meta:
        indexes = [
            models.Index(fields=["status", "departure_at"], name="carpool_status_depart_idx"),
            models.Index(fields=["publisher", "departure_at"], name="carpool_owner_depart_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(capacity__gt=0), name="carpool_positive_capacity"),
            models.CheckConstraint(
                condition=(
                    Q(cost_mode="per_person", cost_per_person_cents__isnull=False)
                    | (Q(cost_mode="negotiable", cost_per_person_cents__isnull=True) & ~Q(cost_note=""))
                ),
                name="carpool_cost_matches_mode",
            ),
        ]

    def __str__(self):
        return f"{self.origin} → {self.destination}"


class CarpoolApplication(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待确认"
        CONFIRMED = "confirmed", "已确认"
        REJECTED = "rejected", "已拒绝"
        WITHDRAWN = "withdrawn", "已撤回"
        TRIP_CANCELLED = "trip_cancelled", "随行程取消"
        CLOSED = "closed", "已关闭"

    trip = models.ForeignKey(CarpoolTrip, on_delete=models.PROTECT, related_name="applications")
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="carpool_applications"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="reviewed_carpool_applications",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["trip", "applicant"], name="carpool_one_application"),
        ]
        indexes = [
            models.Index(fields=["trip", "status"], name="carpool_app_trip_status_idx"),
            models.Index(fields=["applicant", "status"], name="carpool_app_user_status_idx"),
        ]


class CarpoolMessage(models.Model):
    MAX_CONTENT_LENGTH = 1000

    trip = models.ForeignKey(CarpoolTrip, on_delete=models.PROTECT, related_name="exchange_messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    content = models.CharField(max_length=MAX_CONTENT_LENGTH)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["trip", "-created_at", "-id"], name="carpool_msg_trip_time_idx")]
