# 文件用途：账号与工作台路由
# 所属模块：用户管理
# 架构层次：表示层（路由）
# 主要职责：连接登录、退出、个人中心、运营工作台和司机工作台的访问路径。

from django.contrib.auth.views import LogoutView
from django.urls import path

from apps.mobility.views import my_trips
from apps.reporting.views import operations

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.CampusLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("me/", my_trips, name="student"),
    path("ops/", operations, name="operations"),
    path("driver/", views.driver, name="driver"),
]
