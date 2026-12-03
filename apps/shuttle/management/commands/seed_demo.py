"""幂等初始化课程演示账号和校区。"""

from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounts.roles import Role
from apps.catalog.models import Campus


class Command(BaseCommand):
    help = "按账号和编号补齐学生、管理员及校区演示档案。"

    def add_arguments(self, parser):
        parser.add_argument("--accounts-only", action="store_true", help="兼容旧命令。")
        parser.add_argument("--base-date", type=date.fromisoformat, help="兼容旧命令。")

    @transaction.atomic
    def handle(self, *args, **options):
        for username, name, role in (
            ("demo_student_a", "演示学生甲", Role.STUDENT),
            ("demo_student_b", "演示学生乙", Role.STUDENT),
            ("demo_shuttle_admin", "演示运营员", Role.SHUTTLE_ADMIN),
            ("demo_system_admin", "演示系统管理员", Role.SYSTEM_ADMIN),
        ):
            group, _ = Group.objects.get_or_create(name=role)
            user, created = get_user_model().objects.get_or_create(
                username=username,
                defaults={"first_name": name, "password": lambda: make_password(None)},
            )
            if created:
                user.groups.add(group)
        for code, name in (("DEMO-HD", "海淀校区"), ("DEMO-FT", "丰台校区")):
            Campus.objects.get_or_create(code=code, defaults={"name": name})
        self.stdout.write("学生、管理员演示账号和校区档案已就绪。")
