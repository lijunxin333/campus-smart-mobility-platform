# 文件用途：运营排班与预约名单视图
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：处理班次查询、周期预览与生成、临时班次、车辆分配、班次状态操作及预约名单筛选。

from collections import Counter
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.db import transaction
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.decorators import operator_only

from . import queries
from .models import SchedulePlan, ShuttleRoute
from .forms import (
    BookingFilterForm, DateTripFilterForm, GenerateTripsForm, TemporaryTripForm, HubDraftForm, TimetableImageForm,
)
from config.http import error_message
from .services import catalog, scheduling


@operator_only
@require_safe
def timetable(request):
    plans = SchedulePlan.objects.filter(
        route__kind__in=("commuter", "practice"),
    ).select_related("route__origin_campus", "route__destination_campus").order_by(
        "route__kind", "route__code", "departure_time", "pk",
    )
    routes = ShuttleRoute.objects.filter(
        is_active=True, kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE),
    ).select_related("origin_campus", "destination_campus").order_by("kind", "code")
    return render(request, "shuttle/ops_timetable.html", {"plans": plans, "routes": routes})


@operator_only
@require_http_methods(["GET", "POST"])
def timetable_image_upload(request, route_id):
    route = get_object_or_404(ShuttleRoute, pk=route_id, is_active=True,
                              kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE))
    if request.method == "POST":
        form = TimetableImageForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                catalog.replace_timetable_image(request.user, route.pk, form.cleaned_data["image"])
            except (OperationalError, OSError, ShuttleRoute.DoesNotExist):
                form.add_error(None, "图片未保存，请稍后重试。")
            else:
                messages.success(request, "官方时刻表图片已更新。")
                return redirect("shuttle:ops_timetable")
    else:
        form = TimetableImageForm()
    return render(request, "shuttle/timetable_image_upload.html", {"form": form, "route": route})


@operator_only
@require_safe
def trip_list(request):
    form = DateTripFilterForm(request.GET or None)
    filters = form.cleaned_data if form.is_valid() else {}
    trips = queries.trips_with_counts().filter(
        queries.DISPLAY_ROUTES if filters.get("archived_timetables") else queries.RESERVABLE_TRIPS,
    )
    if form.is_valid():
        if day := form.cleaned_data["date"]:
            trips = trips.filter(operating_date=day)
        if kind := form.cleaned_data["kind"]:
            trips = trips.filter(route__kind=kind)
        for field in ("source", "status"):
            if value := form.cleaned_data[field]:
                trips = trips.filter(**{field: value})
    return render(request, "shuttle/ops_list.html", {
        "trips": trips, "filter_form": form,
        "generate_form": GenerateTripsForm(initial={"start": timezone.localdate(), "days": 30}),
    })


@operator_only
@require_safe
def preview(request):
    form = GenerateTripsForm(request.GET)
    rows = []
    if form.is_valid():
        rows = scheduling.generate_trips(actor=request.user, dry_run=True, **form.cleaned_data)
    labels = {
        "created": "可生成", "needs_attention": "待补齐", "skipped": "跳过",
        "existing": "已存在", "protected": "已保护",
    }
    for row in rows:
        row["label"] = labels[row["status"]]
    counts = Counter(row["status"] for row in rows)
    return render(request, "shuttle/preview.html", {"form": form, "rows": rows, "counts": counts})


@operator_only
@require_POST
def generate(request):
    form = GenerateTripsForm(request.POST)
    if not form.is_valid():
        return render(request, "shuttle/preview.html", {"form": form}, status=400)
    try:
        rows = scheduling.generate_trips(actor=request.user, **form.cleaned_data)
    except (ValidationError, OperationalError) as exc:
        form.add_error(None, error_message(exc))
        return render(request, "shuttle/preview.html", {"form": form}, status=409)
    counts = Counter(row["status"] for row in rows)
    messages.success(request, f"新增 {counts['created'] + counts['needs_attention']} 趟，其中待补齐 "
                     f"{counts['needs_attention']} 趟，已有或受保护 {counts['existing'] + counts['protected']} 趟。")
    return redirect("shuttle:ops_trips")


