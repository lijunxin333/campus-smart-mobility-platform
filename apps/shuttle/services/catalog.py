# 文件用途：线路站序与票价规则
# 所属模块：班车管理
# 架构层次：业务逻辑层
# 主要职责：校验上车下车站及站序，检查票价有效期重叠，授权保存票价并记录变更。

from uuid import uuid4
from pathlib import PurePosixPath

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.roles import Role
from apps.accounts.services import require_role

from .. import repositories
from ..models import ShuttleRoute


def replace_timetable_image(actor, route_id, image):
    require_role(actor, Role.SHUTTLE_ADMIN)
    saved = ""
    field = ShuttleRoute._meta.get_field("timetable_image")
    storage = field.storage
    try:
        with transaction.atomic():
            route = ShuttleRoute.objects.get(pk=route_id, is_active=True,
                                              kind__in=(ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE))
            previous = route.timetable_image.name
            name = uuid4().hex + PurePosixPath(image.name).suffix
            route.timetable_image.save(name, image, save=False)
            saved = route.timetable_image.name
            route.save(update_fields=["timetable_image"])
            repositories.log_shuttle_change(actor, route, "replace_timetable_image")
            if previous:
                transaction.on_commit(lambda: storage.delete(previous), robust=True)
    except Exception:
        if saved:
            storage.delete(saved)
        raise


def validate_route_stops(route, stops):
    ordered = sorted(stops, key=lambda item: item.sequence)
    by_sequence = {item.sequence: item for item in ordered}
    boarding = by_sequence.get(route.boarding_sequence)
    alighting = by_sequence.get(route.alighting_sequence)
    if len(by_sequence) != len(ordered):
        raise ValidationError("同一线路的站点顺序不能重复。")
    if boarding is None or not boarding.allows_boarding:
        raise ValidationError("请指定允许上车的站点顺序。")
    if alighting is None or not alighting.allows_alighting:
        raise ValidationError("请指定允许下车的站点顺序。")
    if boarding.sequence >= alighting.sequence:
        raise ValidationError("下车站必须在上车站之后。")
    if any(
        following.arrival_offset_minutes < previous.arrival_offset_minutes + previous.dwell_minutes
        for previous, following in zip(ordered, ordered[1:])
    ):
        raise ValidationError("下一站的到达时间不能早于上一站离开时间。")
    return ordered


def route_timing_verified(route, ordered_stops):
    return (
        route.timings_confirmed and len(ordered_stops) >= 2
        and ordered_stops[-1].arrival_offset_minutes > ordered_stops[0].arrival_offset_minutes
    )


def validate_fare_period(fare):
    if fare.route_id and fare.effective_from and repositories.overlapping_fares(fare).exists():
        raise ValidationError("同一线路的票价有效期不能重叠。请先结束上一条票价。")


@transaction.atomic
def save_fare(actor, fare):
    require_role(actor, Role.SHUTTLE_ADMIN)
    fare.updated_by = actor
    fare.full_clean()
    validate_fare_period(fare)
    previous = type(fare).objects.filter(pk=fare.pk).values("amount_cents", "effective_until").first()
    fare.save()
    repositories.log_shuttle_change(actor, fare, "save_route_fare", before={
        "amount_cents": previous["amount_cents"],
        "effective_until": str(previous["effective_until"] or ""),
    } if previous else {}, after={
        "amount_cents": fare.amount_cents, "effective_from": str(fare.effective_from),
        "effective_until": str(fare.effective_until or ""),
    })
