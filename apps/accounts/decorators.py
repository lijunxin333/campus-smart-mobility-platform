# 文件用途：视图登录与授权装饰器
# 所属模块：用户管理
# 架构层次：表示层
# 主要职责：将登录校验与复用的角色检查组合，供学生端、班车运营端和系统管理端拦截未授权请求。

from functools import partial, wraps

from django.contrib.auth.decorators import login_required

from .roles import Role
from .services import require_role, require_system_admin


def protected_by(check):
    def decorate(view):
        @wraps(view)
        @login_required
        def authorized(request, *args, **kwargs):
            check(request.user)
            return view(request, *args, **kwargs)

        return authorized

    return decorate


student_only = protected_by(partial(require_role, role=Role.STUDENT))
operator_only = protected_by(partial(require_role, role=Role.SHUTTLE_ADMIN))
system_admin_only = protected_by(require_system_admin)
