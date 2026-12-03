# 文件用途：人员导入端到端回归测试
# 所属模块：人员导入
# 架构层次：测试
# 主要职责：验证学生和司机名单的预览、确认、查重、错误下载、设密登录、访问权限及事务回滚。

import csv
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import identify_hasher
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import Client, TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from apps.shuttle.models import Driver

from .models import PersonnelEnrollment
from .personnel_files import HEADERS
from .roles import Role


User = get_user_model()


def csv_upload(rows, headers=HEADERS[Role.STUDENT], encoding="utf-8-sig"):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return SimpleUploadedFile("人员名单.csv", output.getvalue().encode(encoding), content_type="text/csv")


def xlsx_upload(rows, role=Role.DRIVER):
    workbook = Workbook()
    workbook.active.append(HEADERS[role])
    for row in rows:
        workbook.active.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return SimpleUploadedFile("人员名单.xlsx", output.getvalue())


def student(identifier, name="测试学生", phone="13800001800"):
    return [identifier, name, phone, "计算机学院", "软件一班"]


class PersonnelAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        admin_group = Group.objects.create(name=Role.SYSTEM_ADMIN)
        cls.operator = User.objects.create_user(username="import_operator", password="fixture-mobility-9")
        cls.operator.groups.add(admin_group)

    def setUp(self):
        self.client.force_login(self.operator)

    def url(self, name, kind="students", *args):
        return reverse("admin:personnel_" + name, args=[kind, *args])

    def preview(self, kind, upload):
        return self.client.post(self.url("import", kind), {"action": "preview", "file": upload}, follow=True)

    def confirm(self, kind, token):
        return self.client.post(self.url("import", kind), {"action": "confirm", "token": token}, follow=True)

    def test_import_five_students_and_sign_in(self):
        landing = self.client.get(reverse("admin:index"))
        self.assertContains(landing, self.url("import"))
        self.assertNotContains(landing, self.url("import", "drivers"))
        rows = [student(f"000{i}", f"测试学生{i}", f"1380000180{i}") for i in range(1, 6)]
        response = self.preview("students", csv_upload(rows, encoding="gb18030"))
        self.assertContains(response, "导入预览")
        state = response.context["state"]
        self.assertEqual(state["preview"]["counts"], {"ready": 5, "skipped": 0, "error": 0})
        self.assertFalse(PersonnelEnrollment.objects.exists())
        result = self.confirm("students", state["token"])
        self.assertContains(result, "导入完成")
        self.assertEqual(len(result.context["state"]["result"]["created"]), 5)
        for identifier, name, phone, college, class_name in rows:
            with self.subTest(identifier=identifier):
                account = User.objects.get(username=identifier)
                enrollment = account.personnel_enrollment
                self.assertEqual(account.first_name, name)
                self.assertEqual(list(account.groups.values_list("name", flat=True)), [Role.STUDENT])
                self.assertFalse(account.is_staff or account.is_superuser or account.has_usable_password())
                self.assertTrue(enrollment.initial_password_pending)
                self.assertEqual((enrollment.student_number, enrollment.student_phone, enrollment.college,
                                  enrollment.class_name), (identifier, phone, college, class_name))
                password_url = self.url("password", "students", account.pk)
                password = f"Fixture-mobility!{identifier}-42"
                self.assertFalse(Client().login(username=identifier, password=password))
                result = self.client.post(password_url, {"new_password1": password, "new_password2": password})
                self.assertRedirects(result, self.url("import"), fetch_redirect_response=False)
                account.refresh_from_db()
                self.assertEqual(identify_hasher(account.password).algorithm, "pbkdf2_sha256")
                self.assertTrue(account.check_password(password))
                self.assertFalse(account.personnel_enrollment.initial_password_pending)
                self.assertEqual(self.client.get(password_url).status_code, 404)
                visitor = Client()
                login = visitor.post(reverse("accounts:login"), {"username": identifier, "password": password})
                self.assertRedirects(login, reverse("accounts:student"))
                for url in (self.url("import"), self.url("template"), self.url("errors"), password_url):
                    self.assertEqual(visitor.get(url).status_code, 403)
                self.assertEqual(visitor.post(self.url("import"), {"action": "confirm"}).status_code, 403)

    def test_driver_import_endpoints_are_retired_and_existing_profile_is_preserved(self):
        driver = Driver.objects.create(code="D100", name="原司机", contact="13900001800")
        for endpoint in ("import", "template", "errors"):
            self.assertEqual(self.client.get(self.url(endpoint, "drivers")).status_code, 404)
        self.assertEqual(self.client.post(self.url("import", "drivers"), {
            "action": "preview", "file": xlsx_upload([["D101","司机","13900001801"]]),
        }).status_code, 404)
        self.assertEqual(Driver.objects.get(), driver)
        self.assertFalse(User.objects.filter(username="D101").exists())

    def test_existing_and_repeated_identifiers_are_skipped_and_confirmation_cannot_replay(self):
        existing = User.objects.create_user(username="S100", first_name="原账号", password="keep-existing")
        response = self.preview("students", csv_upload([student("s100"), student("S200"), student("s200")]))
        state = response.context["state"]
        self.assertEqual(state["preview"]["counts"], {"ready": 1, "skipped": 2, "error": 0})
        result = self.confirm("students", state["token"])
        self.assertEqual(result.context["state"]["result"]["skipped"], 2)
        self.assertContains(self.confirm("students", state["token"]), "预览已失效")
        self.assertEqual(PersonnelEnrollment.objects.count(), 1)
        existing.refresh_from_db()
        self.assertEqual(existing.first_name, "原账号")
        self.assertTrue(existing.check_password("keep-existing"))

    def test_errors_download_and_block_other_valid_rows(self):
        rows = [student("S100"), student("S101", "", "123"), student("=1+2", "异常账号")]
        response = self.preview("students", csv_upload(rows))
        state = response.context["state"]
        self.assertEqual(state["preview"]["counts"], {"ready": 1, "skipped": 0, "error": 2})
        self.assertNotContains(response, "确认导入")
        errors = self.client.get(self.url("errors"))
        self.assertEqual(errors.status_code, 200)
        self.assertIn("attachment", errors["Content-Disposition"])
        reported = list(csv.reader(StringIO(errors.content.decode("utf-8-sig"))))
        self.assertEqual(reported[0], ["行号", "人员编号", "错误原因"])
        self.assertEqual([(row[0], row[1]) for row in reported[1:]], [("3", "S101"), ("4", "")])
        self.assertIn("姓名不能为空", reported[1][2])
        self.assertIn("手机号须为", reported[1][2])
        self.assertContains(self.confirm("students", state["token"]), "含错误的批次不会写入")
        self.assertFalse(PersonnelEnrollment.objects.exists())
        self.assertFalse(User.objects.filter(username__in=["S100", "S101"]).exists())

    def test_format_header_excel_id_and_formula_validation(self):
        response = self.preview("students", csv_upload([student("S100")], (*HEADERS[Role.STUDENT], "角色")))
        self.assertContains(response, "表头必须且只能包含")
        self.assertContains(self.preview("students", SimpleUploadedFile("fake.xlsx", b"fake")), "无法读取文件内容")
        self.assertContains(self.preview("students", SimpleUploadedFile("legacy.xls", b"fake")), "请上传 .csv 或 .xlsx")
        self.assertContains(self.preview("students", SimpleUploadedFile("bad.csv", b'\"broken')), "无法读取文件内容")
        bad_excel = xlsx_upload([student(100), student("S102", "=SUM(1,2)")], Role.STUDENT)
        preview = self.preview("students", bad_excel)
        self.assertContains(preview, "学号须为文本")
        self.assertContains(preview, "姓名不能使用公式")
        self.assertFalse(Driver.objects.exists())

    def test_template_and_protected_confirmation(self):
        for kind, role in (("students", Role.STUDENT),):
            response = self.client.get(self.url("template", kind))
            self.assertEqual(response.status_code, 200)
            self.assertIn(".xlsx", response["Content-Disposition"])
            workbook = load_workbook(BytesIO(response.content))
            self.assertEqual(tuple(cell.value for cell in workbook.active[1]), HEADERS[role])
            self.assertEqual(workbook.active["A2"].number_format, "@")
            workbook.close()

        state = self.preview("students", csv_upload([student("S100")])).context["state"]
        self.assertContains(self.confirm("students", "过期"), "预览已失效")
        self.assertEqual(self.confirm("drivers", state["token"]).status_code, 404)
        enforcing_client = Client(enforce_csrf_checks=True)
        enforcing_client.force_login(self.operator)
        self.assertEqual(enforcing_client.post(self.url("import"), {"action": "preview"}).status_code, 403)
        self.assertEqual(Client().get(self.url("import")).status_code, 302)
        self.assertEqual(self.client.get(self.url("import", "administrators")).status_code, 404)
        self.assertFalse(PersonnelEnrollment.objects.exists())

    def test_new_conflict_after_preview_aborts_batch(self):
        state = self.preview("students", csv_upload([student("S100"), student("S101")])).context["state"]
        User.objects.create_user(username="s101")
        self.assertContains(self.confirm("students", state["token"]), "本批未写入")
        self.assertFalse(User.objects.filter(username="S100").exists())

    def test_integrity_error_rolls_back_entire_student_batch(self):
        upload = xlsx_upload([student("S100"), student("S101")], Role.STUDENT)
        state = self.preview("students", upload).context["state"]
        real_create = PersonnelEnrollment.objects.create

        def create_or_fail(**values):
            if values["user"].username == "S101":
                raise IntegrityError("fixture")
            return real_create(**values)

        with patch.object(PersonnelEnrollment.objects, "create", side_effect=create_or_fail):
            self.assertContains(self.confirm("students", state["token"]), "全部写入已回滚")
        self.assertFalse(Driver.objects.exists())
        self.assertFalse(PersonnelEnrollment.objects.exists())
        self.assertFalse(User.objects.filter(username__in=["S100", "S101"]).exists())
        self.assertFalse(Group.objects.filter(name=Role.DRIVER).exists())

    def test_password_setup_only_for_eligible_imported_accounts(self):
        existing = User.objects.create_user(username="legacy-student", password="existing-credentials")
        student_role = Group.objects.create(name=Role.STUDENT)
        existing.groups.add(student_role)
        self.assertEqual(self.client.get(self.url("password", "students", existing.pk)).status_code, 404)
        state = self.preview("students", csv_upload([student("S100"), student("S101")])).context["state"]
        self.confirm("students", state["token"])
        account = User.objects.get(username="S100")
        promoted = User.objects.get(username="S101")
        promoted.groups.add(self.operator.groups.get())
        self.assertEqual(self.client.get(self.url("password", "students", promoted.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url("password", "drivers", account.pk)).status_code, 404)
        password_url = self.url("password", "students", account.pk)
        self.assertEqual(self.client.post(password_url, {"new_password1": "123", "new_password2": "123"}).status_code, 200)
        account.refresh_from_db()
        self.assertFalse(account.has_usable_password())
        self.assertTrue(account.personnel_enrollment.initial_password_pending)
