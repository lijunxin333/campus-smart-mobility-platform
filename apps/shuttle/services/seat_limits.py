# 文件用途：统一接驳班次的座位上限
# 所属模块：班车管理
# 架构层次：业务逻辑层

from ..models import ShuttleRoute


HUB_SEAT_LIMIT = 50


def vehicle_seat_limit(route, seats):
    if route.kind == ShuttleRoute.Kind.HUB:
        return min(seats, HUB_SEAT_LIMIT)
    return seats


def reservation_capacity(trip):
    if not trip.supports_reservations or trip.capacity is None:
        return 0
    if trip.vehicle_id:
        return min(trip.capacity, vehicle_seat_limit(trip.route, trip.vehicle.passenger_capacity))
    return min(trip.capacity, HUB_SEAT_LIMIT)
