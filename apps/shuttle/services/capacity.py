# 文件用途：运力估算与人工增班
# 所属模块：班车管理
# 架构层次：业务逻辑层
# 主要职责：在指定线路、方向和时段内计算可预约余位与去重候补缺口，并复用排班服务确认增班。

from dataclasses import dataclass, replace
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import require_role

from .. import queries, repositories
from ..models import ShuttleRoute, ShuttleTrip
from . import scheduling
from .seat_limits import vehicle_seat_limit


@dataclass(frozen=True)
class CapacityWindow:
    operating_date: date
    route: ShuttleRoute
    start_time: time
    end_time: time
    direction: str = ""

    @property
    def resolved_direction(self):
        return self.direction or self.route.direction_label

    def bounds(self):
        if self.start_time >= self.end_time:
            raise ValidationError("时段结束时间必须晚于开始时间，且属于同一运营日期。")
        return tuple(
            timezone.make_aware(datetime.combine(self.operating_date, clock), timezone.get_default_timezone())
            for clock in (self.start_time, self.end_time)
        )


def estimate(actor, window, vehicle_capacity, *, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    return _estimate(window, vehicle_capacity, now or timezone.now())


def _estimate(window, vehicle_capacity, now):
    if not window.route.supports_reservations:
        raise ValidationError("只有交通枢纽接驳线路参加预约运力计算。")
    if vehicle_capacity < 1:
        raise ValidationError("拟用车辆容量必须大于零。")
    start, end = window.bounds()
    eligible = queries.bookable_trips_in_window(
        route=window.route, day=window.operating_date, direction=window.resolved_direction,
        start=start, end=end, now=now,
    )
    trips = list(eligible)
    vehicle_capacity = vehicle_seat_limit(window.route, vehicle_capacity)
    total_capacity = sum(trip.effective_capacity for trip in trips)
    confirmed = sum(trip.confirmed_count for trip in trips)
    remaining = sum(trip.available_seats for trip in trips)
    waiting = queries.unserved_waitlisted_students(trip.pk for trip in trips).count()
    shortage = max(0, waiting - remaining)
    return {
        "trips": trips, "capacity": total_capacity, "confirmed": confirmed,
        "remaining": remaining, "unserved": waiting, "shortage": shortage,
        "suggested_trips": (shortage + vehicle_capacity - 1) // vehicle_capacity,
    }


@transaction.atomic
def add_trip(actor, window, *, departure_time, capacity, request_id, vehicle=None, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    if request_id is None:
        raise ValidationError("缺少增班提交号。")
    route = ShuttleRoute.objects.select_related("origin_campus", "destination_campus").get(pk=window.route.pk)
    window = replace(window, route=route)
    start, end = window.bounds()
    existing = repositories.find_temporary_trip(request_id)
    if existing is not None:
        if (
            existing.route_id != window.route.pk
            or existing.operating_date != window.operating_date
            or existing.direction_snapshot != window.resolved_direction
            or not start <= existing.departure_at < end
        ):
            raise ValidationError("该提交号已用于另一个增班范围。")
        return existing
    now = now or timezone.now()
    if not window.start_time <= departure_time < window.end_time:
        raise ValidationError("新增班次的发车时间须在所选时段内。")
    if window.resolved_direction != window.route.direction_label:
        raise ValidationError("增班方向必须与线路当前方向一致。")
    if not _estimate(window, capacity, now)["shortage"]:
        raise ValidationError("当前分组已无净运力缺口，请重新查询。")
    trip = scheduling.create_temporary_trip(
        actor, route=window.route, operating_date=window.operating_date,
        departure_time=departure_time, request_id=request_id,
        vehicle=vehicle, capacity=capacity, now=now,
    )
    # The recommendation only counts trips bookable now.
    if trip.booking_opens_at > now:
        raise ValidationError("新增班次尚未到预约开放时间，请改用可即时开放的时段。")
    return scheduling.publish_trip(actor, trip.pk, now=now)
