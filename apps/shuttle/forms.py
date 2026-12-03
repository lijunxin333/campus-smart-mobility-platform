# 文件用途：班车查询与运营表单
# 所属模块：班车管理
# 架构层次：表示层
# 主要职责：处理班次筛选、排班生成、临时班次、车辆分配、签到、运力估算和预约名单的输入。

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from django import forms
from django.core.files.base import ContentFile

from .models import ShuttleBooking, ShuttleRoute, ShuttleTrip
from .services.capacity import CapacityWindow
from .services.seat_limits import HUB_SEAT_LIMIT


MAX_TIMETABLE_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TIMETABLE_IMAGE_PIXELS = 20_000_000


class TimetableImageForm(forms.Form):
    image = forms.FileField(label="官方时刻表图片", widget=forms.ClearableFileInput(
        attrs={"accept": "image/png,image/jpeg"},
    ))

    def clean_image(self):
        upload = self.cleaned_data["image"]
        if upload.size > MAX_TIMETABLE_IMAGE_BYTES:
            raise forms.ValidationError("图片不能超过 5 MiB。")
        expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(Path(upload.name).suffix.lower())
        if not expected:
            raise forms.ValidationError("请上传 PNG 或 JPEG 图片。")
        output = BytesIO()
        try:
            with Image.open(upload, formats=["PNG", "JPEG"]) as source:
                if source.format != expected:
                    raise forms.ValidationError("扩展名和实际图片格式不一致。")
                if source.width * source.height > MAX_TIMETABLE_IMAGE_PIXELS:
                    raise forms.ValidationError("图片像素数不能超过 2000 万。")
                if getattr(source, "is_animated", False):
                    raise forms.ValidationError("请上传单帧时刻表图片。")
                image = ImageOps.exif_transpose(source).convert("RGBA" if expected == "PNG" else "RGB")
                image.info.clear()
                image.save(output, format=expected, optimize=True)
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
            raise forms.ValidationError("无法读取有效的 PNG 或 JPEG 图片。") from exc
        if output.tell() > MAX_TIMETABLE_IMAGE_BYTES:
            raise forms.ValidationError("处理后的图片超过 5 MiB，请缩小图片后重试。")
        return ContentFile(output.getvalue(), name="image.png" if expected == "PNG" else "image.jpg")


class GenerateTripsForm(forms.Form):
    start = forms.DateField(label="开始日期", widget=forms.DateInput(attrs={"type": "date"}))
    days = forms.IntegerField(label="展望天数", min_value=1, max_value=30, initial=30)


class TripFilterForm(forms.Form):
    date = forms.DateField(label="运营日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    kind = forms.ChoiceField(
        label="线路类型", required=False, choices=[("", "全部"), *[(value, label) for value, label in ShuttleRoute.Kind.choices
                                            if value != ShuttleRoute.Kind.HOLIDAY]],
    )


class DateTripFilterForm(TripFilterForm):
    archived_timetables = forms.BooleanField(label="查看旧通勤与实践班次", required=False)
    source = forms.ChoiceField(label="班次来源", required=False, choices=[("", "全部"), *ShuttleTrip.Source.choices])
    status = forms.ChoiceField(label="班次状态", required=False, choices=[("", "全部"), *ShuttleTrip.Status.choices])


class ShuttleSearchForm(TripFilterForm):
    kind = forms.CharField(required=False, widget=forms.HiddenInput)
    origin = forms.CharField(label="出发地", max_length=120, required=False)
    destination = forms.CharField(label="目的地", max_length=120, required=False)


class TemporaryTripForm(forms.Form):
    route = forms.ModelChoiceField(label="线路和方向", queryset=ShuttleRoute.objects.filter(
        is_active=True, kind=ShuttleRoute.Kind.HUB, timetable_only=False,
    ).select_related("origin_campus", "destination_campus"))
    operating_date = forms.DateField(label="运营日期", widget=forms.DateInput(attrs={"type": "date"}))
    departure_time = forms.TimeField(label="发车时间", widget=forms.TimeInput(attrs={"type": "time"}))
    capacity = forms.IntegerField(label="预约容量", initial=HUB_SEAT_LIMIT, min_value=1, max_value=HUB_SEAT_LIMIT)
    boarding_address = forms.CharField(label="上车位置（留空沿用线路）", required=False, max_length=200)
    plate = forms.CharField(label="可选车牌", required=False, max_length=24)
    expected_fare_cents = forms.IntegerField(widget=forms.HiddenInput, required=False, min_value=0)
    request_id = forms.UUIDField(widget=forms.HiddenInput)


class HubDraftForm(forms.Form):
    capacity = forms.IntegerField(label="预约容量", min_value=1, max_value=HUB_SEAT_LIMIT)
    boarding_address = forms.CharField(label="上车位置", max_length=200)
    plate = forms.CharField(label="可选车牌", required=False, max_length=24)


class OnsiteCheckInForm(forms.Form):
    code = forms.RegexField(
        label="现场签到码", regex=r"^[0-9a-fA-F]{16}$", max_length=16,
        widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "characters"}),
        error_messages={"invalid": "请输入现场展示的 16 位签到码。"},
    )


class CapacityFilterForm(forms.Form):
    operating_date = forms.DateField(label="运营日期", widget=forms.DateInput(attrs={"type": "date"}))
    route = forms.ModelChoiceField(label="线路", queryset=ShuttleRoute.objects.filter(is_active=True, kind=ShuttleRoute.Kind.HUB, timetable_only=False))
    direction = forms.CharField(
        label="方向快照", max_length=240, required=False,
        help_text="留空使用线路当前方向。查询旧方向时可填写该班次显示的原方向。",
    )
    start_time = forms.TimeField(label="时段开始", widget=forms.TimeInput(attrs={"type": "time"}))
    end_time = forms.TimeField(label="时段结束", widget=forms.TimeInput(attrs={"type": "time"}))
    vehicle_capacity = forms.IntegerField(label="拟用车辆座位数", min_value=1, max_value=32767)

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("start_time")
        end = cleaned.get("end_time")
        if start is not None and end is not None and start >= end:
            self.add_error("end_time", "结束时间必须晚于开始时间。")
        return cleaned

    def window(self):
        return CapacityWindow(
            **{key: self.cleaned_data[key] for key in ("operating_date", "route", "direction", "start_time", "end_time")},
        )


class CapacityAddForm(CapacityFilterForm):
    operating_date = forms.DateField(widget=forms.HiddenInput)
    route = forms.ModelChoiceField(queryset=ShuttleRoute.objects.all(), widget=forms.HiddenInput)
    direction = forms.CharField(max_length=240, required=False, widget=forms.HiddenInput)
    start_time = forms.TimeField(widget=forms.HiddenInput)
    end_time = forms.TimeField(widget=forms.HiddenInput)
    vehicle_capacity = forms.IntegerField(min_value=1, max_value=32767, widget=forms.HiddenInput)

    departure_time = forms.TimeField(label="发车时间", widget=forms.TimeInput(attrs={"type": "time"}))
    capacity = forms.IntegerField(label="本车次开放座位", min_value=1, max_value=HUB_SEAT_LIMIT)
    request_id = forms.UUIDField(widget=forms.HiddenInput)


class BookingFilterForm(forms.Form):
    status = forms.ChoiceField(
        label="预约状态", required=False, choices=[("", "全部"), *ShuttleBooking.Status.choices],
    )
