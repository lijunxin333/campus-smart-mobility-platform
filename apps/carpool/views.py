# 文件用途：学生拼车页面与操作入口
# 所属模块：学生拼车
# 架构层次：表示层
# 主要职责：展示查询、详情和个人记录，处理发布、申请、审核、撤回及行程收尾请求。

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.decorators import student_only
from config.http import error_message

from . import exchange, queries, services
from .forms import ExchangeMessageForm, PublishTripForm, TripSearchForm
from .models import CarpoolApplication, CarpoolTrip


@student_only
@require_safe
def trip_list(request):
    form = TripSearchForm(request.GET)
    trips = queries.search_open_trips(**form.cleaned_data) if form.is_valid() else ()
    return render(request, "carpool/list.html", {"filter_form": form, "trips": trips})


@student_only
@require_http_methods(["GET", "POST"])
def publish_trip(request):
    form = PublishTripForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            trip = services.publish(request.user, **form.cleaned_data)
        except (ValidationError, OperationalError) as exc:
            form.add_error(None, error_message(exc))
        else:
            return redirect("carpool:trip_detail", trip_id=trip.pk)
    return render(request, "carpool/publish.html", {"form": form})


@student_only
@never_cache
@require_safe
def trip_detail(request, trip_id):
    trip = get_object_or_404(queries.trips_with_availability(), pk=trip_id)
    now = timezone.now()
    owner = request.user.pk == trip.publisher_id
    application = queries.applicant_record(trip, request.user)
    open_for_applications = trip.status == CarpoolTrip.Status.OPEN and trip.departure_at > now
    if not open_for_applications and not (owner or application):
        raise Http404
    can_access_exchange = exchange.can_view(trip, request.user, application)
    contacts = ()
    if can_access_exchange and trip.status == CarpoolTrip.Status.OPEN:
        contacts = exchange.contact_members(request.user, trip.pk)
    return render(request, "carpool/detail.html", {
        "trip": trip, "owner": owner, "my_application": application,
        "open_for_applications": open_for_applications,
        "can_access_exchange": can_access_exchange, "contacts": contacts,
        "applications": queries.publisher_applications(trip) if owner else (),
    })


@student_only
@never_cache
@require_safe
def my_trips(request):
    return render(request, "carpool/my_trips.html", {
        "published": queries.published_history(request.user),
        "applications": queries.application_history(request.user),
    })


@student_only
@require_POST
def apply_to_trip(request, trip_id):
    get_object_or_404(CarpoolTrip, pk=trip_id)
    try:
        services.apply(request.user, trip_id)
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "已提交申请，等待发起人确认。")
    return redirect("carpool:trip_detail", trip_id=trip_id)


@student_only
@require_POST
def act_on_application(request, application_id, action):
    if action not in ("confirm", "reject", "withdraw"):
        raise Http404
    application = get_object_or_404(CarpoolApplication, pk=application_id)
    try:
        if action == "withdraw":
            services.withdraw(request.user, application_id)
        else:
            services.review(request.user, application_id, confirm=action == "confirm")
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "申请状态已更新。")
    return redirect("carpool:trip_detail", trip_id=application.trip_id)


@student_only
@require_POST
def close_trip(request, trip_id, action):
    if action not in ("cancel", "complete"):
        raise Http404
    get_object_or_404(CarpoolTrip, pk=trip_id)
    try:
        services.close_trip(request.user, trip_id, complete=action == "complete")
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "行程状态已更新。")
    return redirect("carpool:trip_detail", trip_id=trip_id)


@student_only
@never_cache
@sensitive_post_parameters("content")
@require_http_methods(["GET", "POST"])
def trip_exchange(request, trip_id):
    get_object_or_404(CarpoolTrip, pk=trip_id)
    data = exchange.conversation(request.user, trip_id, request.GET.get("page"))
    form = ExchangeMessageForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        status = 400
        if not data["can_send"]:
            form.add_error(None, "该行程已关闭，只能查看历史留言。")
            status = 409
        elif form.is_valid():
            try:
                exchange.send_message(request.user, trip_id, form.cleaned_data["content"])
            except ValidationError as exc:
                form.add_error(None, exc)
                status = 409
            except OperationalError as exc:
                form.add_error(None, error_message(exc))
                status = 409
            else:
                return redirect("carpool:trip_exchange", trip_id=trip_id)
    return render(request, "carpool/exchange.html", {**data, "form": form}, status=status)
