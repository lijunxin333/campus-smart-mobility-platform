# 文件用途：拼车查询、发布与处置表单
# 所属模块：学生拼车
# 架构层次：表示层
# 主要职责：接收出发地点、时间和费用等输入，并校验发布资料、管理筛选项和取消原因。

from django import forms

from .models import CarpoolMessage, CarpoolTrip


class TripSearchForm(forms.Form):
    origin = forms.CharField(label="出发地关键词", max_length=120, required=False)
    destination = forms.CharField(label="目的地关键词", max_length=120, required=False)
    date = forms.DateField(label="出发日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))


class PublishTripForm(forms.ModelForm):
    departure_at = forms.DateTimeField(
        label="出发时间", widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )
    cost_per_person_cents = forms.IntegerField(
        label="人均分摊（分）", required=False, min_value=0, max_value=2147483647,
    )

    class Meta:
        model = CarpoolTrip
        fields = (
            "origin", "destination", "waypoint", "departure_at", "capacity",
            "cost_mode", "cost_per_person_cents", "cost_note", "description",
        )
        labels = {
            "origin": "出发地", "destination": "目的地", "waypoint": "途经地点",
            "capacity": "可提供座位", "cost_mode": "费用方式",
            "cost_note": "费用协商说明", "description": "行程说明",
        }
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("cost_mode")
        amount = cleaned.get("cost_per_person_cents")
        if mode == CarpoolTrip.CostMode.PER_PERSON and amount is None:
            self.add_error("cost_per_person_cents", "请填写人均金额，可填 0。")
        if mode == CarpoolTrip.CostMode.NEGOTIABLE:
            if amount is not None:
                self.add_error("cost_per_person_cents", "选择协商说明时，请留空金额。")
            if not cleaned.get("cost_note"):
                self.add_error("cost_note", "请填写费用协商说明。")
        return cleaned


class ModerationFilterForm(forms.Form):
    date = forms.DateField(label="出发日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    status = forms.ChoiceField(
        label="行程状态", required=False, choices=[("", "全部"), *CarpoolTrip.Status.choices],
    )


class ModerationReasonForm(forms.Form):
    reason = forms.CharField(label="处置原因", strip=True, max_length=240)


class ExchangeMessageForm(forms.Form):
    content = forms.CharField(
        label="留言内容", max_length=CarpoolMessage.MAX_CONTENT_LENGTH,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
