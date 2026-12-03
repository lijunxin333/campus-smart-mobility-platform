# 文件用途：接驳现场码和学生自主签到
# 所属模块：班车管理
# 架构层次：业务逻辑层

from datetime import timedelta
from secrets import token_hex

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.accounts.roles import Role
from apps.accounts.services import require_role

from .. import repositories
from ..models import ShuttleBooking, ShuttleCheckIn, ShuttleTrip


CHECKIN_LEAD_MINUTES = 30


def can_issue_code(trip, now):
    return trip.supports_reservations and trip.status == ShuttleTrip.Status.PUBLISHED and now < trip.departure_at


def is_checkin_open(trip, now):
    return can_issue_code(trip, now) and now >= trip.departure_at - timedelta(minutes=CHECKIN_LEAD_MINUTES)


@transaction.atomic
def issue_onsite_code(actor, trip_id, *, rotate=False, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    trip = ShuttleTrip.objects.select_related("route").get(pk=trip_id)
    if not can_issue_code(trip, now or timezone.now()):
        raise ValidationError("仅可为尚未发车的已发布接驳班次生成现场码。")
    if not trip.onsite_checkin_code or rotate:
        action = "rotate_onsite_code" if trip.onsite_checkin_code else "issue_onsite_code"
        trip.onsite_checkin_code = token_hex(8).upper()
        trip.save(update_fields=["onsite_checkin_code"])
        repositories.log_shuttle_change(actor, trip, action)
    return trip


@transaction.atomic
def self_check_in(actor, trip_id, *, code, now=None):
    require_role(actor, Role.STUDENT)
    trip = ShuttleTrip.objects.select_related("route").get(pk=trip_id)
    now = now or timezone.now()
    if not is_checkin_open(trip, now):
        raise ValidationError("只可在对应接驳班次发车前 30 分钟内签到。")
    if not trip.onsite_checkin_code or not constant_time_compare(trip.onsite_checkin_code, code.strip().upper()):
        raise ValidationError("现场签到码不匹配或已更换，请扫描班次最新二维码。")
    booking = trip.bookings.filter(student=actor, status=ShuttleBooking.Status.CONFIRMED).first()
    if booking is None:
        raise ValidationError("你没有该班次的有效确认预约。")
    if hasattr(booking, "checkin"):
        raise ValidationError("该预约已签到，请勿重复办理。")
    record = ShuttleCheckIn.objects.create(
        booking=booking, operator=actor, verification_method=ShuttleCheckIn.Method.SELF_SCAN,
    )
    repositories.log_shuttle_change(actor, booking, "checkin", after={
        "checkin_id": record.pk, "trip_id": trip.pk, "method": ShuttleCheckIn.Method.SELF_SCAN,
    })
    return record
