# 文件用途：跨模块出行查询与个人记录
# 所属模块：综合出行
# 架构层次：数据访问层（查询聚合）
# 主要职责：汇总班车和拼车查询，按当前学生、日期及状态读取预约、发布行程和加入申请。

from django.utils import timezone

from apps.carpool import queries as carpool
from apps.carpool.models import CarpoolApplication, CarpoolTrip
from apps.shuttle import queries as shuttle
from apps.shuttle.models import ShuttleBooking, ShuttleTrip


def travel_options(**filters):
    return shuttle.search_shuttle(**filters), carpool.search_open_trips(**filters)


def home_shuttle_summary(actor, day=None):
    day = day or timezone.localdate()
    mask = 1 << day.weekday()
    timetable = []
    for route in shuttle.weekly_timetable(day):
        departures = [plan.departure_time for plan in route.weekly_plans if plan.weekday_mask & mask][:2]
        if departures:
            timetable.append((route, departures))
    bookings = shuttle.student_bookings(actor).filter(
        trip__status=ShuttleTrip.Status.PUBLISHED, trip__departure_at__gt=timezone.now(),
        status__in=(ShuttleBooking.Status.CONFIRMED, ShuttleBooking.Status.WAITLISTED),
    ).order_by("trip__departure_at", "pk")[:3]
    return {"timetable_day": day, "weekly_preview": timetable, "upcoming_bookings": bookings}


def personal_history(actor, *, date=None, status=""):
    bookings = shuttle.student_bookings(actor)
    published = carpool.published_history(actor)
    applications = carpool.application_history(actor)
    if date:
        bookings = bookings.filter(trip__operating_date=date)
        published = published.filter(departure_at__date=date)
        applications = applications.filter(trip__departure_at__date=date)
    if status == "pending":
        bookings = bookings.filter(status=ShuttleBooking.Status.WAITLISTED)
        published = published.filter(pk__in=CarpoolApplication.objects.filter(
            status=CarpoolApplication.Status.PENDING,
        ).values("trip_id"))
        applications = applications.filter(status=CarpoolApplication.Status.PENDING)
    elif status == "confirmed":
        bookings = bookings.filter(status=ShuttleBooking.Status.CONFIRMED)
        published = published.filter(confirmed_count__gt=0)
        applications = applications.filter(status=CarpoolApplication.Status.CONFIRMED)
    elif status == "checked_in":
        bookings = bookings.filter(checkin__isnull=False)
        published = published.none()
        applications = applications.none()
    elif status == "closed":
        bookings = bookings.filter(
            status__in=(ShuttleBooking.Status.CANCELLED, ShuttleBooking.Status.WAITLIST_CLOSED)
        ) | bookings.filter(trip__status__in=(ShuttleTrip.Status.COMPLETED, ShuttleTrip.Status.CANCELLED))
        published = published.exclude(status=CarpoolTrip.Status.OPEN)
        applications = applications.exclude(
            status__in=(CarpoolApplication.Status.PENDING, CarpoolApplication.Status.CONFIRMED)
        ) | applications.exclude(trip__status=CarpoolTrip.Status.OPEN)
    return {"shuttle_bookings": bookings, "published": published, "applications": applications}
