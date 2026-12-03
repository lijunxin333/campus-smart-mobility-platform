# 文件用途：班车运营仪表盘视图
# 所属模块：运营统计
# 架构层次：表示层
# 主要职责：接收统计筛选条件，调用聚合查询，将结果交给工作台模板。

from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from apps.accounts.decorators import operator_only

from .forms import OperationsFilterForm
from .queries import operations_report


@operator_only
@require_safe
def operations(request):
    form = OperationsFilterForm(request.GET or {"date": timezone.localdate()})
    summary = operations_report(**form.cleaned_data) if form.is_valid() else None
    return render(request, "reporting/dashboard.html", {"filter_form": form, "summary": summary})
