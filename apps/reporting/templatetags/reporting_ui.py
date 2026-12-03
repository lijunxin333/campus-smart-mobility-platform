# 文件用途：运营模板统计标签
# 所属模块：运营统计
# 架构层次：表示层
# 主要职责：合计已结束班次的未签到人数，供工作台页面展示。

from django import template

from apps.shuttle.models import ShuttleTrip

register = template.Library()


@register.filter
def completed_trip_misses(trips):
    """Summarize the existing per-trip missed count for display only."""
    return sum(trip.missed_count for trip in trips if trip.status == ShuttleTrip.Status.COMPLETED)
