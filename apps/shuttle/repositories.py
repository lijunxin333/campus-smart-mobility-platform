# 文件用途：班车业务持久化操作
# 所属模块：班车管理
# 架构层次：数据访问层（仓储）
# 主要职责：查找适用与重叠票价、车辆冲突、确认与候补预约、临时班次，并记录业务变更日志。

from django.db.models import Q

from .models import FareRule, OperationLog, ShuttleBooking, ShuttleTrip


def fares_on(route_id, day):
    return FareRule.objects.filter(route_id=route_id, effective_from__lte=day).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gt=day)
    )


def overlapping_fares(fare):
    rules = FareRule.objects.filter(route_id=fare.route_id).exclude(pk=fare.pk).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gt=fare.effective_from)
    )
    if fare.effective_until is not None:
        rules = rules.filter(effective_from__lt=fare.effective_until)
    return rules


def vehicle_conflicts(vehicle_id, start, end, *, exclude_trip=None):
    return ShuttleTrip.objects.filter(
        vehicle_id=vehicle_id, departure_at__lt=end, vehicle_release_at__gt=start,
    ).exclude(status=ShuttleTrip.Status.CANCELLED).exclude(pk=exclude_trip)


def confirmed_bookings(trip):
    return trip.bookings.filter(status=ShuttleBooking.Status.CONFIRMED)


def waitlisted_bookings(trip):
    return trip.bookings.filter(status=ShuttleBooking.Status.WAITLISTED).order_by("waitlisted_at", "pk")


def log_shuttle_change(actor, record, action, *, before=None, after=None):
    OperationLog.objects.create(
        actor=actor, domain=OperationLog.Domain.SHUTTLE,
        object_type=record._meta.model_name, object_id=record.pk, action=action,
        before=before or {}, after=after or {},
    )


def find_temporary_trip(request_id):
    return ShuttleTrip.objects.filter(temporary_request_id=request_id).first()
