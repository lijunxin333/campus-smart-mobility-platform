# 文件用途：拼车交流和联系方式权限回归测试
# 所属模块：学生拼车
# 架构层次：测试
# 主要职责：验证消息保存与隔离、成员生命周期、隐私权限和表单请求边界。

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import PersonnelEnrollment
from apps.accounts.roles import Role

from . import exchange, services
from .models import CarpoolApplication, CarpoolMessage, CarpoolTrip


class CarpoolExchangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=Role.STUDENT)
        cls.profiles = {}
        for index, key in enumerate(("owner", "rider", "peer", "pending", "rejected", "outsider"), 1):
            user = get_user_model().objects.create_user(username=key, first_name=f"测试成员{index}")
            user.groups.add(group)
            setattr(cls, key, user)
            phone = f"1380000800{index}"
            cls.profiles[key] = phone
            PersonnelEnrollment.objects.create(
                user=user, role=Role.STUDENT, student_number=key, student_phone=phone, college="测试学院", class_name="一班",
            )
        cls.trip = services.publish(
            cls.owner, origin="海淀", destination="丰台", departure_at=timezone.now() + timedelta(hours=2),
            capacity=4, cost_mode=CarpoolTrip.CostMode.PER_PERSON, cost_per_person_cents=500,
        )
        cls.rider_application = services.apply(cls.rider, cls.trip.pk)
        cls.peer_application = services.apply(cls.peer, cls.trip.pk)
        cls.pending_application = services.apply(cls.pending, cls.trip.pk)
        cls.rejected_application = services.apply(cls.rejected, cls.trip.pk)
        for item in (cls.rider_application, cls.peer_application):
            services.review(cls.owner, item.pk, confirm=True)
        services.review(cls.owner, cls.rejected_application.pk, confirm=False)

    def url(self, name, trip=None):
        return reverse(f"carpool:{name}", args=[(trip or self.trip).pk])

    def test_owner_and_confirmed_rider_can_send_and_refresh_reads_saved_chronological_messages(self):
        url = self.url("trip_exchange")
        self.client.force_login(self.owner)
        first = self.client.post(url, {"content": "  请在东门集合  "})
        self.assertRedirects(first, url)
        self.client.force_login(self.rider)
        self.assertRedirects(self.client.post(url, {"content": "<b>收到</b>"}), url)
        first_note, second_note = CarpoolMessage.objects.order_by("created_at", "pk")
        self.assertEqual((first_note.trip_id, first_note.sender_id, first_note.content),
                         (self.trip.pk, self.owner.pk, "请在东门集合"))
        self.assertEqual((second_note.sender_id, second_note.content), (self.rider.pk, "<b>收到</b>"))
        self.assertIsNotNone(second_note.created_at)
        for _ in range(2):
            page = self.client.get(url)
            self.assertContains(page, self.owner.first_name)
            self.assertContains(page, self.rider.first_name)
            self.assertContains(page, "exchange-message is-own")
            self.assertContains(page, timezone.localtime(second_note.created_at).strftime("%Y-%m-%d %H:%M:%S"))
            self.assertContains(page, "&lt;b&gt;收到&lt;/b&gt;")
            self.assertNotContains(page, "<b>收到</b>")
            self.assertLess(page.content.index("请在东门集合".encode()), page.content.index("收到".encode()))
            self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(CarpoolMessage.objects.count(), 2)

    def test_pending_rejected_outsider_or_wrong_role_cannot_access(self):
        novel_user = get_user_model().objects.create_user(username="nonstudent", is_staff=True, is_superuser=True)
        for actor in (self.pending, self.rejected, self.outsider, novel_user):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                self.assertEqual(self.client.get(self.url("trip_exchange")).status_code, 403)
                self.assertEqual(self.client.post(self.url("trip_exchange"), {"content": "未授权"}).status_code, 403)
                if actor != novel_user:
                    page = self.client.get(self.url("trip_detail"))
                    self.assertNotContains(page, "拼车成员及联系方式")
                    self.assertNotContains(page, self.profiles["owner"])
        self.assertFalse(CarpoolMessage.objects.exists())

    def test_members_see_confirmed_contacts_and_copy_controls_only_on_detail(self):
        for actor in (self.owner, self.rider):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                page = self.client.get(self.url("trip_detail"))
                self.assertContains(page, "拼车成员及联系方式")
                for key in ("owner", "rider", "peer"):
                    self.assertContains(page, f'tel:{self.profiles[key]}')
                for key in ("pending", "rejected", "outsider"):
                    self.assertNotContains(page, self.profiles[key])
                self.assertContains(page, "data-copy-phone", count=3)
                self.assertIn("no-store", page["Cache-Control"])
                thread = self.client.get(self.url("trip_exchange"))
                self.assertNotContains(thread, self.profiles["owner"])

        self.peer.personnel_enrollment.delete()
        self.assertContains(self.client.get(self.url("trip_detail")), "暂无手机号")

    def test_changing_trip_id_cannot_read_contacts_or_messages(self):
        trip = services.publish(
            self.pending, origin="其他出发地", destination="其他目的地",
            departure_at=self.trip.departure_at, capacity=2,
            cost_mode=CarpoolTrip.CostMode.PER_PERSON, cost_per_person_cents=300,
        )
        app = services.apply(self.outsider, trip.pk)
        services.review(self.pending, app.pk, confirm=True)
        exchange.send_message(self.pending, trip.pk, "另一行程的历史")
        self.client.force_login(self.rider)
        page = self.client.get(self.url("trip_detail", trip))
        self.assertNotContains(page, self.profiles["pending"])
        self.assertNotContains(page, self.profiles["outsider"])
        self.assertEqual(self.client.get(self.url("trip_exchange", trip)).status_code, 403)
        self.assertNotContains(self.client.get(self.url("trip_exchange")), "另一行程的历史")

    def test_withdrawal_revokes_access_but_keeps_existing_messages(self):
        exchange.send_message(self.rider, self.trip.pk, "撤回前留言")
        services.withdraw(self.rider, self.rider_application.pk)
        self.client.force_login(self.rider)
        self.assertNotContains(self.client.get(self.url("trip_detail")), self.profiles["owner"])
        self.assertEqual(self.client.get(self.url("trip_exchange")).status_code, 403)
        self.assertEqual(self.client.post(self.url("trip_exchange"), {"content": "撤回后"}).status_code, 403)
        with self.assertRaises(PermissionDenied):
            exchange.contact_members(self.rider, self.trip.pk)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.url("trip_exchange")), "撤回前留言")
        self.assertNotContains(self.client.get(self.url("trip_detail")), self.profiles["rider"])

    def test_completed_trip_retains_read_only_history_and_removes_phones(self):
        exchange.send_message(self.rider, self.trip.pk, "已到达")
        services.close_trip(self.owner, self.trip.pk, complete=True, now=self.trip.departure_at)
        for actor in (self.owner, self.rider, self.peer):
            self.client.force_login(actor)
            page = self.client.get(self.url("trip_detail"))
            self.assertNotContains(page, "tel:")
            thread = self.client.get(self.url("trip_exchange"))
            self.assertContains(thread, "已到达")
            self.assertNotContains(thread, "发送留言")
            self.assertEqual(self.client.post(self.url("trip_exchange"), {"content": "已完成"}).status_code, 409)
        self.client.force_login(self.pending)
        self.assertEqual(self.client.get(self.url("trip_exchange")).status_code, 403)
        self.assertEqual(CarpoolMessage.objects.count(), 1)

    def test_canceled_trip_history_retained_for_owner_only(self):
        exchange.send_message(self.rider, self.trip.pk, "取消前留言")
        services.close_trip(self.owner, self.trip.pk, complete=False)
        self.rider_application.refresh_from_db()
        self.assertEqual(self.rider_application.status, CarpoolApplication.Status.TRIP_CANCELLED)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.url("trip_exchange")), "取消前留言")
        self.assertNotContains(self.client.get(self.url("trip_detail")), "tel:")
        self.assertEqual(self.client.post(self.url("trip_exchange"), {"content": "已取消"}).status_code, 409)
        for actor in (self.rider, self.pending):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(self.url("trip_exchange")).status_code, 403)
        self.assertEqual(CarpoolMessage.objects.count(), 1)

    def test_message_length_blank_input_csrf_and_history_pagination(self):
        self.client.force_login(self.owner)
        url = self.url("trip_exchange")
        for content in ("   ", "字" * 1001):
            self.assertEqual(self.client.post(url, {"content": content}).status_code, 400)
        secure_client = Client(enforce_csrf_checks=True)
        secure_client.force_login(self.owner)
        self.assertEqual(secure_client.post(url, {"content": "无令牌"}).status_code, 403)
        self.assertFalse(CarpoolMessage.objects.exists())
        CarpoolMessage.objects.bulk_create([
            CarpoolMessage(trip=self.trip, sender=self.owner, content=f"留言-{index:03}")
            for index in range(51)
        ])
        newest = self.client.get(url)
        self.assertNotContains(newest, "留言-000")
        self.assertContains(newest, "留言-050")
        self.assertContains(newest, "更早留言")
        older = self.client.get(url, {"page": 2})
        self.assertContains(older, "留言-000")
        self.assertNotContains(older, "留言-050")
