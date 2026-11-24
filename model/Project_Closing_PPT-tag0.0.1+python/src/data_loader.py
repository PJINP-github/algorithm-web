"""xlsx 读取、站点筛选、百分比与数值归一化。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

import openpyxl


def load_rows(xlsx_path: str) -> list[dict[str, Any]]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    header = [str(h).strip() if h is not None else "" for h in rows[0]]
    result: list[dict[str, Any]] = []
    for raw in rows[1:]:
        if raw is None:
            continue
        if all(v is None or str(v).strip() == "" for v in raw):
            continue
        item: dict[str, Any] = {}
        for idx, name in enumerate(header):
            if not name:
                continue
            item[name] = raw[idx] if idx < len(raw) else None
        result.append(item)
    return result


def filter_by_station(
    rows: Iterable[dict[str, Any]], station_keyword: str
) -> list[dict[str, Any]]:
    keyword = (station_keyword or "").strip()
    if not keyword:
        return []
    matched: list[dict[str, Any]] = []
    for row in rows:
        station = str(row.get("站点") or "")
        if keyword in station:
            matched.append(row)
    return matched


def normalize_percent(value: Any) -> float | None:
    """把 '95%' / 0.95 / 95 / '-' 统一为 0-100 的 float 或 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return round(v * 100.0, 4) if 0.0 < v <= 1.0 else round(v, 4)
    s = str(value).strip()
    if not s or s in {"-", "—", "N/A", "na", "NA"}:
        return None
    if s.endswith("%"):
        s = s[:-1].strip()
        try:
            return round(float(s), 4)
        except ValueError:
            return None
    try:
        v = float(s)
        return round(v * 100.0, 4) if 0.0 < v <= 1.0 else round(v, 4)
    except ValueError:
        return None


def to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().replace(",", "")
    if not s or s in {"-", "—"}:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


_PLACEHOLDER_TEXTS = {"-", "—", "N/A", "na", "NA"}


def is_percent_column(header: Any) -> bool:
    """列名形如 XX率 或含“百分比”时按百分比展示。"""
    name = str(header or "").strip()
    return name.endswith("率") or "百分比" in name


def _pct_text(value: float) -> str:
    v = value * 100.0 if 0.0 < value <= 1.0 else value
    if abs(v - round(v)) < 1e-9:
        return f"{int(round(v))}%"
    return f"{v:.2f}".rstrip("0").rstrip(".") + "%"


def _num_text(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def format_cell(header: Any, value: Any) -> str:
    """把单元格的各种存储形态统一成与原始表格一致的展示文本。

    兼容 Excel 把数字存成文本、以及用户“转换为数字”后的数值形态：
    '85%' / 0.85 / 85 都还原成 85%；'8' / 8.0 / 8 都还原成 8。
    """
    if value is None or isinstance(value, bool):
        return "-"
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")

    percent = is_percent_column(header)
    if isinstance(value, (int, float)):
        return _pct_text(float(value)) if percent else _num_text(float(value))

    text = str(value).strip()
    if not text:
        return "-"
    if text in _PLACEHOLDER_TEXTS or text.endswith("%"):
        return text
    try:
        number = float(text)
    except ValueError:
        return text
    if percent:
        return _pct_text(number)
    return _num_text(number) if number.is_integer() else text


def xlsx_contains_station(xlsx_path: str, keyword: str) -> bool:
    """只读扫描“站点”列判断是否包含关键词；任何异常都按不匹配处理。"""
    kw = str(keyword or "").strip()
    if not kw:
        return False
    try:
        wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
    except Exception:
        return False
    try:
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            return False
        names = [str(h).strip() if h is not None else "" for h in header]
        if "站点" not in names:
            return False
        idx = names.index("站点")
        for row in rows:
            if idx < len(row) and kw in str(row[idx] or ""):
                return True
        return False
    except Exception:
        return False
    finally:
        wb.close()
