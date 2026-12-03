# 文件用途：拼车与处置路由
# 所属模块：学生拼车
# 架构层次：表示层（路由）
# 主要职责：将学生端查询、发布、申请和行程操作，以及系统管理端的列表和取消请求分发给视图。

from django.urls import path

from . import ops_views, views


app_name = "carpool"

urlpatterns = [
    path("ops/carpool/", ops_views.trip_list, name="ops_trips"),
    path("ops/carpool/<int:trip_id>/cancel/", ops_views.moderate_cancel, name="moderate_cancel"),
    path("carpool/", views.trip_list, name="trip_list"),
    path("carpool/new/", views.publish_trip, name="publish_trip"),
    path("carpool/mine/", views.my_trips, name="my_trips"),
    path("carpool/<int:trip_id>/apply/", views.apply_to_trip, name="apply"),
    path("carpool/applications/<int:application_id>/<str:action>/", views.act_on_application, name="application_action"),
    path("carpool/<int:trip_id>/exchange/", views.trip_exchange, name="trip_exchange"),
    path("carpool/<int:trip_id>/<str:action>/", views.close_trip, name="close_trip"),
    path("carpool/<int:trip_id>/", views.trip_detail, name="trip_detail"),
]
