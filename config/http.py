# 文件用途：请求错误信息转换
# 所属模块：通用 Web 基础设施
# 架构层次：表示层
# 主要职责：将业务校验和 SQLite 锁冲突转换为页面可显示的信息，将其他异常交给上层处理。

from django.core.exceptions import ValidationError


def error_message(exc):
    if isinstance(exc, ValidationError):
        return " ".join(exc.messages)
    if "locked" in str(exc).lower():
        return "数据库正在处理其他操作，请稍后重试。"
    raise exc
