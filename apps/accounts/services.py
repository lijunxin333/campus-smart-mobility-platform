# 文件用途：角色与资源归属校验
# 所属模块：用户管理
# 架构层次：业务逻辑层
# 主要职责：检查角色组、学生记录归属和司机的班次签到权限，拒绝越权操作。

from django.core.exceptions import PermissionDenied

from .roles import Role


def has_role(actor, role):
    return (
        actor.is_authenticated
        and actor.is_active
        and actor.groups.filter(name=role).exists()
    )


def require_role(actor, role):
    if not has_role(actor, role):
        raise PermissionDenied


def require_student_owner(actor, owner_id):
    require_role(actor, Role.STUDENT)
    if actor.pk != owner_id:
        raise PermissionDenied


def require_system_admin(actor):
    if actor.is_authenticated and actor.is_active and actor.is_superuser:
        return
    require_role(actor, Role.SYSTEM_ADMIN)
