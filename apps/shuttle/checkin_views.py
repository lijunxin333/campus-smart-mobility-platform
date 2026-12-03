# 文件用途：接驳现场二维码、学生自主签到及乘客名单
# 所属模块：班车管理
# 架构层次：表示层

from base64 import b64encode
from urllib.parse import urlencode

import qrcode
from qrcode.image.svg import SvgPathFillImage
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.decorators import operator_only, student_only
from config.http import error_message

from .forms import OnsiteCheckInForm
from .models import ShuttleBooking, ShuttleTrip
from .queries import RESERVABLE_TRIPS, trip_bookings, trips_with_counts
from .services import checkin


@operator_only
@never_cache
@require_safe
def checkin_trip(request, trip_id):
    trip = get_object_or_404(
        trips_with_counts(), RESERVABLE_TRIPS, pk=trip_id,
    )
    now = timezone.now()
    can_issue = checkin.can_issue_code(trip, now)
    qr_image, scan_url = "", ""
    if can_issue and trip.onsite_checkin_code:
        target = reverse("shuttle:onsite_checkin", args=[trip.pk])
        scan_url = request.build_absolute_uri(target + "?" + urlencode({"code": trip.onsite_checkin_code}))
        image = qrcode.make(scan_url, image_factory=SvgPathFillImage)
        qr_image = "data:image/svg+xml;base64," + b64encode(image.to_string()).decode("ascii")
    return render(request, "shuttle/checkin.html", {
        "trip": trip, "can_issue": can_issue, "qr_image": qr_image, "scan_url": scan_url,
        "attendance_closed": trip.departure_at <= now or trip.status == ShuttleTrip.Status.COMPLETED,
        "checkin_rate": round(100 * trip.checked_in_count / trip.confirmed_count, 1) if trip.confirmed_count else None,
        "bookings": trip_bookings(trip).filter(status=ShuttleBooking.Status.CONFIRMED),
    })


@operator_only
@never_cache
@require_POST
def issue_onsite_code(request, trip_id):
    get_object_or_404(ShuttleTrip, pk=trip_id)
    try:
        checkin.issue_onsite_code(request.user, trip_id, rotate=request.POST.get("action") == "rotate")
    except (ValidationError, OperationalError) as exc:
        messages.error(request, error_message(exc))
    else:
        messages.success(request, "现场签到二维码已准备好。")
    return redirect("shuttle:checkin_trip", trip_id=trip_id)


@student_only
@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def onsite_checkin(request, trip_id):
    trip = get_object_or_404(
        ShuttleTrip.objects.select_related("route"), RESERVABLE_TRIPS, pk=trip_id,
    )
    reservation = trip.bookings.filter(student=request.user, status=ShuttleBooking.Status.CONFIRMED).first()
    if reservation is None:
        raise PermissionDenied("你没有该班次的有效确认预约。")
    form = OnsiteCheckInForm(
        request.POST if request.method == "POST" else None,
        initial={"code": request.GET.get("code", "")[:16]},
    )
    status = 200
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                record = checkin.self_check_in(request.user, trip.pk, **form.cleaned_data)
            except (ValidationError, OperationalError) as exc:
                form.add_error(None, error_message(exc))
                status = 409
            else:
                messages.success(request, "乘车签到成功。")
                return redirect("shuttle:booking_detail", booking_id=record.booking_id)
    return render(request, "shuttle/onsite_checkin.html", {
        "trip": trip, "form": form, "reservation": reservation,
        "checkin_open": checkin.is_checkin_open(trip, timezone.now()),
    }, status=status)
