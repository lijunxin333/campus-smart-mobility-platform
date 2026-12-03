# 文件用途：预览并替换本机旧演示班车时刻
# 所属模块：班车运营
# 架构层次：表示层（管理命令）
# 主要职责：显示清理范围，显式确认后调用事务服务装载时刻并生成日期班次。

from collections import Counter
from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import has_role
from apps.shuttle.services.timetable import preview_replacement, replace_timetable


class Command(BaseCommand):
    help = "预览保留的旧演示记录；加 --apply 后装载固定时刻表并补齐接驳草稿。"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--operator", default="demo_shuttle_admin")
        parser.add_argument("--start", type=date.fromisoformat)
        parser.add_argument("--days", type=int, choices=range(1, 31), default=30, metavar="1-30")
        parser.add_argument("--practice-until", type=date.fromisoformat)

    def handle(self, *args, **options):
        if not options["apply"]:
            self.stdout.write(self._summary("旧记录保留", preview_replacement()))
            return
        actor = get_user_model().objects.filter(username=options["operator"], is_active=True).first()
        if actor is None or not has_role(actor, Role.SHUTTLE_ADMIN):
            raise CommandError("请选择启用的班车管理员。")
        today = timezone.localdate()
        try:
            counts, rows = replace_timetable(actor, first_day=options["start"] or today,
                                             days=options["days"], created_on=today,
                                             practice_until=options["practice_until"])
        except ValidationError as exc:
            raise CommandError("；".join(exc.messages)) from exc
        self.stdout.write(self._summary("旧记录保留", counts))
        statuses = Counter(row["status"] for row in rows)
        self.stdout.write(self._summary("生成结果", statuses))

    @staticmethod
    def _summary(title, counts):
        return f"{title} " + "，".join(f"{key}={value}" for key, value in counts.items())
