# 文件用途：全站 URL 分发
# 所属模块：项目配置
# 架构层次：表示层（根路由）
# 主要职责：接入账号、综合出行、班车和拼车子路由，并挂载系统管理和班车档案后台。

from django.urls import include, path

from apps.accounts.admin import campus_admin
from apps.shuttle.admin import catalog_admin

urlpatterns = [
    path("", include("apps.accounts.urls")),
    path("", include("apps.mobility.urls")),
    path("", include("apps.shuttle.urls")),
    path("", include("apps.carpool.urls")),
    path("admin/", campus_admin.urls),
    path("ops/catalog/", catalog_admin.urls),
]
