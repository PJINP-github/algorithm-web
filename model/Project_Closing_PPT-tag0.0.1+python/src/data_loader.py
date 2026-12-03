"""xlsx / accuracy.json 读取、站点筛选、百分比与数值归一化。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path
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


# ---------------------------------------------------------------------------
# accuracy.json 兼容
# ---------------------------------------------------------------------------

_AUDIT_CORRECT = 1
_AUDIT_WRONG = 2
_AUDIT_PROBLEM = 3


def find_metadata_value(node: Any, *target_keys: str) -> str:
    """在嵌套 dict/list 中按大小写不敏感方式查找第一个非空字段值。"""
    targets = {str(key).casefold() for key in target_keys}

    def walk(value: Any) -> str:
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).casefold() in targets and child is not None:
                    text = str(child).strip()
                    if text:
                        return text
            for child in value.values():
                found = walk(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = walk(child)
                if found:
                    return found
        return ""

    return walk(node)


def load_algo_label_map(path: str | Path | None) -> dict[str, str]:
    """读取算法编码→中文名称映射（离线包 config-*.yaml 的 mapping_rules）。"""
    if not path:
        return {}
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    try:
        import yaml  # PyYAML 已列为模型的运行依赖
    except ImportError:
        return {}
    try:
        data = yaml.safe_load(text) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}

    rules = data.get("mapping_rules")
    labels: dict[str, str] = {}
    if isinstance(rules, dict):
        candidates = rules.items()
    elif isinstance(rules, list):
        candidates = [
            (str(rule.get("target") or ""), rule.get("matches") or [])
            for rule in rules
            if isinstance(rule, dict)
        ]
    else:
        return {}
    for target, matches in candidates:
        target_name = str(target or "").strip()
        if not target_name:
            continue
        if isinstance(matches, str):
            matches = [matches]
        if not isinstance(matches, (list, tuple)):
            continue
        for match in matches:
            key = str(match or "").strip().casefold()
            if key:
                labels[key] = target_name
    return labels


def _int_or(value: Any, default: int = 0) -> int:
    parsed = to_int(value)
    return default if parsed is None else parsed


def _rate_from_counts(correct: int, wrong: int) -> float | None:
    detected = correct + wrong
    return round(correct * 100.0 / detected, 2) if detected > 0 else None


def _source_rate(value: Any, fallback: float | None) -> float | None:
    """accuracyRate 为 0-100 数值；浮点 0-1 按占比处理。"""
    if value is None or isinstance(value, bool):
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if isinstance(value, float) and 0.0 < number <= 1.0:
        number *= 100.0
    if number < 0.0 or number > 100.0:
        return fallback
    return round(number, 2)


def _pct_text(value: float | None) -> str:
    if value is None:
        return "-"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}%"


def load_accuracy_json_rows(
    json_path: str, algo_labels: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """把 accuracy.json 转成与 result-2.xlsx 等价的行结构。

    映射口径：
      - 站点：stationName + stationSN（任一均可被站点关键词命中）
      - 算法小类：algoType，命中 mapping_rules 时显示中文名称
      - 点位数量：pointTotal；准确/错误/模糊：imagesData[].auditStatus
        （1=正确，2=错误，3=问题图片；无审核记录时回退到 statistic 汇总字段）
      - 准确率：statistic.accuracyRate；审核后准确率：按 auditStatus 重新计算
    """
    path = Path(json_path)
    payload = json.loads(path.read_text(encoding="utf-8-sig"))

    station_name = find_metadata_value(payload, "stationName", "站点名称", "站名")
    station_sn = find_metadata_value(payload, "stationSN", "stationSn", "站点编号")
    station_parts = list(dict.fromkeys(part for part in (station_name, station_sn) if part))
    if not station_parts:
        raise ValueError(f"accuracy.json 缺少 stationName / stationSN：{path}")
    station_cell = " ".join(station_parts)
    project_name = find_metadata_value(payload, "projectSN", "项目名称")

    if isinstance(payload, dict):
        data = payload.get("data")
        statistics = data.get("statistic") if isinstance(data, dict) else None
        if statistics is None:
            statistics = payload.get("statistic")
    elif isinstance(payload, list):
        statistics = payload
    else:
        statistics = None
    if not isinstance(statistics, list) or not statistics:
        raise ValueError(f"accuracy.json 中没有 data.statistic 数据：{path}")

    grouped: dict[str, dict[str, Any]] = {}
    task_dates: set[str] = set()
    for stat in statistics:
        if not isinstance(stat, dict):
            continue
        algo_type = str(stat.get("algoType") or stat.get("algorithm") or "").strip()
        label = (algo_labels or {}).get(algo_type.casefold(), algo_type)
        if not label:
            continue
        bucket = grouped.setdefault(
            label,
            {
                "total": 0,
                "correct": 0,
                "wrong": 0,
                "problem": 0,
                "audited_correct": 0,
                "audited_wrong": 0,
                "audited_problem": 0,
                "has_audit": False,
                "rate": None,
            },
        )

        images = stat.get("imagesData") or []
        if not isinstance(images, list):
            images = []
        statuses: Counter[int] = Counter()
        for item in images:
            if not isinstance(item, dict):
                continue
            try:
                status = int(item.get("auditStatus", 0))
            except (TypeError, ValueError):
                status = 0
            statuses[status if status in (_AUDIT_CORRECT, _AUDIT_WRONG, _AUDIT_PROBLEM) else 0] += 1
        has_audit = any(statuses[key] for key in (_AUDIT_CORRECT, _AUDIT_WRONG, _AUDIT_PROBLEM))

        if has_audit:
            correct = statuses[_AUDIT_CORRECT]
            wrong = statuses[_AUDIT_WRONG]
            problem = statuses[_AUDIT_PROBLEM]
            audited_correct, audited_wrong, audited_problem = correct, wrong, problem
        else:
            correct = _int_or(stat.get("correct"))
            wrong = _int_or(stat.get("inaccuracy"))
            problem = _int_or(stat.get("blur"))
            audited_correct = audited_wrong = audited_problem = 0

        point_total = _int_or(stat.get("pointTotal"), len(images))
        if point_total <= 0:
            point_total = len(images)
        bucket["total"] += point_total
        bucket["correct"] += correct
        bucket["wrong"] += wrong
        bucket["problem"] += problem
        bucket["has_audit"] = bucket["has_audit"] or has_audit
        if has_audit:
            bucket["audited_correct"] += audited_correct
            bucket["audited_wrong"] += audited_wrong
            bucket["audited_problem"] += audited_problem
        rate = _source_rate(stat.get("accuracyRate"), _rate_from_counts(correct, wrong))
        if rate is not None or bucket["rate"] is None:
            bucket["rate"] = rate

        task_date = find_metadata_value(stat, "taskDate", "taskRunTime", "statisticDate")
        if task_date:
            task_dates.add(task_date)

    rows: list[dict[str, Any]] = []
    for label, bucket in grouped.items():
        raw_rate = bucket["rate"]
        if raw_rate is None:
            raw_rate = _rate_from_counts(bucket["correct"], bucket["wrong"])
        audited_detected = bucket["audited_correct"] + bucket["audited_wrong"]
        audited_rate = raw_rate
        if bucket["has_audit"] and audited_detected > 0:
            audited_rate = _rate_from_counts(bucket["audited_correct"], bucket["audited_wrong"])
        rows.append(
            {
                "站点": station_cell,
                "项目名称": project_name,
                "算法小类": label,
                "任务日期": ",".join(sorted(task_dates)),
                "点位数量": bucket["total"],
                "准确数量": bucket["correct"],
                "审核后准确数量": (
                    bucket["audited_correct"] if bucket["has_audit"] else bucket["correct"]
                ),
                "拍照模糊数量": bucket["problem"],
                "审核后拍照模糊数量": (
                    bucket["audited_problem"] if bucket["has_audit"] else bucket["problem"]
                ),
                "准确率": _pct_text(raw_rate),
                "审核后准确率": _pct_text(audited_rate),
            }
        )
    return rows


def load_rows_from_source(
    path: str, algo_labels: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """按扩展名选择解析器：.json 走 accuracy.json，其余按 xlsx 处理。"""
    suffix = Path(str(path)).suffix.lower()
    if suffix == ".json":
        return load_accuracy_json_rows(path, algo_labels)
    if suffix in (".xlsx", ".xlsm"):
        return load_rows(path)
    raise ValueError(
        f"不支持的数据文件类型：{suffix or '(无扩展名)'}，仅支持 .xlsx / .json"
    )


def read_source_station_name(path: str) -> str:
    """读取数据源自带的站点名称：accuracy.json 取 stationName，缺省回退 stationSN。

    仅用于“未手动填写站点名称”时自动补全；xlsx 或任何异常一律返回空串，
    交由调用方走原有的手动输入/匹配逻辑。
    """
    p = Path(str(path))
    if p.suffix.lower() != ".json":
        return ""
    try:
        payload = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return ""
    if not isinstance(payload, (dict, list)):
        return ""
    station_name = find_metadata_value(payload, "stationName", "站点名称", "站名")
    if station_name:
        return station_name
    return find_metadata_value(payload, "stationSN", "stationSn", "站点编号")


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
