# 文件用途：班车运营档案后台
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：注册校区站点、路线、车辆、司机、票价、周期计划和日期例外的管理界面，并控制运营角色的访问。

from django import forms
from django.contrib import admin
from django.db.models import Q
from django.forms.models import BaseInlineFormSet

from apps.accounts.admin import CampusAdminSite
from apps.accounts.roles import Role
from apps.accounts.services import has_role
from apps.catalog.models import Campus, Stop

from .models import Driver, FareRule, RouteStop, ScheduleException, SchedulePlan, ShuttleRoute, Vehicle
from .repositories import log_shuttle_change
from .services.catalog import route_timing_verified, save_fare, validate_fare_period, validate_route_stops


class ShuttleCatalogSite(CampusAdminSite):
    site_header = "班车运营档案"
    index_template = None

    def has_permission(self, request):
        return has_role(request.user, Role.SHUTTLE_ADMIN)


class CatalogAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return has_role(request.user, Role.SHUTTLE_ADMIN)

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False


class RouteStopFormSet(BaseInlineFormSet):
    def clean(self):
        if any(self.errors):
            return
        stops = []
        for form in self.forms:
            if form.cleaned_data and not self._should_delete_form(form):
                stops.append(form.instance)
        if self.instance.boarding_sequence is not None and self.instance.alighting_sequence is not None:
            ordered = validate_route_stops(self.instance, stops)
            if self.instance.supports_reservations and self.instance.timings_confirmed and not route_timing_verified(
                self.instance, ordered
            ):
                raise forms.ValidationError("核实运行时长前，末站到达偏移须大于首站，不能使用全零占位时刻。")
        super().clean()


class RouteStopInline(admin.TabularInline):
    model = RouteStop
    formset = RouteStopFormSet
    extra = 2

    def has_view_permission(self, request, obj=None):
        return has_role(request.user, Role.SHUTTLE_ADMIN)

    has_add_permission = has_view_permission
    has_change_permission = has_view_permission
    has_delete_permission = has_view_permission


class RouteForm(forms.ModelForm):
    class Meta:
        model = ShuttleRoute
        exclude = ("timetable_only", "timetable_image")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.kind != ShuttleRoute.Kind.HOLIDAY:
            self.fields["kind"].choices = [
                (value, label) for value, label in self.fields["kind"].choices
                if value != ShuttleRoute.Kind.HOLIDAY
            ]

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if kind == ShuttleRoute.Kind.HOLIDAY and cleaned.get("is_active"):
            self.add_error("is_active", "旧节假日类别仅保留历史。请通过日期例外配置节假日。")
        if self.instance.pk and kind and kind != self.instance.kind and self.instance.trips.exists():
            self.add_error("kind", "已有日期班次的线路不能更换类别。")
        if kind in (ShuttleRoute.Kind.COMMUTER, ShuttleRoute.Kind.PRACTICE):
            self.instance.timetable_only = True
        elif kind == ShuttleRoute.Kind.HUB:
            self.instance.timetable_only = False
        return cleaned


class RouteAdmin(CatalogAdmin):
    form = RouteForm
    exclude = ("timetable_only", "timetable_image")
    list_display = ("code", "name", "kind", "timetable_only", "timings_confirmed", "is_active")
    list_filter = ("kind", "timetable_only", "timings_confirmed", "is_active")
    inlines = [RouteStopInline]


