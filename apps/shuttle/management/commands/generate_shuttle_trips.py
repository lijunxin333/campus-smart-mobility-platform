# 文件用途：周期班次生成命令
# 所属模块：班车管理
# 架构层次：表示层（命令行）
# 主要职责：将日期、天数和预览选项传给排班服务，输出批次的生成或预览结果。

from collections import Counter
from datetime import date

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.shuttle.services.scheduling import generate_trips


class Command(BaseCommand):
    help = "预览或补齐周期计划的日期班次，默认 30 天。"

    def add_arguments(self, parser):
        parser.add_argument("--start", type=date.fromisoformat)
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        try:
            rows = generate_trips(start=options["start"], days=options["days"], dry_run=options["dry_run"])
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc
        counts = Counter(row["status"] for row in rows)
        mode = "预览" if options["dry_run"] else "生成"
        self.stdout.write(
            f"{mode}: 新建={counts['created'] + counts['needs_attention']} "
            f"待补齐={counts['needs_attention']} 已存在={counts['existing']} "
            f"已保护={counts['protected']} 跳过={counts['skipped']}"
        )
        if options["verbosity"] > 1:
            for row in rows:
                self.stdout.write(f"{row['date']} {row['plan']} {row['status']} {row['message']}")
