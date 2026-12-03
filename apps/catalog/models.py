# 文件用途：校区与站点档案
# 所属模块：基础档案
# 架构层次：数据访问层（ORM 模型）
# 主要职责：定义校区、归属校区的站点和编号约束，供班车线路与排班引用。

from django.db import models


class Campus(models.Model):
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Stop(models.Model):
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=100)
    campus = models.ForeignKey(Campus, on_delete=models.PROTECT, null=True, blank=True)
    region = models.CharField(max_length=100, blank=True)
    address_hint = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["campus", "is_active"], name="stop_campus_active_idx")]

    def __str__(self):
        return self.name
