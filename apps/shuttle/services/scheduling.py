# 文件用途：周期排班与班次生命周期
# 所属模块：班车管理
# 架构层次：业务逻辑层
# 主要职责：应用周期计划与日期例外，生成或刷新班次快照，校验车辆占用，并处理分配、发布、取消与结束。

from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import has_role, require_role

from .. import repositories
from ..models import ScheduleException, SchedulePlan, ShuttleBooking, ShuttleTrip, TripStop, Vehicle
from .catalog import route_timing_verified, validate_route_stops
from .seat_limits import HUB_SEAT_LIMIT, vehicle_seat_limit


TURNAROUND_MINUTES = 15
WORKDAY_MASK = 0b0011111
WEEKEND_MASK = 0b1100000


def _departure(day, clock):
    return timezone.make_aware(datetime.combine(day, clock), timezone.get_default_timezone())


def _occurrence(plan, day):
    if not plan.is_active or not plan.route.is_active or day < plan.effective_from:
        return None
    if not (plan.route.is_timetable_only or plan.route.supports_reservations):
        return None
    if plan.effective_until and day > plan.effective_until:
        return None
    exceptions = ScheduleException.objects.filter(operating_date=day)
    override = exceptions.filter(plan=plan).first()
    if override:
        if override.action == ScheduleException.Action.SUSPEND:
            return None
    else:
        calendar = exceptions.filter(plan__isnull=True).values_list("action", flat=True).first()
        if calendar == ScheduleException.Action.SUSPEND:
            return None
        if calendar == ScheduleException.Action.WEEKEND:
            if plan.weekday_mask != WEEKEND_MASK:
                return None
        elif not plan.weekday_mask & (1 << day.weekday()):
            return None
    return override or True


def route_fare_snapshot(route, creation_date):
    fare = repositories.fares_on(route.pk, creation_date).first()
    return (fare.amount_cents, ShuttleTrip.FareSource.ROUTE) if fare else (None, "")


def _draft(route, day, clock, lead_hours):
    if not route.is_active or lead_hours < 1:
        raise ValidationError("请使用启用的线路，预约提前时间至少一小时。")
    stops = validate_route_stops(route, list(route.route_stops.select_related("stop")))
    if not all(item.stop.is_active for item in stops):
        raise ValidationError("线路包含已停用的站点。")
    departure = _departure(day, clock)
    last_stop = stops[-1]
    draft = ShuttleTrip(
        route=route,
        operating_date=day,
        departure_at=departure,
        vehicle_release_at=departure + timedelta(
            minutes=last_stop.arrival_offset_minutes + last_stop.dwell_minutes + TURNAROUND_MINUTES
        ),
        booking_opens_at=departure - timedelta(hours=lead_hours),
        booking_closes_at=departure,
        timetable_only=route.is_timetable_only,
        timings_confirmed=(route_timing_verified(route, stops) if route.supports_reservations
                           else route.timings_confirmed),
        route_name_snapshot=route.name,
        direction_snapshot=route.direction_label,
    )
    return draft, stops


def _store_stops(trip, stops):
    TripStop.objects.bulk_create([
        TripStop(
            trip=trip, stop=item.stop, name_snapshot=item.stop.name, sequence=item.sequence,
            address_hint_snapshot=item.stop.address_hint,
            estimated_arrival_at=trip.departure_at + timedelta(minutes=item.arrival_offset_minutes),
            estimated_departure_at=trip.departure_at + timedelta(
                minutes=item.arrival_offset_minutes + item.dwell_minutes
            ),
            allows_boarding=item.allows_boarding, allows_alighting=item.allows_alighting,
            is_booking_boarding_stop=item.sequence == trip.route.boarding_sequence,
            is_booking_alighting_stop=item.sequence == trip.route.alighting_sequence,
        )
        for item in stops
    ])


def _assign(trip, vehicle, capacity=None):
    if not trip.supports_reservations:
        raise ValidationError("只有交通枢纽接驳班次需要分配预约车辆。")
    if not trip.timings_confirmed:
        raise ValidationError("请先核实线路时长并刷新班次，再分配车辆。")
    if vehicle is None or vehicle.status != Vehicle.Status.ACTIVE:
        raise ValidationError("请分配可用车辆。")
    if vehicle.is_course_demo and not trip.is_course_demo:
        raise ValidationError("课程演示车辆不能分配给正式班次。")
    if trip.plan_id and trip.plan.required_vehicle_kind and vehicle.kind != trip.plan.required_vehicle_kind:
        raise ValidationError("车辆类型不符合计划要求。")
    driver = vehicle.default_driver
    if driver is None or not driver.is_active:
        raise ValidationError("车辆尚未配置有效司机。")
    if not driver.user_id or not has_role(driver.user, Role.DRIVER):
        raise ValidationError("默认司机需要关联启用的司机账号。")
    if repositories.vehicle_conflicts(
        vehicle.pk, trip.departure_at, trip.vehicle_release_at, exclude_trip=trip.pk,
    ).exists():
        raise ValidationError("车辆占用时段冲突（含周转时间）。")
    limit = vehicle_seat_limit(trip.route, vehicle.passenger_capacity)
    seats = limit if capacity is None else capacity
    if not 1 <= seats <= limit:
        raise ValidationError(f"班次容量必须介于 1 和 {limit} 人之间。")
    if trip.pk and repositories.confirmed_bookings(trip).count() > seats:
        raise ValidationError("班次容量不能低于已确认预约人数。")
    trip.vehicle = vehicle
    trip.driver = driver
    trip.capacity = seats
    trip.plate_snapshot = vehicle.plate_number
    trip.driver_name_snapshot = driver.name