@operator_only
@require_http_methods(["GET", "POST"])
def new_trip(request):
    form = TemporaryTripForm(
        request.POST if request.method == "POST" else None,
        initial={"request_id": uuid4(), "operating_date": timezone.localdate()},
    )
    quote = None
    boarding = None
    if request.method == "POST" and form.is_valid():
        route = form.cleaned_data["route"]
        item = route.route_stops.select_related("stop").filter(sequence=route.boarding_sequence).first()
        boarding = form.cleaned_data["boarding_address"] or (item.stop.address_hint if item else "")
        quote, _ = scheduling.route_fare_snapshot(form.cleaned_data["route"], timezone.localdate())
        if quote is None:
            form.add_error("route", "请先配置线路当前默认票价。")
        elif request.POST.get("action") in ("confirm", "publish") and form.cleaned_data["expected_fare_cents"] is not None:
            try:
                with transaction.atomic():
                    trip = scheduling.create_temporary_trip(request.user, **form.cleaned_data)
                    if request.POST.get("action") == "publish":
                        trip = scheduling.publish_trip(request.user, trip.pk)
            except (ValidationError, OperationalError) as exc:
                form.add_error(None, error_message(exc))
            else:
                messages.success(request, "接驳班次已发布。" if trip.status == trip.Status.PUBLISHED else "临时班次草稿已保存。")
                return redirect("shuttle:ops_trip_detail", trip_id=trip.pk)
        else:
            data = request.POST.copy()
            data["expected_fare_cents"] = quote
            form = TemporaryTripForm(data)
    return render(request, "shuttle/temporary_trip.html", {"form": form, "quote": quote, "boarding": boarding})


@operator_only
@require_safe
def trip_detail(request, trip_id):
    trip = get_object_or_404(queries.trips_with_counts(), pk=trip_id)
    return _trip_page(request, trip)


def _trip_page(request, trip, *, assignment=None, status=200):
    now = timezone.now()
    draft = trip.status == trip.Status.DRAFT
    future = trip.departure_at > now
    return render(request, "shuttle/ops_detail.html", {
        "trip": trip,
        "assignment": assignment if assignment is not None else HubDraftForm(initial={
            "capacity": trip.capacity or 50, "plate": trip.plate_snapshot,
            "boarding_address": next((s.address_hint_snapshot for s in trip.trip_stops.all()
                                      if s.is_booking_boarding_stop), ""),
        }),
        "bookings": queries.trip_bookings(trip),
        "publication_issues": scheduling.publication_issues(trip, now) if draft else [],
        "can_refresh": draft and future and trip.plan_id and not trip.bookings.exists(),
        "can_assign": draft and future and trip.supports_reservations and not trip.bookings.exists(),
        "can_cancel": future,
        "can_complete": not future,
    }, status=status)


@operator_only
@require_POST
def trip_action(request, trip_id, action):
    handlers = {
        "publish": scheduling.publish_trip,
        "refresh": scheduling.refresh_draft,
        "cancel": lambda actor, pk: scheduling.close_trip(actor, pk, cancel=True),
        "complete": lambda actor, pk: scheduling.close_trip(actor, pk, cancel=False),
    }
    if action not in ("configure", "configure-publish") and action not in handlers:
        raise Http404
    trip = get_object_or_404(queries.trips_with_counts(), queries.RESERVABLE_TRIPS, pk=trip_id)
    try:
        if action in ("configure", "configure-publish"):
            form = HubDraftForm(request.POST)
            if not form.is_valid():
                return _trip_page(request, trip, assignment=form, status=400)
            with transaction.atomic():
                scheduling.configure_hub_draft(request.user, trip_id, **form.cleaned_data)
                if action == "configure-publish":
                    scheduling.publish_trip(request.user, trip_id)
        else:
            handlers[action](request.user, trip_id)
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "班次操作已完成。")
    return redirect("shuttle:ops_trip_detail", trip_id=trip_id)


@operator_only
@require_safe
def booking_list(request, trip_id):
    trip = get_object_or_404(queries.trips_with_counts(), queries.RESERVABLE_TRIPS, pk=trip_id)
    form = BookingFilterForm(request.GET)
    records = queries.trip_bookings(trip)
    if not form.is_valid():
        records = records.none()
    elif form.cleaned_data["status"]:
        records = records.filter(status=form.cleaned_data["status"])
    return render(request, "shuttle/ops_bookings.html", {
        "trip": trip, "filter_form": form, "bookings": records,
    })
