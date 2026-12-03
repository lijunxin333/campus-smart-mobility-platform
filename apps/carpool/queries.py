# 文件用途：拼车行程与申请读取
# 所属模块：学生拼车
# 架构层次：数据访问层（查询）
# 主要职责：查询开放行程及余位、本人发布与申请、发起人可见的申请列表，并提供处置记录与按日统计。

from datetime import date, datetime, time, timedelta

from django.db.models import Count, F, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from . import repositories
from .models import CarpoolApplication, CarpoolTrip


def trips_with_availability():
    return CarpoolTrip.objects.annotate(
        confirmed_count=Count("applications", filter=Q(applications__status=CarpoolApplication.Status.CONFIRMED)),
    ).annotate(available_seats=F("capacity") - F("confirmed_count"))


def search_open_trips(*, origin="", destination="", date=None, now=None):
    trips = trips_with_availability().select_related("publisher").filter(
        status=CarpoolTrip.Status.OPEN, departure_at__gt=now or timezone.now(),
    )
    if origin:
        trips = trips.filter(origin__icontains=origin)
    if destination:
        trips = trips.filter(destination__icontains=destination)
    if date:
        trips = trips.filter(departure_at__date=date)
    return trips.order_by("departure_at", "pk")


def applicant_record(trip, actor):
    return trip.applications.filter(applicant=actor).first()


def publisher_applications(trip):
    return trip.applications.select_related("applicant").order_by("submitted_at", "pk")


def published_history(actor):
    return trips_with_availability().filter(publisher=actor).order_by("-departure_at", "-pk")


def application_history(actor):
    return CarpoolApplication.objects.filter(applicant=actor).select_related("trip").order_by("-submitted_at", "-pk")


def moderation_trips(*, date=None, status=""):
    trips = CarpoolTrip.objects.select_related("publisher").annotate(
        application_count=Count("applications"),
        pending_count=Count("applications", filter=Q(applications__status=CarpoolApplication.Status.PENDING)),
        confirmed_count=Count("applications", filter=Q(applications__status=CarpoolApplication.Status.CONFIRMED)),
    ).order_by("-departure_at", "-pk")
    if date:
        trips = trips.filter(departure_at__date=date)
    if status:
        trips = trips.filter(status=status)
    return trips


def recent_moderation_actions():
    return repositories.moderation_log()[:10]


def daily_activity(*, first_day, last_day, origin="", destination=""):
    tz = timezone.get_current_timezone()
    trips = CarpoolTrip.objects.filter(departure_at__gte=datetime.combine(first_day, time.min, tz))
    if last_day < date.max:
        next_day = datetime.combine(last_day + timedelta(days=1), time.min, tz)
        trips = trips.filter(departure_at__lt=next_day)
    if origin:
        trips = trips.filter(origin__icontains=origin)
    if destination:
        trips = trips.filter(destination__icontains=destination)
    return trips.order_by().values(date=TruncDate("departure_at", tzinfo=tz)).annotate(
        carpool_trips=Count("pk", distinct=True),
        carpool_applications=Count("applications"),
        carpool_confirmed=Count(
            "applications", filter=Q(applications__status=CarpoolApplication.Status.CONFIRMED),
        ),
    )
