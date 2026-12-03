# 文件用途：校园出行角色枚举
# 所属模块：用户管理
# 架构层次：公共角色定义
# 主要职责：定义学生、司机、班车管理员和系统管理员的角色值及显示名称，供角色组授权复用。

from django.db import models


class Role(models.TextChoices):
    STUDENT = "student", "学生"
    SHUTTLE_ADMIN = "shuttle_admin", "班车管理员"
    SYSTEM_ADMIN = "system_admin", "系统管理员"
    DRIVER = "driver", "司机"
