# 文件用途：工作台统计筛选表单
# 所属模块：运营统计
# 架构层次：表示层
# 主要职责：接收日期、出发地、目的地和线路，校验开始日期、结束日期与可查询区间。

from django import forms

from apps.shuttle.models import ShuttleRoute


class OperationsFilterForm(forms.Form):
    date = forms.DateField(label="起始日期", widget=forms.DateInput(attrs={"type": "date"}))
    end_date = forms.DateField(
        label="结束日期（可选）", required=False, widget=forms.DateInput(attrs={"type": "date"}),
    )
    origin = forms.CharField(label="出发地", max_length=120, required=False)
    destination = forms.CharField(label="目的地", max_length=120, required=False)
    route = forms.ModelChoiceField(
        label="班车线路", queryset=ShuttleRoute.objects.all(), empty_label="全部线路", required=False,
    )

    def clean(self):
        values = super().clean()
        start = values.get("date")
        end = values.get("end_date")
        if start and end and not 0 <= (end - start).days < 31:
            self.add_error("end_date", "结束日期须在起始日期之后或当天，最多查询 31 天。")
        return values
