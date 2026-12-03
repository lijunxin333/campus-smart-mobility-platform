# 文件用途：拼车申请与处置记录持久化
# 所属模块：学生拼车
# 架构层次：数据访问层（仓储）
# 主要职责：读取已确认申请，批量收尾相关申请状态，并写入或读取后台处置日志。

from apps.accounts.roles import Role
from apps.shuttle.models import OperationLog

from .models import CarpoolApplication, CarpoolMessage


def confirmed_applications(trip):
    return trip.applications.filter(status=CarpoolApplication.Status.CONFIRMED)


def close_applications(trip, *, completed):
    statuses = [CarpoolApplication.Status.PENDING]
    if not completed:
        statuses.append(CarpoolApplication.Status.CONFIRMED)
    return trip.applications.filter(status__in=statuses).update(
        status=CarpoolApplication.Status.CLOSED if completed else CarpoolApplication.Status.TRIP_CANCELLED,
    )


def log_moderation(actor, trip, reason):
    OperationLog.objects.create(
        actor=actor, domain=OperationLog.Domain.CARPOOL,
        object_type="carpooltrip", object_id=trip.pk, action="moderate_cancel",
        before={"status": "open"}, after={"status": trip.status, "reason": reason},
    )


def moderation_log():
    return OperationLog.objects.filter(
        domain=OperationLog.Domain.CARPOOL, action="moderate_cancel",
    ).select_related("actor").order_by("-occurred_at", "-pk")


def exchange_members(trip, *, include_phones):
    passengers = confirmed_applications(trip).select_related("applicant").order_by("reviewed_at", "pk")
    if include_phones:
        passengers = passengers.select_related("applicant__personnel_enrollment")

    def member(user, role):
        enrollment = getattr(user, "personnel_enrollment", None) if include_phones else None
        phone = enrollment.student_phone if enrollment and enrollment.role == Role.STUDENT else ""
        return {"name": user.get_full_name() or user.username, "role": role, "phone": phone}

    return [
        member(trip.publisher, "车主"),
        *(member(application.applicant, "乘客") for application in passengers),
    ]


def exchange_messages(trip):
    return trip.exchange_messages.select_related("sender").order_by("-created_at", "-pk")


def add_exchange_message(trip, sender, content):
    return CarpoolMessage.objects.create(trip=trip, sender=sender, content=content)
