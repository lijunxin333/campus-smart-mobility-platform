# 文件用途：学生与司机批量导入服务
# 所属模块：人员导入
# 架构层次：业务逻辑层
# 主要职责：预览并判定重复编号，事务内创建账号、角色和关联档案，控制导入账号首次设密。

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.functions import Lower

from apps.shuttle.models import Driver

from .models import PersonnelEnrollment
from .personnel_files import read_people
from .roles import Role
from .services import require_system_admin


class ImportConflict(ValidationError):
    pass


def _existing_keys(role, keys):
    if not keys:
        return set()

    def matching(model, field):
        return model.objects.annotate(import_key=Lower(field)).filter(import_key__in=keys).values_list(
            "import_key", flat=True,
        )

    existing = set(matching(get_user_model(), "username"))
    if role == Role.STUDENT:
        existing.update(matching(PersonnelEnrollment, "student_number"))
    else:
        existing.update(matching(Driver, "code"))
    return existing


def preview_people(actor, role, upload):
    require_system_admin(actor)
    parsed = read_people(role, upload)
    existing = _existing_keys(role, {row.identifier.lower() for row in parsed if not row.error})
    seen = set()
    counts = {"ready": 0, "skipped": 0, "error": 0}
    rows = []
    for row in parsed:
        key = row.identifier.lower()
        if row.error:
            status, reason = "error", row.error
        elif key in seen:
            status, reason = "skipped", "同一文件中编号重复，保留首条通过校验的记录。"
        elif key in existing:
            status, reason = "skipped", "账号或人员编号已存在，保留原记录。"
        else:
            status, reason = "ready", ""
        if not row.error:
            seen.add(key)
        counts[status] += 1
        rows.append({
            "line": row.line, "identifier": row.identifier, "values": list(row.values),
            "status": status, "reason": reason,
        })
    return {"counts": counts, "rows": rows}


@transaction.atomic
def commit_people(actor, role, preview):
    require_system_admin(actor)
    if preview["counts"]["error"]:
        raise ValidationError("请修正错误行并重新预览。含错误的批次不会写入。")

    pending = [row["values"] for row in preview["rows"] if row["status"] == "ready"]
    if not pending:
        raise ValidationError("本批没有可新增记录。")
    if _existing_keys(role, {values[0].lower() for values in pending}):
        raise ImportConflict("已有人员数据在预览之后发生变化，本批未写入。请重新上传并预览。")

    group, _ = Group.objects.get_or_create(name=role.value)
    users = get_user_model().objects
    created = []
    for identifier, name, phone, *extra in pending:
        user = users.create_user(username=identifier, first_name=name, password=None)
        user.groups.add(group)
        details = {}
        if role == Role.STUDENT:
            college, class_name = extra
            details = dict(student_number=identifier, student_phone=phone, college=college, class_name=class_name)
        else:
            Driver.objects.create(code=identifier, name=name, contact=phone, user=user)
        PersonnelEnrollment.objects.create(user=user, role=role, **details)
        created.append({"id": user.pk, "identifier": identifier, "name": name})
    return created


def eligible_enrollment(actor, role, user_id):
    require_system_admin(actor)
    enrollment = PersonnelEnrollment.objects.select_related("user").filter(
        user_id=user_id, role=role, initial_password_pending=True,
        user__is_active=True, user__is_staff=False, user__is_superuser=False,
    ).first()
    if enrollment is None:
        return None
    user = enrollment.user
    if (
        user.has_usable_password()
        or set(user.groups.values_list("name", flat=True)) != {role.value}
        or user.user_permissions.exists()
        or (role == Role.DRIVER and not Driver.objects.filter(user=user, is_active=True).exists())
    ):
        return None
    return enrollment


@transaction.atomic
def set_initial_password(actor, role, user_id, password):
    enrollment = eligible_enrollment(actor, role, user_id)
    if enrollment is None:
        raise PermissionDenied
    validate_password(password, enrollment.user)
    enrollment.user.set_password(password)
    enrollment.user.save(update_fields=["password"])
    enrollment.initial_password_pending = False
    enrollment.save(update_fields=["initial_password_pending"])
