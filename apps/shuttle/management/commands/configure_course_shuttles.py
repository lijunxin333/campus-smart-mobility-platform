# 文件用途：预览或应用课程班车配置并准备接驳演示
# 所属模块：班车管理
# 架构层次：命令行表示层

from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.accounts.services import has_role
from apps.shuttle.services import booking
from apps.shuttle.services.course_demo import (
    PRACTICE_UNTIL, configure_course_schedule, prepare_hub_demo, preview_course_schedule,
)


class Command(BaseCommand):
    help = "预览实践班次的展示模式切换。--apply 后可同时准备课程接驳预约演示。"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--demo", action="store_true")
        parser.add_argument("--minutes", type=int, default=90)
        parser.add_argument("--demo-only", action="store_true")
        parser.add_argument("--arrival-demo", action="store_true", help="准备 50 席乘车签到演示。")
        parser.add_argument("--seed-bookings", action="store_true", help="由两个演示学生预先预约乘车签到演示班次。")
        parser.add_argument("--practice-until", type=date.fromisoformat, default=PRACTICE_UNTIL)
        parser.add_argument("--operator", default="demo_shuttle_admin")

    def handle(self, *args, **options):
        if options["seed_bookings"] and not options["arrival_demo"]:
            raise CommandError("--seed-bookings 需要配合 --arrival-demo。")
        now = timezone.now()
        self.stdout.write("，".join(f"{name}={count}" for name, count in preview_course_schedule(now).items()))
        if not options["apply"]:
            return
        actor = get_user_model().objects.filter(username=options["operator"], is_active=True).first()
        if actor is None or not has_role(actor, Role.SHUTTLE_ADMIN):
            raise CommandError("请选择启用的班车管理员账号。")
        try:
            with transaction.atomic():
                if not (options["demo_only"] or options["arrival_demo"]):
                    configure_course_schedule(actor, practice_until=options["practice_until"], now=now)
                    self.stdout.write(f"实践周计划截止 {options['practice_until']}，原日期班次保留。")
                if options["demo"] or options["demo_only"] or options["arrival_demo"]:
                    trip = prepare_hub_demo(actor, minutes=options["minutes"], now=now,
                                            attendance=options["arrival_demo"])
                    if options["seed_bookings"]:
                        users = get_user_model().objects.filter(username__in=("demo_student_a", "demo_student_b"))
                        if users.count() != 2:
                            raise ValidationError("需要两个已有演示学生账号。")
                        for student in users.order_by("username"):
                            if booking.reserve(student, trip.pk, now=now).status != "confirmed":
                                raise ValidationError("演示班次当前无法确认两个座位。")
                        self.stdout.write("两个演示学生已获得确认预约。")
                    self.stdout.write(f"课程接驳 /shuttle/trips/{trip.pk}/ "
                                      f"{timezone.localtime(trip.departure_at):%Y-%m-%d %H:%M} 发车，开放 {trip.capacity} 席。")
        except ValidationError as exc:
            raise CommandError("；".join(exc.messages)) from exc
