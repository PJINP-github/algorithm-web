from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from .xlsx_parser import cell_text


# ---------------- 公共 ----------------

def _parse_date(value: Any) -> datetime | None:
    text = cell_text(value)
    if not text:
        return None
    for fmt in ("%Y年%m月%d日", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return pd.to_datetime(text).to_pydatetime()
    except Exception:
        return None


def _parse_accuracy(value: Any) -> float | None:
    text = cell_text(value).replace("%", "")
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num / 100 if num > 1 else num


def filter_by_owner(df: pd.DataFrame, column: str, owner: str) -> pd.DataFrame:
    if column not in df.columns:
        raise ValueError(f"找不到过滤列 {column!r}，可用列: {list(df.columns)}")
    return df[df[column].apply(lambda v: cell_text(v) == owner)].copy()


def filter_by_window(df: pd.DataFrame, columns: list[str], days: int) -> pd.DataFrame:
    if days <= 0 or not columns:
        return df
    for column in columns:
        if column not in df.columns:
            continue
        cutoff = datetime.now() - timedelta(days=days)
        kept = []
        for _, row in df.iterrows():
            d = _parse_date(row.get(column))
            kept.append(d is not None and d >= cutoff)
        if any(kept):
            return df[kept].copy()
    return df


# ---------------- 详细（会议表述） ----------------

def build_sections(df: pd.DataFrame, cfg: dict[str, Any]) -> dict[str, list[str]]:
    done_values = set(cfg.get("done_status_values") or [])
    pending_values = set(cfg.get("pending_status_values") or [])
    problem_keywords = ("不准", "失败", "模糊", "偏移", "问题", "异常", "误报")

    sections = {"done": [], "found": [], "solved": [], "unresolved": [], "eta": []}

    for _, row in df.iterrows():
        station = cell_text(row.get("站点"))
        project = cell_text(row.get("项目"))
        status = cell_text(row.get("当前状态"))
        overdue = cell_text(row.get("是否逾期"))
        notes = cell_text(row.get("情况说明"))
        accuracy = cell_text(row.get("当前准确率"))
        plan_date = cell_text(row.get("计划完成日期"))
        actual_date = cell_text(row.get("实际完成日期"))

        prefix = station or project
        if not prefix:
            continue

        if overdue in done_values:
            detail = f"{prefix}（{status}）"
            if actual_date:
                detail += f"，完成日期 {actual_date}"
            if accuracy:
                detail += f"，当前准确率 {accuracy}"
            sections["done"].append(detail)

        if notes and any(k in notes for k in problem_keywords):
            sections["found"].append(f"{prefix}：{notes}")

        if notes and overdue in done_values:
            sections["solved"].append(f"{prefix}：{notes}")

        if overdue in pending_values:
            detail = f"{prefix}（{overdue or status}）"
            if notes:
                detail += f"：{notes}"
            if plan_date:
                detail += f"，计划完成日期 {plan_date}"
            sections["unresolved"].append(detail)

            if notes and ("预计" in notes or "下周" in notes):
                sections["eta"].append(f"{prefix}：{notes}")
            elif plan_date:
                sections["eta"].append(f"{prefix}：计划 {plan_date}")

    return sections


# ---------------- 粗略（综述） ----------------

_ALGO_BLOCK_RE = re.compile(r"算法不准\s*[:：]\s*\{([^}]*)\}")


def parse_algorithm_problems(notes: str) -> list[tuple[str, int]]:
    """从 `算法不准:{A:1;B:2}` 解析 [(A,1),(B,2)]，按数量降序。"""
    if not notes:
        return []
    m = _ALGO_BLOCK_RE.search(notes)
    if not m:
        return []
    items: list[tuple[str, int]] = []
    for part in m.group(1).split(";"):
        part = part.strip()
        if not part or ":" not in part:
            continue
        algo, _, cnt = part.partition(":")
        algo = algo.strip()
        try:
            count = int(cnt.strip())
        except ValueError:
            continue
        if algo:
            items.append((algo, count))
    items.sort(key=lambda x: x[1], reverse=True)
    return items


def _brief_done_stats(df: pd.DataFrame, cfg: dict[str, Any]) -> tuple[int, dict[str, int]]:
    done_values = set(cfg.get("done_status_values") or [])
    categories = cfg.get("brief_done_categories") or {}
    counts = {key: 0 for key in categories}
    total = 0
    for _, row in df.iterrows():
        if cell_text(row.get("是否逾期")) not in done_values:
            continue
        total += 1
        status = cell_text(row.get("当前状态"))
        for key, keywords in categories.items():
            if any(k in status for k in (keywords or [])):
                counts[key] += 1
                break
    return total, counts


def _brief_label(key: str) -> str:
    return {"update": "模型更新", "callback": "准确率数据回传"}.get(key, key)


def _sum_audit_count(df: pd.DataFrame, cfg: dict[str, Any]) -> int | None:
    """把“本周数据审核数量”列按当前 df（已按 owner 过滤）求和。

    返回 None 表示列未配置或没有有效数值；否则返回四舍五入后的整数。
    """
    column = str(cfg.get("brief_audit_count_column") or "").strip()
    if not column or column not in df.columns:
        return None
    total = 0.0
    has_value = False
    for value in df[column]:
        text = cell_text(value)
        if not text:
            continue
        try:
            total += float(text)
            has_value = True
        except ValueError:
            continue
    if not has_value:
        return None
    return int(round(total))


def _lowest_accuracy_stations(df: pd.DataFrame, cfg: dict[str, Any]) -> list[str]:
    """取“当前准确率”升序的前 N 个站名（去重）。

    只保留能解析为数字的准确率；站名为空则跳过。
    """
    limit = int(cfg.get("brief_problem_stations") or 0)
    if limit <= 0:
        return []
    records: list[tuple[float, str]] = []
    for _, row in df.iterrows():
        acc = _parse_accuracy(row.get("当前准确率"))
        if acc is None:
            continue
        station = cell_text(row.get("站点")) or cell_text(row.get("项目"))
        if not station:
            continue
        records.append((acc, station))
    records.sort(key=lambda item: item[0])
    seen: set[str] = set()
    result: list[str] = []
    for _, station in records:
        if station in seen:
            continue
        seen.add(station)
        result.append(station)
        if len(result) >= limit:
            break
    return result


def build_brief_lines(df: pd.DataFrame, cfg: dict[str, Any]) -> list[str]:
    """生成粗略表述，5 段式模板。

    1. 本周共完成 N 个站点的算法跟进（模型更新 x 个，准确率数据回传 x 个，
       共完成 xx 个数据审核）。
    2. 类似 s1、s2 等站的算法存在识别不准的问题，仍通过采集标注方式进一步提升。
    3. 已迭代更新的站点...（config: brief_iteration_text）

       目前未处理的问题主要是：
    4. 1、站名 站 存在 {情况说明}
       ...
       N、其余站点将根据采集标注进度持续跟进更新，预计将在下周完成优化
    """
    lines: list[str] = []

    # --- 段落 1 ---
    total_done, counts = _brief_done_stats(df, cfg)
    if total_done:
        category_parts = [
            f"{_brief_label(key)} {cnt} 个"
            for key, cnt in counts.items()
            if cnt > 0
        ]
        audit_total = _sum_audit_count(df, cfg)
        inner = "，".join(category_parts)
        if audit_total is not None:
            if inner:
                inner = f"{inner}，共完成 {audit_total} 个数据审核"
            else:
                inner = f"共完成 {audit_total} 个数据审核"
        if inner:
            lines.append(f"本周共完成 {total_done} 个站点的算法跟进（{inner}）。")
        else:
            lines.append(f"本周共完成 {total_done} 个站点的算法跟进。")

    # --- 段落 2 ---
    lowest_stations = _lowest_accuracy_stations(df, cfg)
    if lowest_stations:
        sample = "、".join(lowest_stations)
        lines.append(
            f"类似 {sample} 等站的算法存在识别不准的问题，仍通过采集标注方式进一步提升。"
        )

    # --- 段落 3（固定文案） ---
    iteration_text = str(
        cfg.get("brief_iteration_text")
        or "已迭代更新的站点的算法准确率都有所提升，也已按需求协调现场配合处理算法问题"
        "并给出处理方案文档，同时继续模型训练和站点算法消缺工作。"
    ).strip()
    if iteration_text:
        lines.append(iteration_text)

    # --- 段落 4/5 ---
    top_n = int(cfg.get("brief_top_n") or 4)
    rows_with_acc: list[tuple[float, Any]] = []
    for _, row in df.iterrows():
        acc = _parse_accuracy(row.get("当前准确率"))
        if acc is None:
            continue
        rows_with_acc.append((acc, row))
    rows_with_acc.sort(key=lambda item: item[0])
    selected = rows_with_acc[:top_n]

    if selected:
        lines.append("")
        lines.append("目前未处理的问题主要是：")
        for i, (_, row) in enumerate(selected, 1):
            station = cell_text(row.get("站点")) or cell_text(row.get("项目")) or "未知站点"
            notes = cell_text(row.get("情况说明"))
            lines.append(f"{i}、{station} 站 存在 {notes}")
        if len(rows_with_acc) > top_n:
            lines.append(
                f"{len(selected) + 1}、其余站点将根据采集标注进度持续跟进更新，"
                "预计将在下周完成优化"
            )

    return lines
