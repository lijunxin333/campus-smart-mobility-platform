# 文件用途：拼车交流空间与联系方式授权
# 所属模块：学生拼车
# 架构层次：业务逻辑层
# 主要职责：依据实时行程和申请状态读取交流内容、共享联系方式并保存留言。

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction

from apps.accounts.roles import Role
from apps.accounts.services import require_role

from . import repositories
from .models import CarpoolApplication, CarpoolMessage, CarpoolTrip


def can_view(trip, actor, application=None):
    return trip.publisher_id == actor.pk or (
        trip.status != CarpoolTrip.Status.CANCELLED
        and application is not None
        and application.trip_id == trip.pk and application.applicant_id == actor.pk
        and application.status == CarpoolApplication.Status.CONFIRMED
    )


def _require_member(trip, actor):
    require_role(actor, Role.STUDENT)
    application = None
    if trip.publisher_id != actor.pk:
        application = trip.applications.filter(applicant=actor).first()
    if not can_view(trip, actor, application):
        raise PermissionDenied


@transaction.atomic
def contact_members(actor, trip_id):
    trip = CarpoolTrip.objects.select_related("publisher").get(pk=trip_id)
    _require_member(trip, actor)
    if trip.status == CarpoolTrip.Status.OPEN:
        return repositories.exchange_members(trip, include_phones=True)
    return []


@transaction.atomic
def conversation(actor, trip_id, page_number):
    trip = CarpoolTrip.objects.select_related("publisher").get(pk=trip_id)
    _require_member(trip, actor)
    page = Paginator(repositories.exchange_messages(trip), 50).get_page(page_number)
    return {
        "trip": trip, "history": list(reversed(page.object_list)), "page": page,
        "members": repositories.exchange_members(trip, include_phones=False),
        "can_send": trip.status == CarpoolTrip.Status.OPEN,
    }


@transaction.atomic
def send_message(actor, trip_id, content):
    trip = CarpoolTrip.objects.get(pk=trip_id)
    _require_member(trip, actor)
    if trip.status != CarpoolTrip.Status.OPEN:
        raise ValidationError("该行程已关闭，只能查看历史留言。")
    content = content.strip()
    if not content or len(content) > CarpoolMessage.MAX_CONTENT_LENGTH or "\x00" in content:
        raise ValidationError(f"请输入 1–{CarpoolMessage.MAX_CONTENT_LENGTH} 字的有效留言。")
    return repositories.add_exchange_message(trip, actor, content)
