# 文件用途：班次与预约查询
# 所属模块：班车管理
# 架构层次：数据访问层（查询）
# 主要职责：读取学生可见班次、司机当班班次和预约名单，提供容量计数与分时段候补查询。

from django.db.models import Case, Count, F, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.functions import Greatest, Least, StrIndex, Substr
from django.utils import timezone

from apps.accounts.roles import Role

from .models import FareRule, SchedulePlan, ShuttleBooking, ShuttleRoute, ShuttleTrip
from .services.seat_limits import HUB_SEAT_LIMIT


# SQL equivalent of ShuttleTrip.supports_reservations.
RESERVABLE_TRIPS = Q(route__kind=ShuttleRoute.Kind.HUB, timetable_only=False, route__timetable_only=False)
DISPLAY_ROUTES = Q(route__kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE))


def trips_with_counts():
    return ShuttleTrip.objects.select_related("route", "vehicle", "driver").annotate(
        confirmed_count=Count("bookings", filter=Q(bookings__status=ShuttleBooking.Status.CONFIRMED)),
        waitlist_count=Count("bookings", filter=Q(bookings__status=ShuttleBooking.Status.WAITLISTED)),
        checked_in_count=Count("bookings", filter=Q(
            bookings__status=ShuttleBooking.Status.CONFIRMED, bookings__checkin__isnull=False,
        )),
    ).annotate(
        effective_capacity=Case(
            When(RESERVABLE_TRIPS & Q(vehicle__isnull=False, capacity__isnull=False),
                 then=Least("capacity", "vehicle__passenger_capacity", Value(HUB_SEAT_LIMIT))),
            When(RESERVABLE_TRIPS & Q(capacity__isnull=False),
                 then=Least("capacity", Value(HUB_SEAT_LIMIT))),
            default=Value(0),
        ),
        missed_count=F("confirmed_count") - F("checked_in_count"),
    ).annotate(available_seats=Greatest(Value(0), F("effective_capacity") - F("confirmed_count"))).order_by("departure_at", "pk")


def student_visible_trips():
    return trips_with_counts().filter(
        RESERVABLE_TRIPS, status=ShuttleTrip.Status.PUBLISHED, route__is_active=True,
    ).prefetch_related("trip_stops")


def weekly_timetable(day, *, kind=""):
    prices = FareRule.objects.filter(route=OuterRef("pk"), effective_from__lte=day).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gt=day),
    ).order_by("-effective_from").values("amount_cents")[:1]
    plans = SchedulePlan.objects.filter(is_active=True, effective_from__lte=day).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gte=day),
    ).order_by("departure_time", "pk")
    routes = ShuttleRoute.objects.filter(kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE), is_active=True)
    if kind:
        routes = routes.filter(kind=kind)
    return routes.select_related("origin_campus", "destination_campus").annotate(
        timetable_fare=Subquery(prices),
    ).prefetch_related("route_stops__stop", Prefetch("schedule_plans", queryset=plans, to_attr="weekly_plans")).order_by(
        "kind", "code",
    )


def student_bookings(student):
    return ShuttleBooking.objects.filter(student=student).select_related(
        "trip", "boarding_stop", "alighting_stop", "checkin",
    ).order_by("-trip__departure_at", "-pk")



def trip_bookings(trip):
    return trip.bookings.select_related("student", "checkin").order_by("requested_at", "pk")


def bookable_trips_in_window(*, route, day, direction, start, end, now):
    return trips_with_counts().filter(
        RESERVABLE_TRIPS, route=route, route__is_active=True, operating_date=day, direction_snapshot=direction,
        departure_at__gte=start, departure_at__lt=end,
        status=ShuttleTrip.Status.PUBLISHED, booking_opens_at__lte=now, booking_closes_at__gt=now,
    )


def unserved_waitlisted_students(trip_ids):
    bookings = ShuttleBooking.objects.filter(trip_id__in=list(trip_ids))
    confirmed = bookings.filter(status=ShuttleBooking.Status.CONFIRMED).order_by().values("student_id")
    return bookings.filter(
        status=ShuttleBooking.Status.WAITLISTED, student__is_active=True,
        student__groups__name=Role.STUDENT,
    ).exclude(student_id__in=confirmed).order_by().values_list("student_id", flat=True).distinct()


def search_shuttle(*, origin="", destination="", date=None, kind="", now=None):
    trips = student_visible_trips().filter(departure_at__gt=now or timezone.now())
    if date:
        trips = trips.filter(operating_date=date)
    if kind:
        trips = trips.filter(route__kind=kind)
    return filter_direction(trips, origin=origin, destination=destination)


def filter_direction(trips, *, origin, destination):
    # Use the saved direction rather than mutable route master data.
    separator = StrIndex("direction_snapshot", Value(" → "))
    if origin:
        trips = trips.annotate(origin_text=Substr("direction_snapshot", 1, separator - 1)).filter(
            origin_text__icontains=origin,
        )
    if destination:
        trips = trips.annotate(destination_text=Substr("direction_snapshot", separator + 3)).filter(
            destination_text__icontains=destination,
        )
    return trips
