# 文件用途：学校班车时刻配置及旧演示排班替换
# 所属模块：班车运营
# 架构层次：业务逻辑层
# 主要职责：限定清理范围，配置经核对的时刻表，复用线路、档案和日期班次生成服务。

from datetime import time
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.catalog.models import Campus, Stop
from ..models import FareRule, OperationLog, RouteStop, ScheduleException, SchedulePlan, ShuttleBooking, ShuttleCheckIn, ShuttleRoute, ShuttleTrip, TripStop
from .scheduling import WEEKEND_MASK, WORKDAY_MASK, generate_trips


LEGACY_PLAN_CODES = ("DEMO-HD-FT-PLAN", "DEMO-FT-HD-PLAN", "DEMO-PRACTICE-PLAN")
LEGACY_ROUTE_CODES = ("DEMO-HD-FT", "DEMO-FT-HD", "DEMO-HOLIDAY", "DEMO-PRACTICE")
PREFIX = "CAMPUS-TT-"
DEMO_STUDENTS = ("demo_student_a", "demo_student_b")
DEMO_OPERATORS = ("demo_shuttle_admin", "demo_driver")

# 时刻来源为校方通勤、接驳及实践专车截图。截图未给出的运行时长不用于排车。
# 每条元组分别填写方向代码、工作日教师/学生时刻、休息日教师/学生时刻。
COMMUTE = (
    ("HD-FT", "06:40 08:30 11:00 12:30 14:30 16:30", "08:10 17:45 19:30 20:55 21:45",
     "08:00 16:30 18:10", "12:30 20:30"),
    ("FT-HD", "06:40 10:50 12:30 13:00 13:30 16:00 17:45 18:45 20:55 21:45", "07:30 08:10 16:20",
     "12:30 18:10", "07:00 08:00"),
)
OTHER = (
    ("FT-WKS", WEEKEND_MASK, "09:00 09:30 10:00 10:30 11:00 11:30 15:00 16:00 17:00"),
    ("WKS-FT", WEEKEND_MASK, "18:30 19:30 20:00 20:30 21:00 21:30 22:00"),
    ("FT-LBF", WEEKEND_MASK, "08:00"),
    ("LBF-FT", WEEKEND_MASK, "20:00"),
    ("FT-ZGZ", WORKDAY_MASK, "06:45 08:10 12:00"),
    ("YBY-FT", WORKDAY_MASK, "19:00 20:30"),
)


def _legacy_records():
    plans = SchedulePlan.objects.filter(code__in=LEGACY_PLAN_CODES)
    trips = ShuttleTrip.objects.filter(plan__in=plans)
    bookings = ShuttleBooking.objects.filter(trip__in=trips)
    checkins = ShuttleCheckIn.objects.filter(booking__in=bookings)
    exceptions = ScheduleException.objects.filter(plan__in=plans)
    stops = TripStop.objects.filter(trip__in=trips)
    logs = OperationLog.objects.filter(domain=OperationLog.Domain.SHUTTLE).filter(
        Q(object_type="shuttletrip", object_id__in=trips.values("pk"))
        | Q(object_type="shuttlebooking", object_id__in=bookings.values("pk"))
        | Q(object_type="scheduleplan", object_id__in=plans.values("pk"))
        | Q(object_type="scheduleexception", object_id__in=exceptions.values("pk"))
    )
    return SimpleNamespace(plans=plans, trips=trips, bookings=bookings, checkins=checkins,
                           exceptions=exceptions, stops=stops, logs=logs)


def cleanup_counts(records):
    return {
        "固定计划": records.plans.count(), "日期例外": records.exceptions.count(),
        "日期班次": records.trips.count(), "班次站点": records.stops.count(),
        "预约": records.bookings.count(), "签到": records.checkins.count(), "关联日志": records.logs.count(),
    }


def preview_replacement():
    return cleanup_counts(_legacy_records())


def _retire_legacy(records):
    if (
        records.bookings.exclude(student__username__in=DEMO_STUDENTS).exists()
        or records.checkins.exclude(operator__username__in=DEMO_OPERATORS).exists()
        or records.logs.exclude(Q(actor__isnull=True) | Q(actor__username__in=(*DEMO_OPERATORS, *DEMO_STUDENTS))).exists()
        or records.exceptions.exclude(updated_by__username__in=DEMO_OPERATORS).exists()
        or ShuttleTrip.objects.filter(route__code__in=LEGACY_ROUTE_CODES).exclude(pk__in=records.trips).exists()
        or SchedulePlan.objects.filter(route__code__in=LEGACY_ROUTE_CODES).exclude(pk__in=records.plans).exists()
    ):
        raise ValidationError("发现旧线路上的非预期计划、班次或关联记录，请人工核对后再替换。")
    records.plans.filter(is_active=True).update(is_active=False)


def _stop(code, name, *, campus=None, region="", address=""):
    stop, _ = Stop.objects.get_or_create(
        code=PREFIX + code, defaults={"name": name, "campus": campus, "region": region, "address_hint": address},
    )
    return stop


