# 文件用途：出行指标与按日统计
# 所属模块：运营统计
# 架构层次：数据访问层（查询聚合）
# 主要职责：汇总班次容量、预约、签到和拼车活动，生成工作台的总体指标与按日序列。

from datetime import timedelta

from django.utils import timezone

from apps.carpool.queries import daily_activity
from apps.shuttle.models import ShuttleTrip
from apps.shuttle.queries import RESERVABLE_TRIPS, filter_direction, trips_with_counts


def _occupancy(confirmed, capacity):
    return round(100 * confirmed / capacity, 1) if capacity else None


def operations_report(*, date, end_date=None, origin="", destination="", route=None):
    last_day = end_date or date
    days = {
        day: {
            "date": day, "operating_count": 0, "capacity": 0, "confirmed": 0, "checkins": 0,
            "carpool_trips": 0, "carpool_applications": 0, "carpool_confirmed": 0,
        }
        for day in (date + timedelta(days=offset) for offset in range((last_day - date).days + 1))
    }
    trips = trips_with_counts().filter(RESERVABLE_TRIPS, operating_date__range=(date, last_day))
    if route is not None:
        trips = trips.filter(route=route)
    trips = list(filter_direction(trips, origin=origin, destination=destination))

    now = timezone.now()
    operating_states = (ShuttleTrip.Status.PUBLISHED, ShuttleTrip.Status.COMPLETED)
    for trip in trips:
        if trip.status in operating_states:
            row = days[trip.operating_date]
            row["operating_count"] += 1
            if trip.supports_reservations:
                ended = trip.status == ShuttleTrip.Status.COMPLETED or trip.departure_at <= now
                row["capacity"] += (trip.capacity or 0) if ended else trip.effective_capacity
            row["confirmed"] += trip.confirmed_count
            row["checkins"] += trip.checked_in_count

    for activity in daily_activity(first_day=date, last_day=last_day, origin=origin, destination=destination):
        days[activity["date"]].update(activity)

    rows = list(days.values())
    totals = {key: sum(row[key] for row in rows) for key in rows[0] if key != "date"}
    for counts in (*rows, totals):
        counts["occupancy"] = _occupancy(counts["confirmed"], counts["capacity"])
    hub_trips = [trip for trip in trips if trip.supports_reservations and trip.status in operating_states]
    upcoming = [trip for trip in hub_trips if trip.status == ShuttleTrip.Status.PUBLISHED and trip.departure_at > now]
    finished = [trip for trip in hub_trips if trip not in upcoming]
    boarded = sum(trip.checked_in_count for trip in hub_trips)
    confirmed = sum(trip.confirmed_count for trip in hub_trips)
    attendance = {
        "upcoming": len(upcoming), "boarded": boarded,
        "waiting": sum(trip.missed_count for trip in upcoming),
        "missed": sum(trip.missed_count for trip in finished), "rate": _occupancy(boarded, confirmed),
    }
    return {"trips": trips, "daily": rows, "attendance": attendance, **totals}
