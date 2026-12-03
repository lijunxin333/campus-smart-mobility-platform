# 文件用途：班车领域模型与数据库约束
# 所属模块：班车管理
# 架构层次：数据访问层（ORM 模型）
# 主要职责：定义线路、司机、车辆和票价，保存排班计划、班次与站点快照、预约、签到及操作日志。

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class ShuttleRoute(models.Model):
    class Kind(models.TextChoices):
        COMMUTER = "commuter", "学校通勤班车"
        HUB = "hub", "交通枢纽接驳车"
        HOLIDAY = "holiday", "节假日及特殊时段"
        PRACTICE = "practice", "实习实践专线"

    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    origin_campus = models.ForeignKey(
        "catalog.Campus", on_delete=models.PROTECT, null=True, blank=True,
        related_name="outbound_shuttle_routes"
    )
    destination_campus = models.ForeignKey(
        "catalog.Campus", on_delete=models.PROTECT, null=True, blank=True,
        related_name="inbound_shuttle_routes",
    )
    origin_region = models.CharField(max_length=100, blank=True)
    destination_region = models.CharField(max_length=100, blank=True)
    timetable_only = models.BooleanField("仅展示时刻，免预约", default=False)
    timings_confirmed = models.BooleanField("已核实运行时长和各站时刻", default=True)
    description = models.TextField(blank=True)
    timetable_image = models.ImageField("官方时刻表图片", upload_to="shuttle/timetables/", blank=True)
    boarding_sequence = models.PositiveSmallIntegerField()
    alighting_sequence = models.PositiveSmallIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        indexes = [
            models.Index(fields=["kind", "is_active"], name="route_kind_active_idx"),
            models.Index(fields=["origin_campus", "destination_campus"], name="route_direction_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(origin_campus__isnull=False) | ~Q(origin_region=""), name="route_has_origin",
            ),
            models.CheckConstraint(
                condition=Q(destination_campus__isnull=False) | ~Q(destination_region=""),
                name="route_has_destination",
            ),
            models.CheckConstraint(
                condition=Q(boarding_sequence__gt=0, alighting_sequence__gt=F("boarding_sequence")),
                name="route_valid_stop_order",
            ),
        ]

    @property
    def is_timetable_only(self):
        return self.timetable_only or self.kind in (self.Kind.COMMUTER, self.Kind.PRACTICE)

    @property
    def supports_reservations(self):
        return self.kind == self.Kind.HUB and not self.is_timetable_only

    @property
    def direction_label(self):
        destination = self.destination_campus.name if self.destination_campus_id else self.destination_region
        origin = self.origin_campus.name if self.origin_campus_id else self.origin_region
        return f"{origin} → {destination}"

    def __str__(self):
        if self.kind in (self.Kind.HUB, self.Kind.PRACTICE):
            return f"{self.name} · {self.direction_label}"
        return self.name


class RouteStop(models.Model):
    route = models.ForeignKey(ShuttleRoute, on_delete=models.PROTECT, related_name="route_stops")
    stop = models.ForeignKey("catalog.Stop", on_delete=models.PROTECT, related_name="route_stops")
    sequence = models.PositiveSmallIntegerField()
    arrival_offset_minutes = models.PositiveSmallIntegerField()
    dwell_minutes = models.PositiveSmallIntegerField(default=0)
    allows_boarding = models.BooleanField(default=False)
    allows_alighting = models.BooleanField(default=False)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["route", "sequence"], name="route_stop_unique_sequence"),
            models.CheckConstraint(condition=Q(sequence__gt=0), name="route_stop_positive_sequence"),
        ]
        indexes = [models.Index(fields=["stop", "route"], name="route_stop_reverse_idx")]