def _scheduled_draft(plan, day, occurrence, *, now):
    override = occurrence if isinstance(occurrence, ScheduleException) else None
    clock = (override.departure_time_override if override else None) or plan.departure_time
    draft, stops = _draft(plan.route, day, clock, plan.booking_lead_hours)
    draft.code = f"S-{plan.pk}-{day.isoformat()}"
    draft.source = ShuttleTrip.Source.SCHEDULED
    draft.plan = plan
    draft.plan_revision = plan.revision
    draft.audience = plan.audience
    draft.fare_cents, draft.fare_source = route_fare_snapshot(plan.route, timezone.localdate(now))
    draft.capacity = HUB_SEAT_LIMIT
    warnings = []
    if draft.fare_cents is None:
        warnings.append("该日无有效票价。")
    return draft, stops, warnings


def _generate_one(plan_id, day, now, *, dry_run):
    plan = SchedulePlan.objects.select_related(
        "route", "route__origin_campus", "route__destination_campus",
    ).get(pk=plan_id)
    occurrence = _occurrence(plan, day)
    existing = ShuttleTrip.objects.filter(plan_id=plan_id, operating_date=day).first()
    if existing:
        protected = existing.status != ShuttleTrip.Status.DRAFT or existing.bookings.exists()
        explanation = "已有记录，保留原快照"
        if not occurrence:
            explanation = "当前规则停运，已有班次需主管单独处理"
        return ("protected" if protected else "existing", explanation)
    if not occurrence:
        return "skipped", "非运行日或已停运"
    override_time = occurrence.departure_time_override if isinstance(occurrence, ScheduleException) else None
    if _departure(day, override_time or plan.departure_time) <= now:
        return "skipped", "发车时间已过"
    try:
        draft, stops, warnings = _scheduled_draft(plan, day, occurrence, now=now)
    except ValidationError as exc:
        return "skipped", "；".join(exc.messages)
    if not dry_run:
        draft.save()
        _store_stops(draft, stops)
    return "needs_attention" if warnings else "created", "；".join(warnings)


def generate_trips(*, start=None, days=30, dry_run=False, actor=None, now=None, plan_ids=None):
    if actor is not None:
        require_role(actor, Role.SHUTTLE_ADMIN)
    if not 1 <= days <= 30:
        raise ValidationError("生成范围为 1 至 30 天。")
    now = now or timezone.now()
    start = start or timezone.localdate(now)
    plans = SchedulePlan.objects.filter(is_active=True, route__kind="hub", route__timetable_only=False)
    if plan_ids is not None:
        plans = plans.filter(pk__in=plan_ids)
    plan_rows = list(plans.order_by("code").values_list("pk", "code"))
    rows = []
    for day_offset in range(days):
        day = start + timedelta(days=day_offset)
        for plan_id, code in plan_rows:
            args = (plan_id, day, now)
            options = {"dry_run": dry_run}
            if dry_run:
                status, message = _generate_one(*args, **options)
            else:
                with transaction.atomic():
                    status, message = _generate_one(*args, **options)
            rows.append({"date": day, "plan": code, "status": status, "message": message})
    return rows


