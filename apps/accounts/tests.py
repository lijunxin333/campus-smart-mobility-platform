# 文件用途：登录与授权回归测试
# 所属模块：用户管理
# 架构层次：测试
# 主要职责：验证登录跳转、退出、角色权限边界、学生记录归属和司机签到授权。

from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.carpool.models import CarpoolTrip

from .roles import Role
from .services import require_student_owner


class AccountsTests(TestCase):
    password = "Test-only-stage-3-password"

    @classmethod
    def setUpTestData(cls):
        groups = {role: Group.objects.create(name=role) for role in Role}
        users = get_user_model().objects

        cls.student = users.create_user(username="student_a", password=cls.password)
        cls.other_student = users.create_user(username="student_b")
        cls.operator = users.create_user(username="operator", password=cls.password)
        cls.driver = users.create_user(username="driver", password=cls.password)
        cls.system_admin = users.create_user(username="system_admin", password=cls.password)
        cls.root = users.create_superuser(username="test_root", password=cls.password)
        for user, role in (
            (cls.student, Role.STUDENT),
            (cls.other_student, Role.STUDENT),
            (cls.operator, Role.SHUTTLE_ADMIN),
            (cls.driver, Role.DRIVER),
            (cls.system_admin, Role.SYSTEM_ADMIN),
        ):
            user.groups.add(groups[role])

    def test_anonymous_requests_go_to_login(self):
        login_url = reverse("accounts:login")
        for route in ("accounts:student", "accounts:operations", "admin:index"):
            url = reverse(route)
            with self.subTest(route=route):
                response = self.client.get(url)
                self.assertRedirects(response, f"{login_url}?next={url}")

    def test_login_redirects_to_the_role_workspace(self):
        for user, route in (
            (self.student, "accounts:student"),
            (self.operator, "accounts:operations"),
            (self.system_admin, "admin:index"),
            (self.root, "admin:index"),
        ):
            with self.subTest(role=route):
                client = Client()
                response = client.post(reverse("accounts:login"), {
                    "username": user.username, "password": self.password,
                })
                self.assertRedirects(response, reverse(route))
                self.assertEqual(client.session[SESSION_KEY], str(user.pk))

    def test_wrong_password_does_not_open_a_session(self):
        response = self.client.post(reverse("accounts:login"), {
            "username": self.student.username, "password": "wrong",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_login_preserves_local_next_and_rejects_external_redirects(self):
        login_url = reverse("accounts:login")
        for next_url, expected in (
            ("/me/?page=2", "/me/?page=2"),
            ("https://example.org/", "/me/"),
        ):
            with self.subTest(next_url=next_url):
                response = Client().post(login_url, {
                    "username": self.student.username, "password": self.password, "next": next_url,
                })
                self.assertRedirects(response, expected)

    def test_login_and_logout_require_csrf_and_logout_requires_post(self):
        client = Client(enforce_csrf_checks=True)
        login_url = reverse("accounts:login")
        logout_url = reverse("accounts:logout")
        credentials = {"username": self.student.username, "password": self.password}
        self.assertEqual(client.post(login_url, credentials).status_code, 403)
        client.get(login_url)
        credentials["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(login_url, credentials), reverse("accounts:student"))
        self.assertEqual(client.get(logout_url).status_code, 405)
        self.assertEqual(client.post(logout_url).status_code, 403)
        self.assertIn(SESSION_KEY, client.session)
        token = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(logout_url, {"csrfmiddlewaretoken": token}), reverse("mobility:home"))
        self.assertNotIn(SESSION_KEY, client.session)
        self.assertRedirects(client.get("/me/"), f"{login_url}?next=/me/")

    def test_workspace_access_is_limited_to_the_assigned_role(self):
        routes = ("accounts:student", "accounts:operations", "admin:index")
        for user, allowed in zip((self.student, self.operator, self.system_admin), routes):
            for route in routes:
                with self.subTest(actor=user.username, route=route):
                    client = Client()
                    client.force_login(user)
                    response = client.get(reverse(route))
                    self.assertEqual(response.status_code, 200 if route == allowed else 403)

    def test_forged_admin_write_from_student_has_no_effect(self):
        self.client.force_login(self.student)
        url = reverse("admin:auth_user_change", args=[self.other_student.pk])
        response = self.client.post(url, {"first_name": "unauthorized", "is_active": ""})
        self.assertEqual(response.status_code, 403)
        self.other_student.refresh_from_db()
        self.assertEqual(self.other_student.first_name, "")
        self.assertTrue(self.other_student.is_active)

    def test_system_admin_dashboard_links_to_the_user_list(self):
        self.client.force_login(self.system_admin)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, reverse("admin:auth_user_changelist"))
        self.assertNotContains(response, reverse("admin:auth_group_changelist"))

    def test_system_admin_can_manage_an_ordinary_account(self):
        self.client.force_login(self.system_admin)
        url = reverse("admin:auth_user_change", args=[self.other_student.pk])
        response = self.client.post(url, {
            "first_name": "已核对", "last_name": "", "is_active": "on",
            "groups": [Group.objects.get(name=Role.DRIVER).pk], "_save": "Save",
        })
        self.assertEqual(response.status_code, 302)
        self.other_student.refresh_from_db()
        self.assertEqual(self.other_student.first_name, "已核对")
        self.assertTrue(self.other_student.groups.filter(name=Role.DRIVER).exists())

    def test_system_admin_cannot_grant_privileges_or_edit_privileged_accounts(self):
        self.client.force_login(self.system_admin)
        url = reverse("admin:auth_user_change", args=[self.other_student.pk])
        response = self.client.post(url, {
            "first_name": "unauthorized", "last_name": "", "is_active": "on",
            "groups": [Group.objects.get(name=Role.SYSTEM_ADMIN).pk], "is_superuser": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("groups", response.context["adminform"].form.errors)
        self.other_student.refresh_from_db()
        self.assertFalse(self.other_student.is_superuser)
        self.assertEqual(self.other_student.first_name, "")
        self.assertFalse(self.other_student.groups.filter(name=Role.SYSTEM_ADMIN).exists())
        for user in (self.system_admin, self.root):
            response = self.client.get(reverse("admin:auth_user_change", args=[user.pk]), follow=True)
            self.assertNotContains(response, 'name="first_name"')
        password_url = reverse("admin:auth_user_password_change", args=[self.other_student.pk])
        self.assertEqual(self.client.get(password_url).status_code, 403)

    def test_student_owner_check_blocks_cross_account_writes(self):
        trip = CarpoolTrip.objects.create(
            publisher=self.student, origin="校门", destination="市区", capacity=1,
            departure_at=timezone.now(), cost_mode=CarpoolTrip.CostMode.NEGOTIABLE,
            cost_note="见面协商",
        )
        require_student_owner(self.student, trip.publisher_id)
        for actor in (self.other_student, self.operator, AnonymousUser()):
            with self.assertRaises(PermissionDenied):
                require_student_owner(actor, trip.publisher_id)
                trip.status = CarpoolTrip.Status.CANCELLED
                trip.save(update_fields=["status"])
        trip.refresh_from_db()
        self.assertEqual(trip.status, CarpoolTrip.Status.OPEN)

    def test_driver_login_and_old_workspace_are_retired_without_changing_account(self):
        response = self.client.post(reverse("accounts:login"), {
            "username": self.driver.username, "password": self.password,
        })
        self.assertContains(response, "司机工作台已停用")
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(reverse("accounts:driver")).status_code, 410)
        self.assertTrue(self.driver.is_active)
        self.assertTrue(self.driver.groups.filter(name=Role.DRIVER).exists())

    def test_driver_retirement_preserves_student_role_on_same_account(self):
        self.driver.groups.add(Group.objects.get(name=Role.STUDENT))
        response = self.client.post(reverse("accounts:login"), {
            "username": self.driver.username, "password": self.password,
        })
        self.assertRedirects(response, reverse("accounts:student"))