class Driver(models.Model):
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=100)
    contact = models.CharField(max_length=60, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="shuttle_driver",
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Vehicle(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "可用"
        MAINTENANCE = "maintenance", "维护中"
        INACTIVE = "inactive", "停用"

    code = models.CharField(max_length=24, unique=True)
    plate_number = models.CharField(max_length=24, unique=True)
    kind = models.CharField(max_length=40)
    passenger_capacity = models.PositiveSmallIntegerField()
    default_driver = models.ForeignKey(
        Driver, on_delete=models.PROTECT, null=True, blank=True, related_name="default_vehicles"
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    notes = models.TextField(blank=True)

    class Meta:
        indexes = [models.Index(fields=["kind", "status"], name="vehicle_kind_status_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(passenger_capacity__gt=0), name="vehicle_positive_capacity"),
        ]

    @property
    def is_course_demo(self):
        return self.code.startswith("DEMO-COURSE-")

    def __str__(self):
        return self.plate_number


class FareRule(models.Model):
    route = models.ForeignKey(ShuttleRoute, on_delete=models.PROTECT, related_name="fare_rules")
    amount_cents = models.PositiveIntegerField()
    effective_from = models.DateField()
    effective_until = models.DateField(null=True, blank=True, help_text="截止日期不含当日")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["route", "effective_from"], name="fare_unique_start"),
            models.CheckConstraint(
                condition=Q(effective_until__isnull=True) | Q(effective_until__gt=F("effective_from")),
                name="fare_valid_effective_range",
            ),
        ]


class SchedulePlan(models.Model):
    class Audience(models.TextChoices):
        STUDENT = "student", "学生班次"
        TEACHER = "teacher", "教师班次"

    audience = models.CharField("班次用途", max_length=7, choices=Audience.choices, blank=True)
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=120)
    route = models.ForeignKey(ShuttleRoute, on_delete=models.PROTECT, related_name="schedule_plans")
    weekday_mask = models.PositiveSmallIntegerField(help_text="周一为最低位，周日为第七位")
    departure_time = models.TimeField()
    effective_from = models.DateField()
    effective_until = models.DateField(null=True, blank=True, help_text="截止日期含当日")
    default_vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, null=True, blank=True)
    required_vehicle_kind = models.CharField(max_length=40, blank=True)
    default_fare_cents = models.PositiveIntegerField(null=True, blank=True)
    booking_lead_hours = models.PositiveSmallIntegerField(default=48)
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [models.Index(fields=["route", "is_active"], name="plan_route_active_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(weekday_mask__lte=127) & (Q(is_active=False) | Q(weekday_mask__gt=0)),
                name="plan_valid_weekday_mask",
            ),
            models.CheckConstraint(
                condition=Q(effective_until__isnull=True) | Q(effective_until__gte=F("effective_from")),
                name="plan_valid_effective_range",
            ),
            models.CheckConstraint(condition=Q(revision__gt=0), name="plan_positive_revision"),
        ]

    @property
    def running_days(self):
        if self.weekday_mask == 31:
            return "周一至周五"
        if self.weekday_mask == 96:
            return "周六、周日"
        return "、".join(f"周{day}" for index, day in enumerate("一二三四五六日")
                        if self.weekday_mask & (1 << index))

    def __str__(self):
        return self.name


class ScheduleException(models.Model):
    class Scope(models.TextChoices):
        CAMPUS_WIDE = "campus_wide", "全校"
        PLAN = "plan", "指定计划"

    class Action(models.TextChoices):
        SUSPEND = "suspend", "停运"
        OPERATE = "operate", "开行"
        WEEKEND = "weekend", "使用休息日计划"

    operating_date = models.DateField()
    scope = models.CharField(max_length=12, choices=Scope.choices)
    plan = models.ForeignKey(
        SchedulePlan, on_delete=models.PROTECT, null=True, blank=True, related_name="exceptions"
    )
    action = models.CharField(max_length=8, choices=Action.choices)
    departure_time_override = models.TimeField(null=True, blank=True)
    vehicle_override = models.ForeignKey(Vehicle, on_delete=models.PROTECT, null=True, blank=True)
    fare_override_cents = models.PositiveIntegerField(null=True, blank=True)
    reason = models.CharField(max_length=240)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["operating_date"], condition=Q(plan__isnull=True), name="exception_unique_global_day"
            ),
            models.UniqueConstraint(
                fields=["plan", "operating_date"], condition=Q(plan__isnull=False),
                name="exception_unique_plan_day",
            ),
            models.CheckConstraint(
                condition=Q(scope="campus_wide", plan__isnull=True) | Q(scope="plan", plan__isnull=False),
                name="exception_matches_scope",
            ),
        ]


