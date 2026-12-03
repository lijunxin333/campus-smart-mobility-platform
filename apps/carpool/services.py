# 文件用途：拼车流程与座位规则
# 所属模块：学生拼车
# 架构层次：业务逻辑层
# 主要职责：处理发布、申请、确认、拒绝、撤回、结束及管理取消，校验角色、归属、发车时间和座位限制。

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import has_role, require_role, require_student_owner, require_system_admin

from . import repositories
from .models import CarpoolApplication, CarpoolTrip


@transaction.atomic
def publish(actor, *, origin, destination, departure_at, capacity, cost_mode,
            cost_per_person_cents=None, cost_note="", waypoint="", description="", now=None):
    require_role(actor, Role.STUDENT)
    now = now or timezone.now()
    if timezone.is_naive(departure_at) or departure_at <= now:
        raise ValidationError("出发时间必须晚于当前时间。")
    trip = CarpoolTrip(
        publisher=actor, origin=origin.strip(), destination=destination.strip(),
        departure_at=departure_at, capacity=capacity, cost_mode=cost_mode,
        cost_per_person_cents=cost_per_person_cents, cost_note=cost_note.strip(),
        waypoint=waypoint.strip(), description=description.strip(),
    )
    trip.full_clean()
    trip.save()
    return trip


def _require_before_departure(trip, now):
    if trip.status != CarpoolTrip.Status.OPEN or trip.departure_at <= now:
        raise ValidationError("该行程已结束申请和处理。")


@transaction.atomic
def apply(actor, trip_id, *, now=None):
    require_role(actor, Role.STUDENT)
    trip = CarpoolTrip.objects.get(pk=trip_id)
    _require_before_departure(trip, now or timezone.now())
    if trip.publisher_id == actor.pk:
        raise ValidationError("发起人不能申请加入自己的行程。")
    if trip.applications.filter(applicant=actor).exists():
        raise ValidationError("你已申请过该行程。请在我的拼车查看申请记录。")
    if repositories.confirmed_applications(trip).count() >= trip.capacity:
        raise ValidationError("该行程已满员。")
    return trip.applications.create(applicant=actor)


@transaction.atomic
def review(actor, application_id, *, confirm, now=None):
    application = CarpoolApplication.objects.select_related("trip", "applicant").get(pk=application_id)
    trip = application.trip
    require_student_owner(actor, trip.publisher_id)
    now = now or timezone.now()
    _require_before_departure(trip, now)
    target = CarpoolApplication.Status.CONFIRMED if confirm else CarpoolApplication.Status.REJECTED
    if application.status == target:
        return application
    if application.status != CarpoolApplication.Status.PENDING:
        raise ValidationError("只可处理待确认的申请。")
    if confirm:
        if not has_role(application.applicant, Role.STUDENT):
            raise ValidationError("申请账号已不可用。")
        if repositories.confirmed_applications(trip).count() >= trip.capacity:
            raise ValidationError("余位不足，无法确认该申请。")
    application.status = target
    application.reviewed_by = actor
    application.reviewed_at = now
    application.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return application


@transaction.atomic
def withdraw(actor, application_id, *, now=None):
    application = CarpoolApplication.objects.select_related("trip").get(pk=application_id)
    require_student_owner(actor, application.applicant_id)
    now = now or timezone.now()
    _require_before_departure(application.trip, now)
    if application.status == CarpoolApplication.Status.WITHDRAWN:
        return application
    if application.status not in (CarpoolApplication.Status.PENDING, CarpoolApplication.Status.CONFIRMED):
        raise ValidationError("该申请不可撤回。")
    application.status = CarpoolApplication.Status.WITHDRAWN
    application.withdrawn_at = now
    application.save(update_fields=["status", "withdrawn_at"])
    return application


@transaction.atomic
def close_trip(actor, trip_id, *, complete, now=None):
    trip = CarpoolTrip.objects.get(pk=trip_id)
    require_student_owner(actor, trip.publisher_id)
    target = CarpoolTrip.Status.COMPLETED if complete else CarpoolTrip.Status.CANCELLED
    if trip.status == target:
        return trip
    if trip.status != CarpoolTrip.Status.OPEN:
        raise ValidationError("该行程已经关闭。")
    if complete and trip.departure_at > (now or timezone.now()):
        raise ValidationError("仅可在到达发车时间后标记完成。")
    _set_closed_status(trip, target, complete=complete)
    return trip


def _set_closed_status(trip, status, *, complete):
    trip.status = status
    trip.save(update_fields=["status"])
    repositories.close_applications(trip, completed=complete)


@transaction.atomic
def moderate_cancel(actor, trip_id, *, reason):
    require_system_admin(actor)
    reason = reason.strip()
    if not reason or len(reason) > 240:
        raise ValidationError("请填写处置原因（1–240 字）。")
    trip = CarpoolTrip.objects.get(pk=trip_id)
    if trip.status == CarpoolTrip.Status.CANCELLED:
        return trip
    if trip.status != CarpoolTrip.Status.OPEN:
        raise ValidationError("只能取消开放的拼车行程。")
    _set_closed_status(trip, CarpoolTrip.Status.CANCELLED, complete=False)
    repositories.log_moderation(actor, trip, reason)
    return trip
