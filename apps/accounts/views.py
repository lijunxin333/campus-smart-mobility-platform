"""登录跳转及已停用的司机工作台入口。"""

from django.contrib.auth.views import LoginView
from django.http import HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_safe

from .roles import Role
from .services import has_role


class CampusLoginView(LoginView):
    def form_valid(self, form):
        actor = form.get_user()
        operational_roles = (Role.STUDENT, Role.SHUTTLE_ADMIN, Role.SYSTEM_ADMIN)
        if not actor.is_superuser and has_role(actor, Role.DRIVER) and not any(
            has_role(actor, role) for role in operational_roles
        ):
            form.add_error(None, "司机工作台已停用，仅保留历史档案。")
            return self.form_invalid(form)
        return super().form_valid(form)

    def get_default_redirect_url(self):
        actor = self.request.user
        if actor.is_superuser or has_role(actor, Role.SYSTEM_ADMIN):
            return reverse("admin:index")
        if has_role(actor, Role.SHUTTLE_ADMIN):
            return reverse("accounts:operations")
        if has_role(actor, Role.STUDENT):
            return reverse("accounts:student")
        return super().get_default_redirect_url()


@require_safe
def driver(request):
    return HttpResponse("司机工作台已停用。", status=410, content_type="text/plain; charset=utf-8")
