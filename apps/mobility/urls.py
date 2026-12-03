# 文件用途：综合出行首页路由
# 所属模块：综合出行
# 架构层次：表示层（路由）
# 主要职责：注册项目首页路径，由首页视图处理跨业务的出行查询。

from django.urls import path

from . import views

app_name = "mobility"

urlpatterns = [
    path("", views.home, name="home"),
]