@transaction.atomic
def create_temporary_trip(actor, *, route, operating_date, departure_time, request_id,
                          vehicle=None, capacity=None, booking_lead_hours=48, now=None,
                          expected_fare_cents=None, boarding_address="", plate=""):
    require_role(actor, Role.SHUTTLE_ADMIN)
    if request_id is None:
        raise ValidationError("缺少临时班次提交号。")
    existing = repositories.find_temporary_trip(request_id)
    if existing is not None:
        if existing.route_id != route.pk or existing.departure_at != _departure(operating_date, departure_time):
            raise ValidationError("该提交已用于另一趟班次，请重新打开表单。")
        return existing
    route = type(route).objects.get(pk=route.pk)
    now = now or timezone.now()
    trip, stops = _draft(route, operating_date, departure_time, booking_lead_hours)
    if not trip.supports_reservations:
        raise ValidationError("只有交通枢纽接驳车可创建日期班次，请到周时刻表维护通勤和实践。")
    if trip.departure_at <= now:
        raise ValidationError("临时班次发车时间必须晚于当前时间。")
    trip.code = f"T-{request_id.hex}"
    trip.source = ShuttleTrip.Source.TEMPORARY
    trip.temporary_request_id = request_id
    fare_day = timezone.localdate(now)
    trip.fare_cents, trip.fare_source = route_fare_snapshot(route, fare_day)
    if expected_fare_cents is not None and expected_fare_cents != trip.fare_cents:
        raise ValidationError("线路默认价已变化，请重新预览并确认。")
    trip.capacity = _valid_capacity(capacity if capacity is not None else HUB_SEAT_LIMIT)
    if vehicle is not None:
        _assign(trip, Vehicle.objects.get(pk=vehicle.pk), capacity)
    else:
        trip.plate_snapshot = plate.strip()
    trip.save()
    _store_stops(trip, stops)
    if boarding_address.strip():
        trip.trip_stops.filter(is_booking_boarding_stop=True).update(address_hint_snapshot=boarding_address.strip())
    repositories.log_shuttle_change(actor, trip, "create_temporary", after={
        "fare_cents": trip.fare_cents, "fare_source": trip.fare_source,
    })
    return trip


def _valid_capacity(capacity):
    if not 1 <= capacity <= HUB_SEAT_LIMIT:
        raise ValidationError("预约容量必须介于 1 和 50 人之间。")
    return capacity


@transaction.atomic
def configure_hub_draft(actor, trip_id, *, capacity, boarding_address, plate):
    require_role(actor, Role.SHUTTLE_ADMIN)
    trip = ShuttleTrip.objects.select_related("route").get(pk=trip_id)
    _before_departure(trip, None)
    if not trip.supports_reservations or trip.status != ShuttleTrip.Status.DRAFT or trip.bookings.exists():
        raise ValidationError("只有从未接受预约的接驳草稿可以调整。")
    trip.capacity = _valid_capacity(capacity)
    if trip.vehicle_id and trip.capacity > trip.vehicle.passenger_capacity:
        raise ValidationError("容量超过该历史关联车辆的核定座位。")
    trip.plate_snapshot = plate.strip()
    boarding = trip.trip_stops.filter(is_booking_boarding_stop=True).first()
    if boarding is None:
        raise ValidationError("缺少上车站，请核对线路站点并刷新草稿。")
    boarding.address_hint_snapshot = boarding_address.strip()
    boarding.save(update_fields=["address_hint_snapshot"])
    trip.save(update_fields=["capacity", "plate_snapshot"])
    repositories.log_shuttle_change(actor, trip, "configure_hub_draft", after={"capacity": trip.capacity})
    return trip


def _before_departure(trip, now):
    if trip.departure_at <= (now or timezone.now()):
        raise ValidationError("班次已到发车时间。")


