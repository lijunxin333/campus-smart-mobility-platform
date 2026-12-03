# 文件用途：导入人员关联档案
# 所属模块：用户管理
# 架构层次：数据访问层（ORM 模型）
# 主要职责：关联 Django 用户，保存学生学号、联系方式、院班信息及导入账号的初始设密状态，并约束字段与角色一致。

from django.conf import settings
from django.db import models
from django.db.models import Q

from .roles import Role


class PersonnelEnrollment(models.Model):
    """Import provenance and student attributes absent from Django's User."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="personnel_enrollment",
    )
    role = models.CharField(max_length=16, choices=[(role.value, role.label) for role in (Role.STUDENT, Role.DRIVER)])
    student_number = models.CharField(max_length=32, null=True, blank=True, unique=True)
    student_phone = models.CharField(max_length=16, blank=True)
    college = models.CharField(max_length=100, blank=True)
    class_name = models.CharField(max_length=100, blank=True)
    initial_password_pending = models.BooleanField(default=True)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    (Q(role="student", student_number__isnull=False) &
                     ~Q(student_number="") & ~Q(student_phone="") & ~Q(college="") & ~Q(class_name=""))
                    | Q(role="driver", student_number__isnull=True, student_phone="", college="", class_name="")
                ),
                name="personnel_student_fields_match_role",
            ),
        ]