class HistoricalResourceAdmin(CatalogAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class FareForm(forms.ModelForm):
    class Meta:
        model = FareRule
        fields = ("route", "amount_cents", "effective_from", "effective_until")

    def clean(self):
        cleaned = super().clean()
        if not self.errors:
            for name, value in cleaned.items():
                setattr(self.instance, name, value)
            validate_fare_period(self.instance)
        return cleaned


class FareAdmin(CatalogAdmin):
    form = FareForm
    exclude = ("updated_by",)
    list_display = ("route", "amount_cents", "effective_from", "effective_until")

    def get_readonly_fields(self, request, obj=None):
        return ("route", "amount_cents", "effective_from") if obj else ()

    def save_model(self, request, obj, form, change):
        save_fare(request.user, obj)


class PlanForm(forms.ModelForm):
    weekdays = forms.TypedMultipleChoiceField(
        label="运行星期", widget=forms.CheckboxSelectMultiple, coerce=int, required=False,
        choices=list(enumerate(("周一", "周二", "周三", "周四", "周五", "周六", "周日"))),
    )
    booking_lead_hours = forms.IntegerField(min_value=1, max_value=32767, label="预约提前小时数")

    class Meta:
        model = SchedulePlan
        exclude = ("revision", "weekday_mask", "default_fare_cents")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        mask = 0b0011111 if self.instance._state.adding else self.instance.weekday_mask
        self.initial["weekdays"] = [day for day in range(7) if mask & (1 << day)]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_active") and not cleaned.get("weekdays"):
            self.add_error("weekdays", "启用的计划至少选择一个运行日。")
        if "weekdays" in cleaned:
            self.instance.weekday_mask = sum(1 << day for day in set(cleaned["weekdays"]))
        route = cleaned.get("route")
        start, end = cleaned.get("effective_from"), cleaned.get("effective_until")
        time = cleaned.get("departure_time")
        if route and route.is_timetable_only and cleaned.get("is_active") and start and time:
            overlap = SchedulePlan.objects.filter(
                route=route, departure_time=time, is_active=True,
            ).exclude(pk=self.instance.pk).filter(
                Q(effective_until__isnull=True) | Q(effective_until__gte=start),
            )
            if end:
                overlap = overlap.filter(effective_from__lte=end)
            if any(mask & self.instance.weekday_mask for mask in overlap.values_list("weekday_mask", flat=True)):
                self.add_error("departure_time", "同一线路已有运行日期重叠的发车时刻。")
        return cleaned


class SchedulePlanAdmin(CatalogAdmin):
    form = PlanForm
    exclude = ("revision", "weekday_mask", "default_fare_cents")
    list_display = ("code", "route", "departure_time", "plan_group", "audience", "effective_from", "is_active")
    list_filter = ("weekday_mask", "audience", "is_active")

    @admin.display(description="固定计划组")
    def plan_group(self, plan):
        return {31: "工作日", 96: "休息日"}.get(plan.weekday_mask, "自定义")

    def save_model(self, request, obj, form, change):
        if change and form.changed_data:
            original = SchedulePlan.objects.get(pk=obj.pk)
            obj.revision = original.revision + 1
        super().save_model(request, obj, form, change)
        if change and form.changed_data:
            log_shuttle_change(request.user, obj, "revise_plan", before={"revision": original.revision},
                               after={"revision": obj.revision})


class ExceptionForm(forms.ModelForm):
    class Meta:
        model = ScheduleException
        exclude = ("updated_by", "fare_override_cents")

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        if (cleaned["scope"] == ScheduleException.Scope.PLAN) != bool(cleaned["plan"]):
            raise forms.ValidationError("指定计划的例外必须选择计划。")
        if cleaned["scope"] == ScheduleException.Scope.CAMPUS_WIDE:
            if cleaned["action"] not in (ScheduleException.Action.SUSPEND, ScheduleException.Action.WEEKEND):
                raise forms.ValidationError("全校例外可以停运或套用休息日计划。")
        elif cleaned["action"] == ScheduleException.Action.WEEKEND:
            raise forms.ValidationError("休息日计划只可按全校日期设置。")
        if cleaned["action"] != ScheduleException.Action.OPERATE and (
            cleaned["departure_time_override"] is not None
            or cleaned["vehicle_override"] is not None
        ):
            raise forms.ValidationError("仅指定计划开行可覆盖发车时间或车辆。")
        return cleaned


class ScheduleExceptionAdmin(CatalogAdmin):
    form = ExceptionForm
    exclude = ("updated_by", "fare_override_cents")
    list_display = ("operating_date", "scope", "plan", "action", "reason")

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


catalog_admin = ShuttleCatalogSite(name="shuttle_catalog")
for model in (Campus, Stop):
    catalog_admin.register(model, CatalogAdmin)
catalog_admin.register(Driver, HistoricalResourceAdmin)
catalog_admin.register(Vehicle, HistoricalResourceAdmin)
catalog_admin.register(ShuttleRoute, RouteAdmin)
catalog_admin.register(FareRule, FareAdmin)
catalog_admin.register(SchedulePlan, SchedulePlanAdmin)
catalog_admin.register(ScheduleException, ScheduleExceptionAdmin)
