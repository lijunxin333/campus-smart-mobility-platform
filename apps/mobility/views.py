# 文件用途：出行首页与个人中心视图
# 所属模块：综合出行
# 架构层次：表示层
# 主要职责：校验查询条件并展示班车、拼车结果，为学生加载个人出行记录及其筛选状态。

from urllib.parse import urlencode

from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.accounts.decorators import student_only
from apps.accounts.roles import Role
from apps.accounts.services import has_role

from . import queries
from .forms import HistoryFilterForm, PlaceSearchForm


@never_cache
@require_safe
def home(request):
    context = {}
    if has_role(request.user, Role.STUDENT):
        form = PlaceSearchForm(request.GET)
        context["travel_form"] = form
        valid = form.is_valid()
        context.update(queries.home_shuttle_summary(request.user, form.cleaned_data["date"] if valid else None))
        if valid:
            filters = form.cleaned_data
            shuttle, carpool = queries.travel_options(**filters)
            context.update({
                "shuttle_trips": shuttle[:6], "carpool_trips": carpool[:6],
                "search_query": urlencode({key: value for key, value in filters.items() if value}),
            })
    return render(request, "mobility/home.html", context)


@student_only
@never_cache
@require_safe
def my_trips(request):
    form = HistoryFilterForm(request.GET)
    history = queries.personal_history(request.user, **form.cleaned_data) if form.is_valid() else {}
    return render(request, "mobility/me.html", {"filter_form": form, **history})
