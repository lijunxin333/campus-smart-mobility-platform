# 文件用途：拼车管理与取消处置视图
# 所属模块：学生拼车
# 架构层次：表示层
# 主要职责：为系统管理员展示筛选后的行程和处置记录，验证取消原因后调用处置服务。

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST, require_safe

from apps.accounts.decorators import system_admin_only
from config.http import error_message

from . import queries, services
from .forms import ModerationFilterForm, ModerationReasonForm
from .models import CarpoolTrip


@system_admin_only
@require_safe
def trip_list(request):
    form = ModerationFilterForm(request.GET)
    trips = queries.moderation_trips(**form.cleaned_data) if form.is_valid() else ()
    return render(request, "carpool/ops/list.html", {
        "filter_form": form, "trips": trips, "recent_actions": queries.recent_moderation_actions(),
        "reason_form": ModerationReasonForm(),
    })


@system_admin_only
@require_POST
def moderate_cancel(request, trip_id):
    get_object_or_404(CarpoolTrip, pk=trip_id)
    form = ModerationReasonForm(request.POST)
    if not form.is_valid():
        messages.error(request, "请填写处置原因（1–240 字）。")
    else:
        try:
            services.moderate_cancel(request.user, trip_id, **form.cleaned_data)
        except (ValidationError, OperationalError) as exc:
            messages.error(request, error_message(exc))
        else:
            messages.success(request, "行程已取消，处置记录可在下方查看。")
    return redirect("carpool:ops_trips")
