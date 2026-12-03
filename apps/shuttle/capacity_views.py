# 文件用途：动态运力与增班视图
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：接收线路、日期和时段条件，展示运力建议，处理确认增班及表单错误反馈。

from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe

from .forms import CapacityAddForm, CapacityFilterForm
from config.http import error_message
from apps.accounts.decorators import operator_only
from .services import capacity


def _capacity_page(request, filter_form, result=None, add_form=None, *, status=200):
    return render(request, "shuttle/capacity.html", {
        "filter_form": filter_form, "result": result,
        "window": filter_form.window() if result is not None else None,
        "add_form": add_form,
    }, status=status)


@operator_only
@require_safe
def capacity_overview(request):
    form = CapacityFilterForm(request.GET or None, initial={"operating_date": timezone.localdate()})
    if not form.is_valid():
        return _capacity_page(request, form)
    window = form.window()
    result = capacity.estimate(request.user, window, form.cleaned_data["vehicle_capacity"])
    add_form = None
    if result["shortage"]:
        add_form = CapacityAddForm(initial={
            **form.cleaned_data, "direction": window.resolved_direction,
            "capacity": form.cleaned_data["vehicle_capacity"], "request_id": uuid4(),
        })
    return _capacity_page(request, form, result, add_form)


@operator_only
@require_POST
def add_capacity_trip(request):
    add_form = CapacityAddForm(request.POST)
    filter_form = CapacityFilterForm(request.POST)
    result = None
    if filter_form.is_valid():
        result = capacity.estimate(
            request.user, filter_form.window(), filter_form.cleaned_data["vehicle_capacity"],
        )
    if add_form.is_valid():
        try:
            trip = capacity.add_trip(
                request.user, add_form.window(),
                **{field: add_form.cleaned_data[field] for field in ("departure_time", "capacity", "request_id")},
            )
        except (ValidationError, OperationalError) as exc:
            add_form.add_error(None, error_message(exc))
        else:
            messages.success(request, f"增班 {trip.display_code} 已发布，原班次候补保持原有顺序。")
            summary = {
                key: getattr(add_form.cleaned_data[key], "pk", add_form.cleaned_data[key])
                for key in CapacityFilterForm.base_fields
            }
            return redirect(f"{reverse('shuttle:capacity_overview')}?{urlencode(summary)}")
    return _capacity_page(request, filter_form, result, add_form, status=400)
