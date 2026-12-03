# 文件用途：班车学生端与运营端路由
# 所属模块：班车管理
# 架构层次：表示层（路由）
# 主要职责：将查询预约、排班管理、预约名单、签到和动态运力路径分发到相应视图。

from django.urls import path

from . import capacity_views, checkin_views, ops_views, views

app_name = "shuttle"

urlpatterns = [
    path("shuttle/timetable/<int:route_id>/image/", views.timetable_image, name="timetable_image"),
    path("ops/shuttle/timetable/<int:route_id>/image/", ops_views.timetable_image_upload, name="timetable_image_upload"),
    path("shuttle/timetable/", views.timetable, name="timetable"),
    path("ops/shuttle/timetable/", ops_views.timetable, name="ops_timetable"),
    path("shuttle/", views.trip_list, name="trip_list"),
    path("shuttle/trips/<int:trip_id>/", views.trip_detail, name="trip_detail"),
    path("shuttle/trips/<int:trip_id>/book/", views.book, name="book"),
    path("me/shuttle/<int:booking_id>/", views.booking_detail, name="booking_detail"),
    path("shuttle/bookings/<int:booking_id>/cancel/", views.cancel, name="cancel_booking"),
    path("ops/shuttle/capacity/", capacity_views.capacity_overview, name="capacity_overview"),
    path("ops/shuttle/capacity/add-trip/", capacity_views.add_capacity_trip, name="add_capacity_trip"),
    path("ops/shuttle/trips/", ops_views.trip_list, name="ops_trips"),
    path("ops/shuttle/trips/preview/", ops_views.preview, name="preview"),
    path("ops/shuttle/trips/generate/", ops_views.generate, name="generate"),
    path("ops/shuttle/trips/new/", ops_views.new_trip, name="new_trip"),
    path("ops/shuttle/trips/<int:trip_id>/", ops_views.trip_detail, name="ops_trip_detail"),
    path("ops/shuttle/trips/<int:trip_id>/check-in/", checkin_views.checkin_trip, name="checkin_trip"),
    path("ops/shuttle/trips/<int:trip_id>/check-in/issue/", checkin_views.issue_onsite_code, name="issue_onsite_code"),
    path("shuttle/trips/<int:trip_id>/onsite-check-in/", checkin_views.onsite_checkin, name="onsite_checkin"),
    path("ops/shuttle/trips/<int:trip_id>/bookings/", ops_views.booking_list, name="ops_bookings"),
    path("ops/shuttle/trips/<int:trip_id>/<str:action>/", ops_views.trip_action, name="trip_action"),
]
