# 文件用途：人员名单解析与模板生成
# 所属模块：人员导入
# 架构层次：表示层（文件输入适配）
# 主要职责：识别 CSV 和 XLSX，检查文件限制、表头与字段格式，并生成保留文本编号格式的 Excel 模板。

import csv
import re
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import PurePath
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from django.core.exceptions import ValidationError
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.styles import Font, PatternFill

from .roles import Role


MAX_UPLOAD_SIZE = 2 * 1024 * 1024
MAX_ROWS = 500
_FORMULA_CELL = object()
_ERROR_CELL = object()
HEADERS = {
    Role.STUDENT: ("学号", "姓名", "手机号", "学院", "班级"),
    Role.DRIVER: ("司机工号", "姓名", "手机号"),
}
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
MOBILE = re.compile(r"(?:1[3-9][0-9]{9}|\+[1-9][0-9]{7,14})")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class ParsedRow:
    line: int
    identifier: str
    values: tuple[str, ...]
    error: str = ""


def _csv_rows(data):
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = data.decode("gb18030")
    reader = csv.reader(StringIO(decoded, newline=""), strict=True)
    line = 1
    for row in reader:
        yield line, row
        line = reader.line_num + 1


def _excel_rows(data):
    with ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        if (
            len(members) > 128 or len(names) != len(members)
            or sum(member.file_size for member in members) > 16 * 1024 * 1024
            or any(member.flag_bits & 1 for member in members)
        ):
            raise ValidationError("Excel 工作簿超出解压限制或包含无法读取的条目。")
        manifest = fromstring(archive.read("[Content_Types].xml"), forbid_dtd=True)
        if not any(node.get("ContentType") == WORKBOOK_TYPE for node in manifest):
            raise ValidationError("只接受标准 .xlsx 工作簿。")

    wb = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        if len(wb.worksheets) != 1:
            raise ValidationError("请使用仅含一个工作表的 Excel 文件。")
        ws = wb.worksheets[0]
        ws.reset_dimensions()
        special_types = {"f": _FORMULA_CELL, "e": _ERROR_CELL}
        for line, cells in enumerate(ws.iter_rows(), start=1):
            yield line, [special_types.get(cell.data_type, cell.value) for cell in cells]
    finally:
        wb.close()


def _check_row(role, line, row, positions):
    labels = HEADERS[role]
    values = tuple(row[pos] if pos < len(row) else None for pos in positions)
    raw_id = values[0]
    max_number = 32 if role == Role.STUDENT else 24
    identifier = raw_id.strip() if isinstance(raw_id, str) else ""
    valid_id = len(identifier) <= max_number and IDENTIFIER.fullmatch(identifier)
    if not valid_id:
        identifier = ""

    if any(value not in ("", None) for value in row[len(labels):]):
        return ParsedRow(line, identifier, (), "该行存在表头之外的数据。")

    limits = (max_number, 100, 16, 100, 100)
    errors = []
    cleaned = []
    for label, value, limit in zip(labels, values, limits):
        if value is _FORMULA_CELL:
            errors.append(f"{label}不能使用公式")
        elif value is _ERROR_CELL:
            errors.append(f"{label}包含 Excel 错误值")
        elif value is None or (isinstance(value, str) and not value.strip()):
            errors.append(f"{label}不能为空")
        elif not isinstance(value, str):
            errors.append(f"{label}须为文本，请将 Excel 单元格设为文本后重新输入")
        else:
            value = value.strip()
            if len(value) > limit or CONTROL.search(value):
                errors.append(f"{label}长度超过 {limit} 字或含控制字符")
            elif label == labels[0] and not IDENTIFIER.fullmatch(value):
                errors.append(f"{label}须以字母或数字开头，仅可含字母、数字、连字符和下划线")
            elif label == "手机号" and not MOBILE.fullmatch(value):
                errors.append("手机号须为大陆 11 位手机号或带 + 区号的国际号码")
        cleaned.append(value.strip() if isinstance(value, str) else "")
    return ParsedRow(line, identifier, tuple(cleaned) if not errors else (), "；".join(errors))


def read_people(role, file):
    extension = PurePath(file.name).suffix.lower()
    if extension not in (".csv", ".xlsx"):
        raise ValidationError("请上传 .csv 或 .xlsx 文件。")
    if file.size > MAX_UPLOAD_SIZE:
        raise ValidationError("文件大小不能超过 2 MiB。")

    data = file.read(MAX_UPLOAD_SIZE + 1)
    if len(data) > MAX_UPLOAD_SIZE:
        raise ValidationError("文件大小不能超过 2 MiB。")
    rows = _csv_rows(data) if extension == ".csv" else _excel_rows(data)
    try:
        _, values = next(rows, (1, []))
        header = [value.strip() if isinstance(value, str) else value for value in values]
        while header and header[-1] in ("", None):
            header.pop()
        labels = HEADERS[role]
        if len(header) != len(labels) or set(header) != set(labels):
            raise ValidationError("表头必须且只能包含：" + "、".join(labels) + "。")
        positions = [header.index(label) for label in labels]
        result = []
        for index, (line, row) in enumerate(rows, 1):
            if index > MAX_ROWS:
                raise ValidationError(f"每批最多允许 {MAX_ROWS} 个数据行（含中间空行）。")
            if any(value not in ("", None) for value in row):
                result.append(_check_row(role, line, row, positions))
        if not result:
            raise ValidationError("文件只有表头或空行，请填写人员数据。")
        return result
    except (
        BadZipFile, DefusedXmlException, InvalidFileException, UnicodeError, csv.Error,
        ParseError, KeyError, ValueError, IndexError, TypeError, OverflowError, OSError, NotImplementedError,
    ) as exc:
        raise ValidationError("无法读取文件内容，请检查编码、文件格式及工作簿完整性。") from exc
    finally:
        rows.close()


def excel_template(role):
    wb = Workbook()
    ws = wb.active
    ws.title = f"{role.label}导入"
    ws.append(HEADERS[role])
    ws.freeze_panes = "A2"
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="A41432")
        cell.font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[cell.column_letter].width = 23
        for row in range(2, MAX_ROWS + 2):
            ws.cell(row, cell.column).number_format = "@"
    output = BytesIO()
    wb.save(output)
    wb.close()
    return output.getvalue()
