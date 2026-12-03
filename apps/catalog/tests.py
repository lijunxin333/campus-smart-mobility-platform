# 文件用途：校区与站点编号约束测试
# 所属模块：基础档案
# 架构层次：测试
# 主要职责：验证模型拒绝重复的校区编号和站点编号。

from django.db import IntegrityError, transaction
from django.test import TestCase

from .models import Campus, Stop


class CatalogConstraintTests(TestCase):
    def test_campus_and_stop_codes_are_unique(self):
        campus = Campus.objects.create(code="HD", name="海淀校区")
        Stop.objects.create(code="HUB", name="演示交通枢纽", region="交通枢纽")
        for model, code in ((Campus, campus.code), (Stop, "HUB")):
            with self.subTest(model=model.__name__), self.assertRaises(IntegrityError), transaction.atomic():
                model.objects.create(code=code, name="重复编号")
