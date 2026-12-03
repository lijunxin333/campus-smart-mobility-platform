# 文件用途：更新课程班车展示配置并准备可预约接驳演示
# 所属模块：班车管理
# 架构层次：业务逻辑层

from datetime import date, timedelta
from uuid import NAMESPACE_URL, uuid5

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import require_role

from ..models import FareRule, RouteStop, SchedulePlan, ShuttleRoute, ShuttleTrip
from . import scheduling
from .seat_limits import HUB_SEAT_LIMIT


PRACTICE_ROUTES = ("CAMPUS-TT-FT-ZGZ", "CAMPUS-TT-YBY-FT")
BOARDING_HINTS = {
    "DEMO-HD-FT": "食堂东侧大道",
    "DEMO-FT-HD": "食堂东侧大道",
    "CAMPUS-TT-YBY-FT": "智慧中心南侧",
}
DEMO_ROUTE_CODE = "DEMO-COURSE-HUB"
ATTENDANCE_DEMO_ROUTE_CODE = "DEMO-COURSE-ATTEND"
PRACTICE_UNTIL = date(2027, 1, 30)


def _future_practice(now):
    return ShuttleTrip.objects.filter(route__code__in=PRACTICE_ROUTES, departure_at__gt=now)


def preview_course_schedule(now=None):
    trips = _future_practice(now or timezone.now())
    return {
        "实践计划": SchedulePlan.objects.filter(route__code__in=PRACTICE_ROUTES).count(),
        "未来实践草稿": trips.filter(status=ShuttleTrip.Status.DRAFT).count(),
        "含预约的未来实践班次": trips.filter(bookings__isnull=False).distinct().count(),
    }


@transaction.atomic
def configure_course_schedule(actor, *, practice_until, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    now = now or timezone.now()
    today = timezone.localdate(now)
    if practice_until < today:
        raise ValidationError("实践专线截止日期不能早于今天。")
    routes = {route.code: route for route in ShuttleRoute.objects.filter(
        code__in=(*PRACTICE_ROUTES, *BOARDING_HINTS), is_active=True,
    )}
    if set(routes) != set(PRACTICE_ROUTES) | set(BOARDING_HINTS):
        raise ValidationError("请先载入新版校园时刻表。")
    plans = SchedulePlan.objects.filter(route__code__in=PRACTICE_ROUTES, is_active=True)
    if plans.count() != 5 or plans.exclude(weekday_mask=scheduling.WORKDAY_MASK).exists():
        raise ValidationError("实践专线固定计划与已确认的 5 个工作日时刻不符。")
    ShuttleRoute.objects.filter(code__in=PRACTICE_ROUTES, timetable_only=False).update(timetable_only=True)
    plans.exclude(effective_until=practice_until).update(effective_until=practice_until)
    for code, hint in BOARDING_HINTS.items():
        route = routes[code]
        stop = route.route_stops.select_related("stop").get(sequence=route.boarding_sequence).stop
        if stop.address_hint != hint:
            stop.address_hint = hint
            stop.save(update_fields=["address_hint"])
    return 0


@transaction.atomic
def prepare_hub_demo(actor, *, minutes=90, now=None, attendance=False):
    require_role(actor, Role.SHUTTLE_ADMIN)
    now = now or timezone.now()
    if not 5 <= minutes <= 1440:
        raise ValidationError("课程演示发车时间应在当前时间的 5 至 1440 分钟后。")
    route_code = ATTENDANCE_DEMO_ROUTE_CODE if attendance else DEMO_ROUTE_CODE
    existing = ShuttleTrip.objects.filter(
        route__code=route_code, departure_at__gt=now, status=ShuttleTrip.Status.PUBLISHED,
    ).order_by("departure_at").first()
    if existing is not None:
        return existing

    source = ShuttleRoute.objects.filter(code="CAMPUS-TT-FT-WKS").first()
    if source is None:
        raise ValidationError("需要先初始化校园时刻表。")
    route, created = ShuttleRoute.objects.get_or_create(code=route_code, defaults={
        "name": ("五棵松交通枢纽接驳车（乘车签到演示）" if attendance
                 else "五棵松交通枢纽接驳车（课程演示）"),
        "kind": ShuttleRoute.Kind.HUB, "origin_campus": source.origin_campus,
        "destination_region": source.destination_region, "boarding_sequence": 1, "alighting_sequence": 2,
        "timings_confirmed": True, "description": "课程合成数据，模拟运行 30 分钟。",
    })
    if created:
        stops = source.route_stops.order_by("sequence")
        RouteStop.objects.bulk_create([
            RouteStop(route=route, stop=item.stop, sequence=index, arrival_offset_minutes=30 * (index - 1),
                      allows_boarding=index == 1, allows_alighting=index == 2)
            for index, item in enumerate(stops, 1)
        ])
        FareRule.objects.create(route=route, amount_cents=800, effective_from=timezone.localdate(now),
                                updated_by=actor)

    departure = (timezone.localtime(now) + timedelta(minutes=minutes)).replace(second=0, microsecond=0)
    request_id = uuid5(NAMESPACE_URL, f"{route_code}:{departure.isoformat()}")
    trip = scheduling.create_temporary_trip(
        actor, route=route, operating_date=departure.date(), departure_time=departure.time(), request_id=request_id,
        capacity=HUB_SEAT_LIMIT if attendance else 1, now=now,
    )
    return scheduling.publish_trip(actor, trip.pk, now=now)
