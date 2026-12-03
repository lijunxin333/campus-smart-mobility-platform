# 文件用途：合成演示数据初始化命令
# 所属模块：班车管理与演示
# 架构层次：表示层（命令行）
# 主要职责：按标识补齐演示角色、账号和班车基础档案、线路、票价及周期计划。

from collections import Counter
from datetime import date, time

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Campus, Stop
from apps.shuttle.models import Driver, FareRule, RouteStop, SchedulePlan, ShuttleRoute, Vehicle


class LegacyFixtureCommand(BaseCommand):
    help = "初始化合成的角色、人员、站点、车辆与排班配置。"

    def add_arguments(self, parser):
        parser.add_argument("--accounts-only", action="store_true", help="初始化账号、角色和基础档案，跳过旧版排班样本。")
        parser.add_argument("--base-date", type=date.fromisoformat, help="演示基准日，格式 YYYY-MM-DD")

    @transaction.atomic
    def handle(self, *args, **options):
        base_date = options["base_date"] or timezone.localdate()
        created_counts = Counter()

        def ensure(model, defaults=None, **identity):
            record, created = model.objects.get_or_create(defaults=defaults, **identity)
            if created:
                created_counts[model.__name__] += 1
            return record, created

        groups = {role: ensure(Group, name=role.value)[0] for role in Role}
        users = {}
        for username, label, role in (
            ("demo_student_a", "演示学生甲", Role.STUDENT),
            ("demo_student_b", "演示学生乙", Role.STUDENT),
            ("demo_shuttle_admin", "演示运营员", Role.SHUTTLE_ADMIN),
            ("demo_system_admin", "演示系统管理员", Role.SYSTEM_ADMIN),
            ("demo_driver", "演示司机", Role.DRIVER),
        ):
            if options["accounts_only"] and role == Role.DRIVER:
                continue
            user, created = ensure(
                get_user_model(),
                username=username,
                defaults={"first_name": label, "password": lambda: make_password(None)},
            )
            if created:
                user.groups.add(groups[role])
            users[username] = user

        haidian, _ = ensure(Campus, code="DEMO-HD", defaults={"name": "海淀校区"})
        fengtai, _ = ensure(Campus, code="DEMO-FT", defaults={"name": "丰台校区"})
        hd_stop, _ = ensure(
            Stop, code="DEMO-HD-STOP", defaults={"name": "海淀校区演示站", "campus": haidian, "address_hint": "合成演示上车点"}
        )
        ft_stop, _ = ensure(
            Stop, code="DEMO-FT-STOP", defaults={"name": "丰台校区演示站", "campus": fengtai, "address_hint": "合成演示上车点"}
        )
        hub, _ = ensure(Stop, code="DEMO-HUB", defaults={"name": "演示交通枢纽", "region": "交通枢纽"})
        practice, _ = ensure(
            Stop, code="DEMO-PRACTICE", defaults={"name": "演示实践基地", "region": "实践基地"}
        )
        if options["accounts_only"]:
            self.stdout.write("演示账号和基础档案已就绪。")
            return
        driver, _ = ensure(
            Driver, code="DEMO-DRIVER", defaults={"name": "演示司机", "user": users["demo_driver"]}
        )
        vehicle, _ = ensure(
            Vehicle, code="DEMO-VEHICLE",
            defaults={
                "plate_number": "演示车牌01",
                "kind": "演示中巴",
                "passenger_capacity": 12,
                "default_driver": driver,
            },
        )

        if SchedulePlan.objects.filter(code__startswith="CAMPUS-TT-").exists():
            self.stdout.write("已有新校园时刻表，跳过旧演示排班配置。")
            return

        routes = (
            ("DEMO-HD-FT", "海淀至丰台通勤线", ShuttleRoute.Kind.COMMUTER,
             haidian, fengtai, "", ((hd_stop, 0), (ft_stop, 45)), 300, time(8), 0b0011111),
            ("DEMO-FT-HD", "丰台至海淀通勤线", ShuttleRoute.Kind.COMMUTER,
             fengtai, haidian, "", ((ft_stop, 0), (hd_stop, 45)), 300, time(18), 0b0011111),
            ("DEMO-HOLIDAY", "节假日交通枢纽线", ShuttleRoute.Kind.HOLIDAY,
             haidian, None, "交通枢纽", ((hd_stop, 0), (hub, 55)), 500, None, 0),
            ("DEMO-PRACTICE", "海淀实习实践专线", ShuttleRoute.Kind.PRACTICE,
             haidian, fengtai, "", ((hd_stop, 0), (practice, 35), (ft_stop, 60)),
             400, time(7, 30), 0b0001010),
        )
        for code, name, kind, origin, destination, region, stops, fare, departure, weekdays in routes:
            route, _ = ensure(
                ShuttleRoute, code=code,
                defaults={
                    "name": name, "kind": kind, "origin_campus": origin,
                    "destination_campus": destination, "destination_region": region,
                    "boarding_sequence": 1, "alighting_sequence": len(stops),
                    "description": "合成演示线路，票价非学校实际票价",
                },
            )
            for sequence, (stop, offset) in enumerate(stops, start=1):
                ensure(
                    RouteStop, route=route, sequence=sequence,
                    defaults={
                        "stop": stop, "arrival_offset_minutes": offset,
                        "dwell_minutes": 5 if 1 < sequence < len(stops) else 0,
                        "allows_boarding": sequence == 1,
                        "allows_alighting": sequence == len(stops),
                    },
                )
            if not route.fare_rules.exists():
                ensure(
                    FareRule, route=route, effective_from=base_date,
                    defaults={"amount_cents": fare, "updated_by": users["demo_shuttle_admin"]},
                )
            if departure is not None:
                ensure(
                    SchedulePlan, code=f"{code}-PLAN",
                    defaults={
                        "name": name, "route": route, "weekday_mask": weekdays,
                        "departure_time": departure, "effective_from": base_date,
                        "default_vehicle": vehicle,
                    },
                )

        details = ", ".join(f"{name}={count}" for name, count in sorted(created_counts.items()))
        self.stdout.write(f"Created {sum(created_counts.values())} records" + (f": {details}" if details else ""))


def seed_legacy_fixtures(**kwargs):
    return call_command(LegacyFixtureCommand(), **kwargs)
