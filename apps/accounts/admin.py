# 文件用途：管理后台与权限入口
# 所属模块：用户管理
# 架构层次：表示层
# 主要职责：注册用户和角色组管理，限制普通系统管理员可维护的账号和角色，并挂载学生导入页面。

from functools import partial, wraps

from django.contrib.admin import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from . import personnel_admin
from .roles import Role
from .services import has_role


OPERATIONAL_ROLES = (Role.STUDENT, Role.SHUTTLE_ADMIN, Role.DRIVER)


class CampusAdminSite(AdminSite):
    site_header = "校园出行系统管理"
    index_template = "accounts/admin_index.html"

    def has_permission(self, request):
        user = request.user
        return user.is_active and (user.is_superuser or has_role(user, Role.SYSTEM_ADMIN))

    def admin_view(self, view, cacheable=False):
        protected_view = super().admin_view(view, cacheable=cacheable)

        @wraps(protected_view)
        def guarded(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
            if not self.has_permission(request):
                raise PermissionDenied
            return protected_view(request, *args, **kwargs)

        return guarded

    @method_decorator(never_cache)
    def login(self, request, extra_context=None):
        if request.user.is_authenticated and not self.has_permission(request):
            raise PermissionDenied
        return redirect_to_login(
            request.GET.get("next") or reverse("admin:index", current_app=self.name),
            login_url=reverse("accounts:login"),
        )


class CampusUserAdmin(UserAdmin):
    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(is_staff=False, is_superuser=False).exclude(
            groups__name=Role.SYSTEM_ADMIN
        ).exclude(user_permissions__isnull=False)

    def has_module_permission(self, request):
        if request.user.is_superuser:
            return super().has_module_permission(request)
        return has_role(request.user, Role.SYSTEM_ADMIN)

    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return super().has_view_permission(request, obj)
        return has_role(request.user, Role.SYSTEM_ADMIN)

    def has_change_permission(self, request, obj=None):
        if request.user.is_superuser:
            return super().has_change_permission(request, obj)
        return has_role(request.user, Role.SYSTEM_ADMIN)

    def has_add_permission(self, request):
        return request.user.is_superuser and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_delete_permission(request, obj)

    def get_fieldsets(self, request, obj=None):
        if request.user.is_superuser:
            return super().get_fieldsets(request, obj)
        return ((None, {"fields": ("username", "first_name", "last_name", "is_active", "groups")}),)

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return super().get_readonly_fields(request, obj)
        return ("username",)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "groups" and not request.user.is_superuser:
            kwargs["queryset"] = Group.objects.filter(name__in=OPERATIONAL_ROLES)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def user_change_password(self, request, id, form_url=""):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().user_change_password(request, id, form_url)


class CampusSystemAdminSite(CampusAdminSite):
    def get_urls(self):
        return [
            path("personnel/<str:kind>/", self.admin_view(partial(personnel_admin.import_page, site=self)),
                 name="personnel_import"),
            path("personnel/<str:kind>/template/", self.admin_view(partial(personnel_admin.download_template, site=self)),
                 name="personnel_template"),
            path("personnel/<str:kind>/errors/", self.admin_view(partial(personnel_admin.download_errors, site=self)),
                 name="personnel_errors"),
            path("personnel/<str:kind>/initial-password/<int:user_id>/",
                 self.admin_view(partial(personnel_admin.password_page, site=self)), name="personnel_password"),
        ] + super().get_urls()


campus_admin = CampusSystemAdminSite(name="admin")
campus_admin.register(get_user_model(), CampusUserAdmin)
campus_admin.register(Group, GroupAdmin)
