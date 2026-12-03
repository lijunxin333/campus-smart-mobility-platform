# 文件用途：班车预约、取消与候补递补
# 所属模块：班车管理
# 架构层次：业务逻辑层
# 主要职责：校验角色、预约时段和容量，在事务中维护预约状态、候补顺序和变更记录。

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import require_role, require_student_owner

from .. import repositories
from ..models import ShuttleBooking, ShuttleTrip
from .seat_limits import reservation_capacity


def booking_is_open(trip, now):
    return (trip.supports_reservations and trip.route.is_active
            and trip.status == ShuttleTrip.Status.PUBLISHED
            and trip.booking_opens_at <= now < trip.booking_closes_at)


def student_service_state(trip, now):
    if trip.is_timetable_only:
        return "timetable"
    if trip.reservation_pending:
        return "pending"
    if not trip.supports_reservations or not trip.route.is_active or trip.status != ShuttleTrip.Status.PUBLISHED:
        return "closed"
    if now < trip.booking_opens_at:
        return "upcoming"
    if not booking_is_open(trip, now):
        return "closed"
    return "available" if trip.available_seats else "waitlist"


def _transition(booking, *, actor, status, now, action):
    before = {"status": booking.status, "fare_cents": booking.fare_snapshot_cents}
    booking.status = status
    if status == ShuttleBooking.Status.CONFIRMED:
        booking.confirmed_at = now
        booking.fare_snapshot_cents = booking.trip.fare_cents
        booking.cancelled_at = None
    elif status == ShuttleBooking.Status.WAITLISTED:
        booking.waitlisted_at = now
        booking.confirmed_at = None
        booking.cancelled_at = None
    elif status == ShuttleBooking.Status.CANCELLED:
        booking.cancelled_at = now
    booking.save()
    repositories.log_shuttle_change(actor, booking, action, before=before, after={
        "status": booking.status, "fare_cents": booking.fare_snapshot_cents,
    })


def _promote_waitlist(trip, actor, now):
    if not booking_is_open(trip, now):
        return
    seats = reservation_capacity(trip) - repositories.confirmed_bookings(trip).count()
    if seats <= 0:
        return
    waiting = repositories.waitlisted_bookings(trip).filter(
        student__is_active=True, student__groups__name=Role.STUDENT,
    )[:seats]
    for booking in waiting.select_related("trip"):
        _transition(booking, actor=actor, status=ShuttleBooking.Status.CONFIRMED, now=now, action="promote")


@transaction.atomic
def reserve(actor, trip_id, *, now=None):
    require_role(actor, Role.STUDENT)
    trip = ShuttleTrip.objects.select_related("route", "vehicle").get(pk=trip_id)
    now = now or timezone.now()
    if not trip.supports_reservations:
        if trip.is_timetable_only:
            raise ValidationError("该班次免预约，请直接乘车。")
        raise ValidationError("只有交通枢纽接驳班次可预约。")
    booking = trip.bookings.filter(student=actor).first()
    if booking and booking.status in (ShuttleBooking.Status.CONFIRMED, ShuttleBooking.Status.WAITLISTED):
        return booking
    if not booking_is_open(trip, now):
        raise ValidationError("班次尚未发布，或不在预约时间内。")
    boarding = trip.trip_stops.filter(is_booking_boarding_stop=True).first()
    alighting = trip.trip_stops.filter(is_booking_alighting_stop=True).first()
    if not boarding or not alighting or boarding.sequence >= alighting.sequence:
        raise ValidationError("班次上下车站点配置有误。")
    _promote_waitlist(trip, actor, now)
    seats_taken = repositories.confirmed_bookings(trip).count()
    status = ShuttleBooking.Status.CONFIRMED if seats_taken < reservation_capacity(trip) else ShuttleBooking.Status.WAITLISTED
    if booking is None:
        booking = ShuttleBooking(trip=trip, student=actor)
    booking.boarding_stop = boarding
    booking.alighting_stop = alighting
    booking.waitlisted_at = None
    _transition(booking, actor=actor, status=status, now=now, action="reserve")
    return booking


@transaction.atomic
def cancel(actor, booking_id, *, now=None):
    booking = ShuttleBooking.objects.select_related("trip__route", "trip__vehicle").get(pk=booking_id)
    require_student_owner(actor, booking.student_id)
    if booking.status == ShuttleBooking.Status.CANCELLED:
        return booking
    trip = booking.trip
    now = now or timezone.now()
    if (
        trip.status != ShuttleTrip.Status.PUBLISHED
        or now >= trip.departure_at
        or booking.status not in (ShuttleBooking.Status.CONFIRMED, ShuttleBooking.Status.WAITLISTED)
    ):
        raise ValidationError("该预约已不可取消。")
    if hasattr(booking, "checkin"):
        raise ValidationError("已签到的预约不能自行取消。")
    released_seat = booking.status == ShuttleBooking.Status.CONFIRMED
    _transition(booking, actor=actor, status=ShuttleBooking.Status.CANCELLED, now=now, action="cancel")
    if released_seat:
        _promote_waitlist(trip, actor, now)
    return booking
