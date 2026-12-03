# 文件用途：班车预约状态标签和人民币金额模板过滤器
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：将以分保存的金额格式化为页面显示的元金额，供票价和车费模板复用。将班车服务的预约状态提供给模板。

from decimal import Decimal

from django import template
from django.utils import timezone

from ..services.booking import student_service_state

register = template.Library()


@register.filter
def yuan(cents):
    if cents is None:
        return "待定"
    return f"¥{Decimal(cents) / 100:.2f}"


@register.simple_tag
def shuttle_state(trip, now=None):
    return student_service_state(trip, now or timezone.now())