class ShuttleTrip(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "草稿"
        PUBLISHED = "published", "已发布"
        CANCELLED = "cancelled", "已取消"
        COMPLETED = "completed", "已完成"

    class Source(models.TextChoices):
        SCHEDULED = "scheduled", "周期计划"
        TEMPORARY = "temporary", "临时班次"

    class FareSource(models.TextChoices):
        ROUTE = "route", "线路票价"
        PLAN = "plan", "计划指定价"
        EXCEPTION = "exception", "日期例外价"
        MANUAL = "manual", "班次指定价"

    code = models.CharField(max_length=40, unique=True)
    route = models.ForeignKey(ShuttleRoute, on_delete=models.PROTECT, related_name="trips")
    plan = models.ForeignKey(
        SchedulePlan, on_delete=models.PROTECT, null=True, blank=True, related_name="trips"
    )
    source = models.CharField(max_length=12, choices=Source.choices)
    plan_revision = models.PositiveIntegerField(null=True, blank=True)
    temporary_request_id = models.UUIDField(null=True, blank=True, unique=True)
    operating_date = models.DateField()
    departure_at = models.DateTimeField()
    vehicle_release_at = models.DateTimeField()
    booking_opens_at = models.DateTimeField()
    booking_closes_at = models.DateTimeField()
    vehicle = models.ForeignKey(
        Vehicle, on_delete=models.PROTECT, null=True, blank=True, related_name="trips"
    )
    driver = models.ForeignKey(
        Driver, on_delete=models.PROTECT, null=True, blank=True, related_name="trips"
    )
    capacity = models.PositiveSmallIntegerField(null=True, blank=True)
    fare_cents = models.PositiveIntegerField(null=True, blank=True)
    fare_source = models.CharField(max_length=12, choices=FareSource.choices, blank=True)
    timetable_only = models.BooleanField(default=False)
    timings_confirmed = models.BooleanField(default=True)
    audience = models.CharField(max_length=7, choices=SchedulePlan.Audience.choices, blank=True)
    route_name_snapshot = models.CharField(max_length=120)
    direction_snapshot = models.CharField(max_length=240)
    plate_snapshot = models.CharField(max_length=24, blank=True)
    driver_name_snapshot = models.CharField(max_length=100, blank=True)
    onsite_checkin_code = models.CharField(max_length=16, null=True, blank=True, editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        indexes = [
            models.Index(fields=["operating_date", "route", "status", "departure_at"], name="trip_date_route_depart_idx"),
            models.Index(fields=["vehicle", "departure_at", "status"], name="trip_vehicle_depart_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "operating_date"], condition=Q(plan__isnull=False), name="trip_unique_plan_day",
            ),
            models.CheckConstraint(
                condition=(
                    Q(source="scheduled", plan__isnull=False, plan_revision__gt=0,
                      plan_revision__isnull=False, temporary_request_id__isnull=True)
                    | Q(source="temporary", plan__isnull=True, plan_revision__isnull=True,
                        temporary_request_id__isnull=False)
                ),
                name="trip_matches_source",
            ),
            models.CheckConstraint(
                condition=Q(vehicle_release_at__gt=F("departure_at")), name="trip_valid_vehicle_window",
            ),
            models.CheckConstraint(
                condition=Q(booking_opens_at__lt=F("booking_closes_at"), booking_closes_at__lte=F("departure_at")),
                name="trip_valid_booking_window",
            ),
            models.CheckConstraint(
                condition=Q(capacity__isnull=True) | Q(capacity__gt=0), name="trip_positive_capacity",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status__in=["published", "completed"])
                    | (
                        Q(fare_cents__isnull=False)
                        & ~Q(fare_source="")
                        & (Q(timetable_only=True) | Q(
                            capacity__isnull=False, capacity__gte=1, capacity__lte=50,
                        ))
                    )
                ),
                name="trip_ready_for_publication",
            ),
        ]

    @property
    def display_code(self):
        if self.source == self.Source.TEMPORARY and self.pk is not None:
            return f"T-{self.pk:06d}"
        return self.code

    @property
    def is_timetable_only(self):
        return self.timetable_only or self.route.is_timetable_only

    @property
    def supports_reservations(self):
        return self.route.supports_reservations and not self.timetable_only

    @property
    def is_course_demo(self):
        return self.route.code.startswith("DEMO-COURSE-")

    @property
    def reservation_pending(self):
        return self.supports_reservations and self.status == self.Status.DRAFT

    def __str__(self):
        return self.code


