# 文件用途：学生班车查询与预约视图
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：展示可见班次和本人预约详情，接收预约及取消提交并调用预约服务。

from django.contrib import messages
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.http import FileResponse, Http404
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.decorators import student_only
from apps.accounts.roles import Role
from apps.accounts.services import has_role

from . import queries
from .forms import ShuttleSearchForm
from .models import ShuttleRoute, ShuttleTrip
from config.http import error_message
from .services import booking


@student_only
@require_safe
def trip_list(request):
    if request.GET.get("kind") in (ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE):
        return redirect(reverse("shuttle:timetable") + "?" + request.GET.urlencode())
    form = ShuttleSearchForm(request.GET)
    now = timezone.now()
    trips = queries.search_shuttle(now=now, **form.cleaned_data) if form.is_valid() else ()
    return render(request, "shuttle/list.html", {"filter_form": form, "trips": trips, "now": now})


@student_only
@require_safe
def timetable(request):
    kind = request.GET.get("kind", "")
    if kind not in (ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE):
        kind = ""
    try:
        day = parse_date(request.GET.get("date", "")) or timezone.localdate()
    except ValueError:
        day = timezone.localdate()
    groups = []
    for route in queries.weekly_timetable(day, kind=kind):
        stops = list(route.route_stops.all())
        groups.append({
            "route": route, "stops": stops,
            "boarding": next((stop for stop in stops if stop.sequence == route.boarding_sequence), None),
            "workday": [plan for plan in route.weekly_plans if plan.weekday_mask & 31],
            "weekend": [plan for plan in route.weekly_plans if plan.weekday_mask & 96],
        })
    return render(request, "shuttle/timetable.html", {"groups": groups, "kind": kind, "day": day})


@login_required
@never_cache
@require_safe
def timetable_image(request, route_id):
    if not (has_role(request.user, Role.STUDENT) or has_role(request.user, Role.SHUTTLE_ADMIN)):
        raise PermissionDenied
    route = get_object_or_404(ShuttleRoute, pk=route_id, is_active=True,
                              kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE))
    if not route.timetable_image:
        raise Http404
    try:
        file = route.timetable_image.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    content_type = "image/png" if route.timetable_image.name.endswith(".png") else "image/jpeg"
    return FileResponse(file, content_type=content_type)


@student_only
@require_safe
def trip_detail(request, trip_id):
    legacy = ShuttleTrip.objects.filter(queries.DISPLAY_ROUTES, pk=trip_id).select_related("route").first()
    if legacy:
        return redirect(reverse("shuttle:timetable") + "?" + urlencode({"kind": legacy.route.kind}))
    trip = get_object_or_404(queries.student_visible_trips(), pk=trip_id)
    origin, _, destination = trip.direction_snapshot.partition(" → ")
    carpool_query = urlencode({"origin": origin, "destination": destination, "date": trip.operating_date})
    return render(request, "shuttle/detail.html", {"trip": trip, "carpool_query": carpool_query, "now": timezone.now()})


@student_only
@require_http_methods(["GET", "POST"])
def book(request, trip_id):
    trip = get_object_or_404(queries.student_visible_trips(), pk=trip_id)
    if trip.is_timetable_only:
        messages.info(request, "该班次免预约，请直接乘车。")
        return redirect("shuttle:trip_detail", trip_id=trip.pk)
    if not booking.booking_is_open(trip, timezone.now()):
        messages.info(request, "该班次暂不接受预约，请查看班次状态。")
        return redirect("shuttle:trip_detail", trip_id=trip.pk)
    if request.method == "POST":
        try:
            record = booking.reserve(request.user, trip_id)
        except (ValidationError, OperationalError) as exc:
            messages.error(request, error_message(exc))
        else:
            return redirect("shuttle:booking_detail", booking_id=record.pk)
    return render(request, "shuttle/book.html", {"trip": trip})


@student_only
@never_cache
@require_safe
def booking_detail(request, booking_id):
    record = get_object_or_404(queries.student_bookings(request.user), pk=booking_id)
    return render(request, "shuttle/booking.html", {
        "booking": record, "has_departed": record.trip.departure_at <= timezone.now(),
    })


@student_only
@require_POST
def cancel(request, booking_id):
    get_object_or_404(queries.student_bookings(request.user), pk=booking_id)
    try:
        booking.cancel(request.user, booking_id)
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "预约已取消。")
    return redirect("shuttle:booking_detail", booking_id=booking_id)
