# 文件用途：批量导入管理页面
# 所属模块：人员导入
# 架构层次：表示层
# 主要职责：接收文件上传，管理预览和确认会话，响应模板与错误报告下载，并调用服务完成导入与初始设密。

import csv
import secrets
import time

from django import forms
from django.contrib import messages
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from config.http import error_message

from .models import PersonnelEnrollment
from .personnel_files import HEADERS, MAX_ROWS, MAX_UPLOAD_SIZE, XLSX_TYPE, excel_template
from .personnel_import import ImportConflict, commit_people, eligible_enrollment, preview_people, set_initial_password
from .roles import Role
from .services import require_system_admin


ROLES = {"students": Role.STUDENT}
STATE_LIFETIME = 30 * 60


class PersonnelUploadForm(forms.Form):
    file = forms.FileField(
        label="人员文件",
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,.xlsx"}),
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > MAX_UPLOAD_SIZE:
            raise ValidationError("文件大小不能超过 2 MiB。")
        return upload


def _role(kind):
    try:
        return ROLES[kind]
    except KeyError as exc:
        raise Http404 from exc


def _state_key(kind):
    return f"personnel_import_{kind}"


def _state(request, kind):
    key = _state_key(kind)
    state = request.session.get(key)
    if state and (state["actor"] != request.user.pk or time.time() - state["time"] > STATE_LIFETIME):
        del request.session[key]
        return None
    return state


def _context(request, site, kind, role, title):
    request.current_app = site.name
    return {
        **site.each_context(request),
        "title": title,
        "role": role,
        "kind": kind,
        "import_url": reverse("admin:personnel_import", args=[kind]),
        "template_url": reverse("admin:personnel_template", args=[kind]),
        "errors_url": reverse("admin:personnel_errors", args=[kind]),
    }


@require_http_methods(["GET", "POST"])
def import_page(request, kind, *, site):
    require_system_admin(request.user)
    role = _role(kind)
    form = PersonnelUploadForm()
    state = _state(request, kind)
    key = _state_key(kind)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "preview":
            request.session.pop(key, None)
            state = None
            form = PersonnelUploadForm(request.POST, request.FILES)
            if form.is_valid():
                try:
                    preview = preview_people(request.user, role, form.cleaned_data["file"])
                except ValidationError as exc:
                    form.add_error("file", exc)
                else:
                    request.session[key] = {
                        "actor": request.user.pk, "time": time.time(), "token": secrets.token_urlsafe(24),
                        "preview": preview,
                    }
                    return redirect("admin:personnel_import", kind=kind)
        elif action == "confirm":
            token = request.POST.get("token", "")
            if (
                not state or "preview" not in state or not token.isascii()
                or not secrets.compare_digest(state["token"], token)
            ):
                messages.error(request, "预览已失效或已被处理，请重新上传。")
            else:
                preview = state["preview"]
                try:
                    created = commit_people(request.user, role, preview)
                except ImportConflict as exc:
                    request.session.pop(key, None)
                    messages.error(request, exc.message)
                except ValidationError as exc:
                    messages.error(request, "；".join(exc.messages))
                except IntegrityError:
                    request.session.pop(key, None)
                    messages.error(request, "数据库约束拒绝了本批数据，全部写入已回滚。请重新预览。")
                except OperationalError as exc:
                    messages.error(request, error_message(exc))
                else:
                    request.session[key] = {
                        "actor": request.user.pk, "time": time.time(),
                        "result": {"created": created, "skipped": preview["counts"]["skipped"]},
                    }
            return redirect("admin:personnel_import", kind=kind)
        elif action == "discard":
            request.session.pop(key, None)
            return redirect("admin:personnel_import", kind=kind)
        else:
            return HttpResponse("未知导入操作。", status=400)

    context = _context(request, site, kind, role, f"{role.label}批量导入")
    pending = PersonnelEnrollment.objects.select_related("user").filter(
        role=role, initial_password_pending=True, user__is_active=True,
        user__is_staff=False, user__is_superuser=False,
    ).order_by("-imported_at", "-pk")
    return render(request, "accounts/personnel/import.html", {
        **context, "form": form, "state": state, "headers": HEADERS[role], "max_rows": MAX_ROWS,
        "pending_page": Paginator(pending, 30).get_page(request.GET.get("page")),
    })


@require_GET
def download_template(request, kind, *, site):
    require_system_admin(request.user)
    role = _role(kind)
    response = HttpResponse(excel_template(role), content_type=XLSX_TYPE)
    response["Content-Disposition"] = f'attachment; filename="{kind}-import-template.xlsx"'
    return response


@require_GET
def download_errors(request, kind, *, site):
    require_system_admin(request.user)
    _role(kind)
    state = _state(request, kind)
    if not state or "preview" not in state or not state["preview"]["counts"]["error"]:
        raise Http404
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{kind}-import-errors.csv"'
    writer = csv.writer(response)
    writer.writerow(("行号", "人员编号", "错误原因"))
    for row in state["preview"]["rows"]:
        if row["status"] == "error":
            writer.writerow((row["line"], row["identifier"], row["reason"]))
    return response


@sensitive_post_parameters("new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
def password_page(request, kind, user_id, *, site):
    require_system_admin(request.user)
    role = _role(kind)
    enrollment = eligible_enrollment(request.user, role, user_id)
    if enrollment is None:
        raise Http404("这不是可设置初始密码的账号。")

    form = SetPasswordForm(enrollment.user, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            set_initial_password(request.user, role, user_id, form.cleaned_data["new_password1"])
        except ValidationError as exc:
            form.add_error("new_password1", exc)
        except OperationalError as exc:
            form.add_error(None, error_message(exc))
        else:
            messages.success(request, f"{enrollment.user.username} 的初始密码已设置。")
            return redirect("admin:personnel_import", kind=kind)

    return render(request, "accounts/personnel/password.html", {
        **_context(request, site, kind, role, "设置初始密码"),
        "form": form, "account": enrollment.user,
    })