@transaction.atomic
def refresh_draft(actor, trip_id, *, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    trip = ShuttleTrip.objects.get(pk=trip_id)
    _before_departure(trip, now)
    if trip.status != ShuttleTrip.Status.DRAFT or trip.bookings.exists() or not trip.plan_id:
        raise ValidationError("只可刷新无预约的周期班次草稿。")
    occurrence = _occurrence(trip.plan, trip.operating_date)
    if not occurrence:
        raise ValidationError("新规则不再开行，请取消原草稿。")
    # Rebuild against current configuration and exclude the draft's own allocation.
    override = occurrence if isinstance(occurrence, ScheduleException) else None
    clock = (override.departure_time_override if override else None) or trip.plan.departure_time
    new, stops = _draft(trip.plan.route, trip.operating_date, clock, trip.plan.booking_lead_hours)
    _before_departure(new, now)
    new.pk = trip.pk
    new.plan = trip.plan
    refresh_fields = (
        "route", "departure_at", "vehicle_release_at", "booking_opens_at", "booking_closes_at",
        "route_name_snapshot", "direction_snapshot", "timetable_only", "timings_confirmed",
    )
    before = {"revision": trip.plan_revision, "departure_at": trip.departure_at.isoformat()}
    for field in refresh_fields:
        setattr(trip, field, getattr(new, field))
    trip.plan_revision = trip.plan.revision
    trip.audience = trip.plan.audience
    if trip.fare_cents is None:
        trip.fare_cents, trip.fare_source = route_fare_snapshot(trip.route, timezone.localdate(now or timezone.now()))
    trip.save()
    old_boarding = trip.trip_stops.filter(is_booking_boarding_stop=True).first()
    trip.trip_stops.all().delete()
    _store_stops(trip, stops)
    if old_boarding and old_boarding.address_hint_snapshot:
        trip.trip_stops.filter(is_booking_boarding_stop=True, stop_id=old_boarding.stop_id).update(
            address_hint_snapshot=old_boarding.address_hint_snapshot,
        )
    repositories.log_shuttle_change(actor, trip, "refresh_draft", before=before, after={
        "revision": trip.plan_revision, "departure_at": trip.departure_at.isoformat(),
    })
    return trip


@transaction.atomic
def assign_vehicle(actor, trip_id, vehicle, capacity=None, *, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    trip = ShuttleTrip.objects.get(pk=trip_id)
    _before_departure(trip, now)
    if trip.status not in (ShuttleTrip.Status.DRAFT, ShuttleTrip.Status.PUBLISHED):
        raise ValidationError("仅可为草稿或已发布班次换车。")
    before = {"plate": trip.plate_snapshot, "capacity": trip.capacity}
    _assign(trip, Vehicle.objects.get(pk=vehicle.pk), capacity)
    trip.save(update_fields=["vehicle", "driver", "capacity", "plate_snapshot", "driver_name_snapshot"])
    repositories.log_shuttle_change(
        actor, trip, "assign_vehicle", before=before,
        after={"plate": trip.plate_snapshot, "capacity": trip.capacity},
    )
    return trip


def publication_issues(trip, now):
    issues = []
    if trip.departure_at <= now:
        return ["班次已到发车时间。"]
    if not trip.route.is_active:
        issues.append("线路已停用。")
    if trip.plan_id and not _occurrence(trip.plan, trip.operating_date):
        issues.append("当前日期规则已停运，请先处理原草稿。")
    if trip.fare_cents is None or not trip.fare_source:
        issues.append("该班次缺有效票价，请配置线路票价并刷新草稿。")
    if trip.is_timetable_only:
        if not trip.timetable_only:
            issues.append("该班次仍使用旧的预约配置，请刷新草稿后发布时刻。")
        return issues
    if not trip.supports_reservations:
        return [*issues, "请选择现行三类班车线路。"]
    stops = list(trip.trip_stops.all())
    boarding = next((stop for stop in stops if stop.is_booking_boarding_stop), None)
    alighting = next((stop for stop in stops if stop.is_booking_alighting_stop), None)
    if (boarding is None or alighting is None or boarding.sequence >= alighting.sequence
            or not boarding.address_hint_snapshot.strip()):
        issues.append("缺少有效上下车站或具体上车位置。")
    if trip.capacity is None or not 1 <= trip.capacity <= HUB_SEAT_LIMIT:
        issues.append("预约容量必须介于 1 和 50 人之间。")
    return issues


@transaction.atomic
def publish_trip(actor, trip_id, *, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    trip = ShuttleTrip.objects.select_related("route", "vehicle", "driver__user", "plan__route").get(pk=trip_id)
    if trip.status == ShuttleTrip.Status.PUBLISHED:
        return trip
    if trip.status != ShuttleTrip.Status.DRAFT:
        raise ValidationError("只有草稿可以发布。")
    issues = publication_issues(trip, now or timezone.now())
    if issues:
        raise ValidationError("；".join(issues))
    trip.status = ShuttleTrip.Status.PUBLISHED
    trip.save(update_fields=["status"])
    repositories.log_shuttle_change(actor, trip, "publish")
    return trip


@transaction.atomic
def close_trip(actor, trip_id, *, cancel, now=None):
    require_role(actor, Role.SHUTTLE_ADMIN)
    now = now or timezone.now()
    trip = ShuttleTrip.objects.get(pk=trip_id)
    target = ShuttleTrip.Status.CANCELLED if cancel else ShuttleTrip.Status.COMPLETED
    if trip.status == target:
        return trip
    if cancel:
        _before_departure(trip, now)
        if trip.status not in (ShuttleTrip.Status.DRAFT, ShuttleTrip.Status.PUBLISHED):
            raise ValidationError("该班次不可取消。")
        if trip.bookings.filter(checkin__isnull=False).exists():
            raise ValidationError("已有乘客签到，不能取消班次。")
        updated = trip.bookings.filter(status__in=[
            ShuttleBooking.Status.CONFIRMED, ShuttleBooking.Status.WAITLISTED
        ]).update(status=ShuttleBooking.Status.CANCELLED, cancelled_at=now)
    else:
        if trip.status != ShuttleTrip.Status.PUBLISHED or trip.departure_at > now:
            raise ValidationError("只能结束已经发车的发布班次。")
        updated = repositories.waitlisted_bookings(trip).update(status=ShuttleBooking.Status.WAITLIST_CLOSED)
    trip.status = target
    trip.save(update_fields=["status"])
    repositories.log_shuttle_change(actor, trip, "cancel_trip" if cancel else "complete_trip",
                                    after={"bookings_updated": updated})
    return trip
