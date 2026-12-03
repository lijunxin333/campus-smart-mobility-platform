# 文件用途：主要读取页面基准测试
# 所属模块：工程验证
# 架构层次：性能测试
# 主要职责：用临时 SQLite 库准备合成数据，启动回环服务并发采样主要读取端点，报告耗时与失败数。

'''Measure the campus read endpoints over loopback with a disposable SQLite database.'''

import argparse
import json
import math
import os
import platform
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4


def configure(database):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    from django.conf import settings

    settings.DATABASES["default"]["NAME"] = database
    import django

    django.setup()
    return django.get_version()


def prepare(database):
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.management import call_command

from tests.legacy_seed import seed_legacy_fixtures
    from django.db import transaction
    from django.test import Client
    from django.urls import reverse
    from django.utils import timezone

    from apps.accounts.roles import Role
    from apps.carpool.models import CarpoolApplication, CarpoolTrip
    from apps.shuttle.models import ShuttleBooking, ShuttleRoute, ShuttleTrip, Vehicle
    from apps.shuttle.services import booking, scheduling

    call_command("migrate", interactive=False, verbosity=0)
    now = timezone.now()
    start = timezone.localdate(now) + timedelta(days=1)
    seed_legacy_fixtures(base_date=start)
    users = get_user_model().objects
    operator = users.get(username="demo_shuttle_admin")
    publisher = users.get(username="demo_student_a")
    student_role = publisher.groups.get(name=Role.STUDENT)
    students = [users.create_user(username=f"bench_student_{index}") for index in range(4)]
    for student in students:
        student.groups.add(student_role)
    route = ShuttleRoute.objects.get(code="DEMO-HD-FT")
    route.kind = ShuttleRoute.Kind.HUB
    route.save(update_fields=["kind"])
    driver = Vehicle.objects.get(code="DEMO-VEHICLE").default_driver
    fleet = [
        Vehicle.objects.create(code=f"BENCH-{index}", plate_number=f"BENCH-{index}",
                               kind="合成性能数据", passenger_capacity=8, default_driver=driver)
        for index in range(5)
    ]

    with transaction.atomic():
        for index in range(100):
            day = start + timedelta(days=index // 10)
            hour = time(7 + index % 10)
            vehicle = fleet[index % len(fleet)]
            draft = scheduling.create_temporary_trip(
                operator, route=route, operating_date=day, departure_time=hour,
                vehicle=vehicle, request_id=uuid4(), now=now,
            )
            trip = scheduling.publish_trip(operator, draft.pk, now=now)
            open_window = trip.booking_opens_at + timedelta(minutes=1)
            for student in students:
                booking.reserve(student, trip.pk, now=open_window)
            carpool = CarpoolTrip.objects.create(
                publisher=publisher, origin="海淀校区", destination="丰台校区",
                departure_at=timezone.make_aware(datetime.combine(day, hour)), capacity=8,
                cost_mode=CarpoolTrip.CostMode.NEGOTIABLE, cost_note="合成性能测试",
            )
            CarpoolApplication.objects.bulk_create([
                CarpoolApplication(trip=carpool, applicant=student, status=CarpoolApplication.Status.CONFIRMED,
                                   reviewed_by=publisher, reviewed_at=now)
                for student in students
            ])

    counts = {model.__name__: model.objects.count() for model in (
        ShuttleTrip, ShuttleBooking, CarpoolTrip, CarpoolApplication,
    )}
    with closing(sqlite3.connect(database)) as db:
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise RuntimeError("Synthetic data contains a foreign-key violation.")

    def session(actor):
        client = Client()
        client.force_login(actor)
        cookie = settings.SESSION_COOKIE_NAME
        return f"{cookie}={client.cookies[cookie].value}"

    direction = {"origin": "海淀", "destination": "丰台"}
    search = urlencode(direction)
    report = urlencode({**direction, "date": start, "end_date": start + timedelta(days=9), "route": route.pk})
    student_cookie = session(students[0])
    paths = [
        (reverse("mobility:home") + "?" + search, student_cookie, "班车"),
        (reverse("shuttle:trip_list") + "?" + search, student_cookie, "BENCH-"),
        (reverse("carpool:trip_list") + "?" + search, student_cookie, "海淀校区"),
        (reverse("accounts:student"), student_cookie, "我的出行"),
        (reverse("accounts:operations") + "?" + report, session(operator), "operations-data"),
    ]
    return counts, paths


def fetch(url, cookie="", marker=""):
    start = perf_counter()
    try:
        request = Request(url, headers={"Cookie": cookie} if cookie else {})
        with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
            body = response.read()
            ok = response.status == 200 and response.geturl() == url and marker.encode() in body
    except (URLError, TimeoutError, OSError):
        ok = False
    return (perf_counter() - start) * 1000, ok


def sample(base, paths):
    results = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for path, cookie, marker in paths:
            url = base + path
            if not all(fetch(url, cookie, marker)[1] for _ in range(5)):
                raise RuntimeError(f"Warm-up failed for {path}")
            samples = list(pool.map(lambda _: fetch(url, cookie, marker), range(100)))
            elapsed = sorted(ms for ms, ok in samples if ok)
            failures = len(samples) - len(elapsed)
            p95 = round(elapsed[math.ceil(len(elapsed) * 0.95) - 1], 2) if elapsed else None
            results.append({"path": path.split("?")[0], "requests": len(samples), "errors": failures, "p95_ms": p95})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    address = f"127.0.0.1:{args.port}"
    if args.serve:
        configure(args.serve)
        from django.core.management import execute_from_command_line

        execute_from_command_line(["manage.py", "runserver", address, "--noreload"])
        return

    with TemporaryDirectory(prefix="campus-benchmark-") as directory:
        database = Path(directory) / "benchmark.sqlite3"
        django_version = configure(database)
        from django.db import connections

        try:
            counts, paths = prepare(database)
            base = f"http://{address}"
            with (Path(directory) / "server.log").open("w+", encoding="utf-8") as log:
                command = [sys.executable, "-m", "tests.benchmark_read", "--port", str(args.port), "--serve", str(database)]
                with subprocess.Popen(command, stdout=log, stderr=log) as server:
                    try:
                        started = perf_counter()
                        for _ in range(50):
                            if server.poll() is not None:
                                log.seek(0)
                                raise RuntimeError(log.read())
                            if fetch(base + "/login/")[1]:
                                break
                            sleep(0.1)
                        else:
                            raise RuntimeError("Loopback server did not start.")
                        ready_ms = round((perf_counter() - started) * 1000)
                        results = sample(base, paths)
                    finally:
                        server.terminate()
        finally:
            connections.close_all()
        print(json.dumps({
            "windows": platform.version(), "python": platform.python_version(), "django": django_version,
            "sqlite": sqlite3.sqlite_version, "records": counts, "cold_ready_ms": ready_ms,
            "concurrency": 5, "warmups_per_path": 5, "results": results,
        }, indent=2), flush=True)
        if any(result["errors"] for result in results):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