class TripStop(models.Model):
    trip = models.ForeignKey(ShuttleTrip, on_delete=models.PROTECT, related_name="trip_stops")
    stop = models.ForeignKey("catalog.Stop", on_delete=models.PROTECT, null=True, blank=True)
    name_snapshot = models.CharField(max_length=100)
    address_hint_snapshot = models.CharField(max_length=200, blank=True)
    sequence = models.PositiveSmallIntegerField()
    estimated_arrival_at = models.DateTimeField()
    estimated_departure_at = models.DateTimeField()
    allows_boarding = models.BooleanField(default=False)
    allows_alighting = models.BooleanField(default=False)
    is_booking_boarding_stop = models.BooleanField(default=False)
    is_booking_alighting_stop = models.BooleanField(default=False)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "sequence"], name="trip_stop_unique_sequence"),
            models.UniqueConstraint(
                fields=["trip"], condition=Q(is_booking_boarding_stop=True), name="trip_one_boarding_stop",
            ),
            models.UniqueConstraint(
                fields=["trip"], condition=Q(is_booking_alighting_stop=True), name="trip_one_alighting_stop",
            ),
            models.CheckConstraint(condition=Q(sequence__gt=0), name="trip_stop_positive_sequence"),
            models.CheckConstraint(
                condition=Q(estimated_departure_at__gte=F("estimated_arrival_at")),
                name="trip_stop_valid_times",
            ),
            models.CheckConstraint(
                condition=(
                    (Q(is_booking_boarding_stop=False) | Q(allows_boarding=True))
                    & (Q(is_booking_alighting_stop=False) | Q(allows_alighting=True))
                ),
                name="trip_stop_valid_booking_flags",
            ),
        ]


class ShuttleBooking(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "已确认"
        WAITLISTED = "waitlisted", "候补"
        CANCELLED = "cancelled", "已取消"
        WAITLIST_CLOSED = "waitlist_closed", "候补失效"

    trip = models.ForeignKey(ShuttleTrip, on_delete=models.PROTECT, related_name="bookings")
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="shuttle_bookings"
    )
    boarding_stop = models.ForeignKey(TripStop, on_delete=models.PROTECT, related_name="boarding_bookings")
    alighting_stop = models.ForeignKey(TripStop, on_delete=models.PROTECT, related_name="alighting_bookings")
    status = models.CharField(max_length=16, choices=Status.choices)
    requested_at = models.DateTimeField(auto_now_add=True)
    waitlisted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    fare_snapshot_cents = models.PositiveIntegerField(null=True, blank=True)
    checkin_code = models.CharField(max_length=40, unique=True, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["trip", "status", "waitlisted_at", "id"], name="booking_trip_waitlist_idx"),
            models.Index(fields=["student", "status"], name="booking_student_status_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["trip", "student"], name="booking_one_student_per_trip"),
            models.CheckConstraint(
                condition=(
                    ~Q(status="confirmed") | Q(confirmed_at__isnull=False, fare_snapshot_cents__isnull=False)
                ),
                name="booking_confirmed_has_fare",
            ),
            models.CheckConstraint(
                condition=~Q(status="waitlisted") | Q(waitlisted_at__isnull=False),
                name="booking_waitlisted_has_time",
            ),
            models.CheckConstraint(
                condition=~Q(boarding_stop=F("alighting_stop")), name="booking_distinct_stops",
            ),
        ]


class ShuttleCheckIn(models.Model):
    class Method(models.TextChoices):
        CAMPUS_ID = "campus_id", "校园证件"
        SIGNED_IN_PAGE = "signed_in_page", "本人登录页"
        SELF_SCAN = "self_scan", "学生现场自主签到"

    booking = models.OneToOneField(
        ShuttleBooking, on_delete=models.PROTECT, related_name="checkin"
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="shuttle_checkins"
    )
    verified_at = models.DateTimeField(auto_now_add=True)
    verification_method = models.CharField(max_length=16, choices=Method.choices)


class OperationLog(models.Model):
    class Domain(models.TextChoices):
        SHUTTLE = "shuttle", "班车"
        CARPOOL = "carpool", "拼车"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="mobility_operations",
    )
    domain = models.CharField(max_length=12, choices=Domain.choices)
    object_type = models.CharField(max_length=40)
    object_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=40)
    occurred_at = models.DateTimeField(auto_now_add=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["domain", "object_type", "object_id", "occurred_at"], name="oplog_object_time_idx"),
            models.Index(fields=["actor", "occurred_at"], name="oplog_actor_time_idx"),
        ]


class ShuttleDriverCheckIn(models.Model):
    trip = models.OneToOneField(ShuttleTrip, on_delete=models.PROTECT, related_name="driver_checkin")
    driver = models.ForeignKey(Driver, on_delete=models.PROTECT, related_name="arrival_records")
    arrived_at = models.DateTimeField()