def _route(code, name, kind, stations, price, actor, first_day):
    start, end = stations[0], stations[-1]
    route_code = f"DEMO-{code}" if kind == ShuttleRoute.Kind.COMMUTER else f"{PREFIX}{code}"
    route, _ = ShuttleRoute.objects.update_or_create(code=route_code, defaults={
        "name": name, "kind": kind, "origin_campus": start.campus,
        "origin_region": start.region if not start.campus_id else "",
        "destination_campus": end.campus, "destination_region": end.region if not end.campus_id else "",
        "description": "时刻来自学校班车资料。实际到站时刻和运行时长待核实。",
        "boarding_sequence": 1, "alighting_sequence": len(stations), "is_active": True,
        "timetable_only": kind in (ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE), "timings_confirmed": False,
    })
    for index, stop in enumerate(stations, 1):
        RouteStop.objects.update_or_create(route=route, sequence=index, defaults={
            "stop": stop, "arrival_offset_minutes": 0, "allows_boarding": index == 1,
            "allows_alighting": index == len(stations),
        })
    route.fare_rules.filter(effective_from__lt=first_day).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gt=first_day),
    ).update(effective_until=first_day)
    future = route.fare_rules.filter(effective_from__gt=first_day).order_by("effective_from").first()
    FareRule.objects.update_or_create(route=route, effective_from=first_day, defaults={
        "amount_cents": price, "effective_until": future.effective_from if future else None, "updated_by": actor,
    })
    return route


def _install_plans(actor, first_day, practice_until):
    hd = Campus.objects.get(code="DEMO-HD")
    ft = Campus.objects.get(code="DEMO-FT")
    hd_stop = _stop("HD", "海淀校区", campus=hd, address="食堂东侧大道")
    ft_stop = _stop("FT", "丰台校区", campus=ft, address="食堂东侧大道")
    lian = _stop("LH", "莲花桥", region="莲花桥")
    hua = _stop("HY", "花园路桥", region="花园路桥")
    wan = _stop("WS", "万寿寺", region="万寿寺")
    wks = _stop("WKS", "五棵松地铁站", region="五棵松地铁站")
    wks_board = _stop("WKS-A", "五棵松地铁站", region="五棵松地铁站",
                      address="五棵松地铁站 A 口（西北口）北侧 200 米国家开放大学东门口")
    lbf = _stop("LBF", "篱笆房地铁站", region="篱笆房地铁站")
    lbf_board = _stop("LBF-B2", "篱笆房地铁站", region="篱笆房地铁站", address="篱笆房地铁站 B2 口")
    ft_juya = _stop("FT-JY", "丰台校区", campus=ft, address="聚雅餐厅东侧停车场路口")
    ft_activity = _stop("FT-ACT", "丰台校区", campus=ft, address="学生活动中心西侧停车场路口")
    ft_smart = _stop("FT-SMART", "丰台校区", campus=ft, address="智慧中心南侧（共美路东向）马路边")
    zgz = _stop("ZGZ", "地铁 14 号线张郭庄站", region="地铁 14 号线张郭庄站")
    yby = _stop("YBY", "地铁 14 号线园博园站", region="地铁 14 号线园博园站", address="智慧中心南侧")

    kind = ShuttleRoute.Kind
    config = (
        ("HD-FT", "海淀至丰台通勤线", kind.COMMUTER, (hd_stop, ft_stop), 1000),
        ("FT-HD", "丰台至海淀通勤线", kind.COMMUTER, (ft_stop, lian, hua, wan, hd_stop), 1000),
        ("FT-WKS", "五棵松交通枢纽接驳车", kind.HUB, (ft_juya, wks), 800),
        ("WKS-FT", "五棵松交通枢纽接驳车", kind.HUB, (wks_board, ft_stop), 800),
        ("FT-LBF", "篱笆房交通枢纽接驳车", kind.HUB, (ft_activity, lbf), 500),
        ("LBF-FT", "篱笆房交通枢纽接驳车", kind.HUB, (lbf_board, ft_stop), 500),
        ("FT-ZGZ", "实习实践专线", kind.PRACTICE, (ft_smart, zgz), 200),
        ("YBY-FT", "实习实践专线", kind.PRACTICE, (yby, ft_stop), 200),
    )
    routes = {code: _route(code, name, category, stations, price, actor, first_day)
              for code, name, category, stations, price in config}
    # 旧泛化档案保留在数据库内，仅退出运营。
    ShuttleRoute.objects.filter(code__in=("DEMO-HOLIDAY", "DEMO-PRACTICE")).update(is_active=False)
    for code, work_teacher, work_student, weekend_teacher, weekend_student in COMMUTE:
        for mask, audience, times in (
            (WORKDAY_MASK, SchedulePlan.Audience.TEACHER, work_teacher),
            (WORKDAY_MASK, SchedulePlan.Audience.STUDENT, work_student),
            (WEEKEND_MASK, SchedulePlan.Audience.TEACHER, weekend_teacher),
            (WEEKEND_MASK, SchedulePlan.Audience.STUDENT, weekend_student),
        ):
            _create_plans(routes[code], code, mask, times, first_day, audience=audience)
    for code, mask, times in OTHER:
        until = practice_until if routes[code].kind == kind.PRACTICE else None
        _create_plans(routes[code], code, mask, times, first_day, until=until)


def _create_plans(route, code, mask, times, first_day, *, audience="", until=None):
    for clock in times.split():
        SchedulePlan.objects.create(
            code=f"{PREFIX}{code}-{mask}-{clock.replace(':', '')}",
            name=f"{route.direction_label} {clock}", route=route, weekday_mask=mask,
            departure_time=time.fromisoformat(clock), effective_from=first_day,
            effective_until=until, audience=audience,
        )


@transaction.atomic
def replace_timetable(actor, *, first_day, days, created_on, practice_until=None):
    if practice_until is not None and practice_until < first_day:
        raise ValidationError("学期截止日期不能早于生成起始日期。")
    legacy = _legacy_records()
    counts = cleanup_counts(legacy)
    scoped = SchedulePlan.objects.filter(code__startswith=PREFIX)
    if not scoped.exists():
        _retire_legacy(legacy)
        _install_plans(actor, created_on, practice_until)
    rows = generate_trips(start=first_day, days=days, actor=actor,
                          plan_ids=list(scoped.values_list("pk", flat=True)))
    return counts, rows
