# 文件用途：统一查询与历史筛选表单
# 所属模块：综合出行
# 架构层次：表示层
# 主要职责：定义出发地、目的地和日期查询条件，以及按日期和状态筛选个人历史的输入。

from django import forms


class PlaceSearchForm(forms.Form):
    origin = forms.CharField(label="出发地", max_length=120, required=False)
    destination = forms.CharField(label="目的地", max_length=120, required=False)
    date = forms.DateField(label="出发日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))


class HistoryFilterForm(forms.Form):
    date = forms.DateField(label="出发日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    status = forms.ChoiceField(label="状态", required=False, choices=[
        ("", "全部"), ("pending", "候补或待确认"), ("confirmed", "已确认"),
        ("checked_in", "已签到"), ("closed", "已结束或取消"),
    ])
