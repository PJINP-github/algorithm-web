#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workload_record.py

离线包工具 m/h 成功后刷新用户级"算法点位数量记录文件.xlsx"。
按自然周分 sheet（本周/上周/上上周），超期整 sheet 及对应图片目录删除。
同一 sheet 内同一 项目+站点 只保留一行（覆盖式更新）。
"""
from __future__ import annotations

import argparse
import logging
import random
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse

import openpyxl
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter

# === workload-record-v3 ===

SECTION_INACCURATE = "算法不准"
SECTION_PROBLEM = "问题图片"
SECTION_NORMAL = "算法正常"

HEADER_DEFS = [
    ("A1", "序号"),
    ("B1", "项目"),
    ("C1", "站点"),
    ("D1", "点位数量"),
    ("E1", "情况说明"),
    ("F1", "图片展示"),
    ("I1", "当前准确率"),
    ("J1", "执行日期"),
]

COLUMN_WIDTHS = {
    "A": 6,   # 序号
    "B": 30,  # 项目
    "C": 30,  # 站点
    "D": 12,  # 点位数量
    "E": 30,  # 情况说明（压缩 + 自动换行）
    "F": 28,  # 图片1
    "G": 28,  # 图片2
    "H": 28,  # 图片3
    "I": 12,  # 当前准确率
    "J": 14,  # 执行日期
}

IMAGE_WIDTH = 195
IMAGE_HEIGHT = 145
ROW_HEIGHT = 118

THIN_BLACK = Side(style="thin", color="000000")
CELL_BORDER = Border(left=THIN_BLACK, right=THIN_BLACK,
                     top=THIN_BLACK, bottom=THIN_BLACK)
CENTER_ALIGN = Alignment(horizontal="center", vertical="center")
CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="刷新工作量记录文件")
    p.add_argument("--mode", required=True, choices=["m", "h"])
    p.add_argument("--user-key", required=True)
    p.add_argument("--user-name", default="")
    p.add_argument("--newwrap-dir", required=True)
    p.add_argument("--output-dir", default="")
    p.add_argument("--record-file", required=True)
    p.add_argument("--images-root", required=True)
    p.add_argument("--project-db", default="")
    p.add_argument("--missing-image", default="")
    p.add_argument("--retention-days", type=int, default=21)
    p.add_argument("--log", default="")
    return p.parse_args()


def setup_logging(log_path: str) -> None:
    handlers = [logging.StreamHandler(sys.stdout)]
    if log_path:
        lp = Path(log_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(lp, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )


REPORT_SHEET = "核算报告"      # checklist_style: classic
MODE2_SHEET = "审核报告"       # checklist_style: mode2
MODE2_ORIG_COL = 7             # 「原图」列（G，1-based）
MODE2_DETAIL_START_ROW = 11    # 明细数据起始行


def workbook_kind(path: Path) -> str | None:
    """识别清单类型：classic → 核算报告，mode2 → 审核报告。"""
    try:
        wb = openpyxl.load_workbook(path, read_only=True)
    except Exception as exc:
        logging.warning("探测清单工作表失败: %s (%s)", path, exc)
        return None
    try:
        if REPORT_SHEET in wb.sheetnames:
            return "classic"
        if MODE2_SHEET in wb.sheetnames:
            return "mode2"
        return None
    finally:
        wb.close()


def find_latest_checklist(newwrap_dir: Path, output_dir: Path | None) -> Path | None:
    for root in (newwrap_dir, output_dir):
        if root is None or not root.is_dir():
            continue
        candidates = [p for p in root.rglob("*-清单.xlsx") if p.is_file()]
        if not candidates:
            continue
        candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for candidate in candidates:
            kind = workbook_kind(candidate)
            if kind is not None:
                logging.info("选中清单（%s）: %s", kind, candidate)
                return candidate
            logging.info("跳过结构无法识别的清单: %s", candidate)
    return None


def uri_to_path(uri: str) -> Path | None:
    if not uri:
        return None
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    p = unquote(parsed.path)
    if p.startswith("/") and len(p) > 2 and p[2] == ":":
        p = p[1:]
    return Path(p)


def collect_checklist_images(ws) -> list[Path]:
    section_rows: dict[str, int] = {}
    for row_idx in range(1, min(ws.max_row, 800) + 1):
        for col_idx in range(1, 10):
            v = str(ws.cell(row_idx, col_idx).value or "").strip()
            if v in (SECTION_INACCURATE, SECTION_PROBLEM, SECTION_NORMAL):
                if v not in section_rows:
                    section_rows[v] = row_idx
                break
    end_row = section_rows.get(SECTION_NORMAL, ws.max_row + 1)
    images: list[Path] = []
    seen: set[str] = set()
    for row_idx in range(1, end_row):
        cell = ws.cell(row_idx, 9)
        link = cell.hyperlink
        if link is None:
            continue
        target = getattr(link, "target", None) or getattr(link, "location", None)
        if not target:
            continue
        path = uri_to_path(str(target))
        if path and path.is_file():
            key = str(path)
            if key not in seen:
                seen.add(key)
                images.append(path)
    return images


def extract_mode2_original_images(wb, xlsx_path: Path, limit: int = 3) -> list[Path]:
    """从 mode2 清单「原图」列（G）取出嵌入图片，最多 limit 张。

    mode2 的明细图是直接嵌入表格的（非超链接），只能从 xlsx 的 drawing
    锚点反查：锚点列为 G 且行号落在明细区内即视为原图。
    """
    if MODE2_SHEET not in wb.sheetnames:
        return []
    ws = wb[MODE2_SHEET]
    anchored: list[tuple[int, object]] = []
    for img in getattr(ws, "_images", None) or []:
        frm = getattr(getattr(img, "anchor", None), "_from", None)
        row = getattr(frm, "row", None)
        col = getattr(frm, "col", None)
        if row is None or col is None:
            continue
        if col != MODE2_ORIG_COL - 1:                 # 0-based
            continue
        if row + 1 < MODE2_DETAIL_START_ROW:          # 明细表头以上不算
            continue
        anchored.append((row, img))
    if not anchored:
        return []

    anchored.sort(key=lambda item: item[0])
    out_dir = xlsx_path.parent / ".workload_images"
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for seq, (_, img) in enumerate(anchored[:limit], 1):
        try:
            data = img._data()
        except Exception as exc:
            logging.warning("读取 mode2 内嵌原图失败（第 %s 张）: %s", seq, exc)
            continue
        fmt = str(getattr(img, "format", "") or "jpeg").lower()
        suffix = ".jpg" if fmt in ("jpeg", "jpg") else f".{fmt}"
        dst = out_dir / f"mode2_orig_{seq}{suffix}"
        try:
            dst.write_bytes(data)
            paths.append(dst)
        except OSError as exc:
            logging.warning("导出 mode2 原图失败: %s (%s)", dst, exc)
    logging.info("mode2 清单提取原图 %s 张（G 列候选 %s 张）", len(paths), len(anchored))
    return paths


def parse_mode2_checklist(wb, xlsx_path: Path) -> dict | None:
    """解析 mode2「审核报告」：站点 B3、执行时间 B5、统计概况 B6、结论 B7。"""
    ws = wb[MODE2_SHEET]
    station_name = str(ws["B3"].value or "").strip()
    if not station_name:
        station_name = str(ws["B2"].value or "").strip()   # 任务名称兜底
    if not station_name:
        logging.warning("mode2 清单缺少站点名（B3/B2 均为空）: %s", xlsx_path)
        return None

    summary = str(ws["B6"].value or "")
    m = re.search(r"总任务数量\s*(\d+)\s*条", summary)
    point_count = int(m.group(1)) if m else 0

    m3 = re.search(r"准确率\s*([\d.]+)\s*%", summary)
    accuracy = f"{m3.group(1)}%" if m3 else ""

    situation = str(ws["B7"].value or "").strip()

    run_time = str(ws["B5"].value or "").strip()
    md = re.match(r"(\d{4}-\d{2}-\d{2})", run_time)
    exec_date = md.group(1) if md else datetime.now().strftime("%Y-%m-%d")

    return {
        "station_name": station_name,
        "point_count": point_count,
        "situation": situation,
        "accuracy": accuracy,
        "exec_date": exec_date,
        "images": extract_mode2_original_images(wb, xlsx_path),
    }


def parse_checklist(xlsx_path: Path) -> dict | None:
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    except Exception as exc:
        logging.warning("打开清单失败: %s (%s)", xlsx_path, exc)
        return None
    try:
        if MODE2_SHEET in wb.sheetnames and REPORT_SHEET not in wb.sheetnames:
            return parse_mode2_checklist(wb, xlsx_path)
        if REPORT_SHEET not in wb.sheetnames:
            logging.warning("清单不含「%s」/「%s」工作表，跳过: %s",
                            REPORT_SHEET, MODE2_SHEET, xlsx_path)
            return None
        ws = wb[REPORT_SHEET]
        station_name = str(ws["B2"].value or "").strip()
        if not station_name:
            logging.warning("清单缺少站点名（B2 为空）: %s", xlsx_path)
            return None

        b7 = str(ws["B7"].value or "")
        m = re.search(r"总点位\s*(\d+)\s*个", b7)
        if m is None:
            # 结构不符的清单（如 mode2 审核报告）宁可跳过，也不要写入残缺行
            logging.warning("清单缺少“总点位N个”结构，跳过: %s", xlsx_path)
            return None
        point_count = int(m.group(1))

        b8 = str(ws["B8"].value or "")
        m2 = re.search(r"一、算法不准[：:]\s*(\{[^}]*\})", b8)
        situation = m2.group(1) if m2 else ""

        e4 = str(ws["E4"].value or "")
        m3 = re.search(r"点位准确率\s*([\d.]+)\s*%", e4)
        accuracy = f"{m3.group(1)}%" if m3 else ""

        b6 = str(ws["B6"].value or "")
        exec_date = b6[:10] if b6 else datetime.now().strftime("%Y-%m-%d")

        return {
            "station_name": station_name,
            "point_count": point_count,
            "situation": situation,
            "accuracy": accuracy,
            "exec_date": exec_date,
            "images": collect_checklist_images(ws),
        }
    finally:
        wb.close()


def strip_station_date(name: str) -> str:
    text = str(name or "").strip()
    text = re.sub(r"\s+\d{4}-\d{2}-\d{2}$", "", text)
    return text.strip() or text


def lookup_project(db_path: Path, station_name: str) -> str:
    if not db_path.is_file() or not station_name:
        return ""
    normalized = strip_station_date(station_name)
    try:
        conn = sqlite3.connect(str(db_path), timeout=10)
        try:
            row = conn.execute(
                "SELECT project_name FROM station_index WHERE station_name = ? LIMIT 1",
                (normalized,),
            ).fetchone()
            if row and row[0]:
                return str(row[0]).strip()
            row = conn.execute(
                "SELECT project_name FROM station_accuracy WHERE station = ? "
                "ORDER BY id DESC LIMIT 1",
                (station_name,),
            ).fetchone()
            if row and row[0]:
                return str(row[0]).strip()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logging.warning("查询项目名失败: %s", exc)
    return ""


def sanitize_segment(name: str, fallback: str = "unknown", max_len: int = 80) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "").strip())
    text = re.sub(r"\s+", "_", text).strip(" ._")
    if not text:
        return fallback
    return text[:max_len].rstrip(" ._") or fallback


def iso_week_key(date_str: str) -> str:
    try:
        dt = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        dt = datetime.now()
    iso = dt.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def sheet_week_monday(name: str) -> datetime | None:
    m = re.match(r"^(\d{4})-W(\d{1,2})$", str(name or "").strip())
    if not m:
        return None
    try:
        return datetime.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        return None


def _apply_cell_style(cell, *, wrap: bool = False, bold: bool = False) -> None:
    cell.border = CELL_BORDER
    cell.alignment = CENTER_WRAP if wrap else CENTER_ALIGN
    if bold:
        cell.font = Font(bold=True)


def _apply_column_widths(ws) -> None:
    for col, width in COLUMN_WIDTHS.items():
        ws.column_dimensions[col].width = width


def ensure_header(ws) -> None:
    if ws["A1"].value == "序号" and ws["F1"].value == "图片展示":
        # 已初始化：仅刷新样式与列宽
        for col_idx in range(1, 11):
            _apply_cell_style(ws.cell(1, col_idx), bold=True)
        _apply_column_widths(ws)
        return

    for ref, label in HEADER_DEFS:
        ws[ref] = label
    for col_idx in range(1, 11):
        _apply_cell_style(ws.cell(1, col_idx), bold=True)
    ws.merge_cells("F1:H1")
    _apply_column_widths(ws)


def load_or_create_workbook(path: Path):
    if path.is_file():
        try:
            return openpyxl.load_workbook(path)
        except Exception as exc:
            logging.warning("打开记录文件失败，将重建: %s (%s)", path, exc)
            try:
                path.rename(path.with_suffix(".xlsx.bak"))
            except OSError:
                pass
    return openpyxl.Workbook()


def ensure_week_sheet(wb, week_key: str):
    ws = wb[week_key] if week_key in wb.sheetnames else wb.create_sheet(week_key)
    ensure_header(ws)
    if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 1:
        default = wb["Sheet"]
        if default.max_row <= 1 and default.max_column <= 1 and default["A1"].value is None:
            del wb["Sheet"]
    return ws


def remove_images_in_row(ws, row_1based: int) -> None:
    target = row_1based - 1  # openpyxl 内部 0-based
    images = getattr(ws, "_images", None)
    if not images:
        return
    remaining = []
    for img in images:
        anchor = getattr(img, "anchor", None)
        anchor_row = None
        if anchor is not None:
            frm = getattr(anchor, "_from", None)
            if frm is not None:
                anchor_row = getattr(frm, "row", None)
        if anchor_row == target:
            continue
        remaining.append(img)
    ws._images = remaining


def find_existing_row(ws, project: str, station: str) -> int | None:
    for row_idx in range(2, ws.max_row + 1):
        p = str(ws.cell(row_idx, 2).value or "").strip()
        s = str(ws.cell(row_idx, 3).value or "").strip()
        if p == project and s == station:
            return row_idx
    return None


def _is_junk_row(ws, row_idx: int) -> bool:
    """识别历史误解析留下的残留行。

    误解析 mode2「审核报告」时，执行日期会被写成统计概况的前 10 个字符
    （如 "总任务数量 868 "），项目名回退成任务名（与站点同值），点位数量为 0。
    正常写入的行一定有 YYYY-MM-DD 执行日期，因此按此特征识别。
    """
    project = str(ws.cell(row_idx, 2).value or "").strip()
    station = str(ws.cell(row_idx, 3).value or "").strip()
    if not project or project != station:
        return False
    if re.match(r"^\d{4}-\d{2}-\d{2}$", str(ws.cell(row_idx, 10).value or "").strip()):
        return False
    if str(ws.cell(row_idx, 9).value or "").strip():    # 当前准确率
        return False
    try:
        points = int(ws.cell(row_idx, 4).value or 0)
    except (TypeError, ValueError):
        return False
    return points == 0


def _shift_image_anchors(ws, deleted_row_1based: int) -> None:
    """删除行后同步上移图片锚点，避免图片错位到相邻行。"""
    target = deleted_row_1based - 1  # openpyxl 锚点 0-based
    for img in getattr(ws, "_images", None) or []:
        anchor = getattr(img, "anchor", None)
        for attr in ("_from", "_to"):
            marker = getattr(anchor, attr, None)
            row = getattr(marker, "row", None)
            if row is not None and row >= target:
                marker.row = max(0, row - 1)


def purge_junk_rows(ws) -> int:
    """清理历史残留行并重排序号；无残留时不做任何改动。"""
    removed = 0
    for row_idx in range(ws.max_row, 1, -1):
        if not _is_junk_row(ws, row_idx):
            continue
        logging.info(
            "清理异常行: 第 %s 行（项目/站点=%s，点位数量=%s）",
            row_idx,
            str(ws.cell(row_idx, 2).value or "").strip(),
            ws.cell(row_idx, 4).value,
        )
        _shift_image_anchors(ws, row_idx)
        ws.delete_rows(row_idx, 1)
        removed += 1
    if removed:
        for seq, row_idx in enumerate(range(2, ws.max_row + 1), 1):
            ws.cell(row_idx, 1, seq)
    return removed


def append_record(ws, info: dict, project_name: str, copied_images: list[Path]) -> None:
    """同一 sheet 内同一 项目+站点 只保留一行：存在则覆盖，不存在则追加。"""
    project = (project_name or info["station_name"]).strip()
    station = info["station_name"].strip()
    target_row = find_existing_row(ws, project, station)   # <-- 补上这一行

    if target_row is None:
        target_row = 2
        # 优先复用“序号已写、但项目/站点为空”的残留行，避免在表中留下莫名空行
        while ws.cell(target_row, 1).value is not None:
            if ws.cell(target_row, 2).value is None and ws.cell(target_row, 3).value is None:
                break  # 复用该残留行，原序号保留
            target_row += 1
        else:
            # 走到真正的空行，写入序号
            ws.cell(target_row, 1, target_row - 1)

    ws.cell(target_row, 2, project)
    ws.cell(target_row, 3, station)
    ws.cell(target_row, 4, info["point_count"])
    ws.cell(target_row, 5, info["situation"])
    ws.cell(target_row, 9, info["accuracy"])
    ws.cell(target_row, 10, info["exec_date"])

    remove_images_in_row(ws, target_row)

    for i, img_path in enumerate(copied_images[:3]):
        col_letter = get_column_letter(6 + i)
        try:
            xl_img = XLImage(str(img_path))
            xl_img.width = IMAGE_WIDTH
            xl_img.height = IMAGE_HEIGHT
            ws.add_image(xl_img, f"{col_letter}{target_row}")
        except Exception as exc:
            logging.warning("嵌入图片失败: %s (%s)", img_path, exc)

    for col_idx in range(1, 11):
        _apply_cell_style(ws.cell(target_row, col_idx), wrap=(col_idx == 5))
    ws.row_dimensions[target_row].height = ROW_HEIGHT


def refresh_existing_row_styles(ws) -> None:
    """给所有已存在的数据行补样式，避免历史文件仍是旧版式。"""
    for row_idx in range(2, ws.max_row + 1):
        if ws.cell(row_idx, 1).value is None:
            continue
        for col_idx in range(1, 11):
            _apply_cell_style(ws.cell(row_idx, col_idx), wrap=(col_idx == 5))


def purge_station_week_images(images_root: Path, week_key: str, station_name: str) -> None:
    week_dir = images_root / week_key
    if not week_dir.is_dir():
        return
    suffix = f"_{sanitize_segment(station_name)}"
    for entry in list(week_dir.iterdir()):
        if entry.is_dir() and entry.name.endswith(suffix):
            try:
                shutil.rmtree(entry)
                logging.info("清理同站点旧图目录: %s", entry)
            except OSError as exc:
                logging.warning("清理旧图目录失败: %s (%s)", entry, exc)


def copy_images(selected, images_root: Path, week_key: str,
                exec_date: str, station_name: str,
                missing_image: Path | None) -> list[Path]:
    record_dir = images_root / week_key / f"{exec_date}_{sanitize_segment(station_name)}"
    record_dir.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for i, src in enumerate(selected, 1):
        suffix = src.suffix.lower() or ".jpg"
        dst = record_dir / f"{i}{suffix}"
        try:
            shutil.copy2(src, dst)
            copied.append(dst)
        except OSError as exc:
            logging.warning("复制图片失败: %s -> %s (%s)", src, dst, exc)
    if selected and not copied and missing_image and missing_image.is_file():
        for i in range(1, min(3, len(selected)) + 1):
            dst = record_dir / f"{i}.jpg"
            try:
                shutil.copy2(missing_image, dst)
                copied.append(dst)
            except OSError as exc:
                logging.warning("复制兜底图失败: %s", exc)
    return copied


def cleanup_expired(
    wb, images_root: Path, retention_days: int, keep_sheet: str = ""
) -> None:
    if retention_days <= 0:
        return
    now = datetime.now()
    current_monday = now - timedelta(days=now.weekday())
    cutoff_days = max(0, retention_days - 7)
    cutoff_monday = current_monday - timedelta(days=cutoff_days)
    to_remove = []
    for name in list(wb.sheetnames):
        if keep_sheet and name == keep_sheet:
            continue
        monday = sheet_week_monday(name)
        if monday is None:
            continue
        if monday < cutoff_monday:
            to_remove.append(name)
    for name in to_remove:
        logging.info("清理超期 sheet: %s（截止=%s）", name, cutoff_monday.strftime("%Y-%m-%d"))
        try:
            del wb[name]
        except KeyError:
            continue
        img_dir = images_root / name
        if img_dir.is_dir():
            try:
                shutil.rmtree(img_dir)
                logging.info("清理超期图片目录: %s", img_dir)
            except OSError as exc:
                logging.warning("清理图片目录失败: %s (%s)", img_dir, exc)


def purge_week_sheets(wb) -> int:
    removed = 0
    for name in list(wb.sheetnames):
        if sheet_week_monday(name) is None:
            continue
        removed += purge_junk_rows(wb[name])
    return removed


def repair_record_file(record_file: Path) -> None:
    """本轮没有可写入的核算报告时，仍清理一次历史残留行，避免脏行长期留在表里。"""
    if not record_file.is_file():
        return
    try:
        wb = openpyxl.load_workbook(record_file)
    except Exception as exc:
        logging.warning("清理残留行时打开记录文件失败: %s (%s)", record_file, exc)
        return
    removed = purge_week_sheets(wb)
    if removed:
        wb.save(record_file)
        logging.info("已从 %s 清理 %s 行历史残留数据", record_file, removed)


def main() -> int:
    args = parse_args()
    setup_logging(args.log)

    newwrap_dir = Path(args.newwrap_dir)
    output_dir = Path(args.output_dir) if args.output_dir else None
    record_file = Path(args.record_file)
    images_root = Path(args.images_root)
    project_db = Path(args.project_db) if args.project_db else None
    missing_image = Path(args.missing_image) if args.missing_image else None

    checklist = find_latest_checklist(newwrap_dir, output_dir)
    if checklist is None:
        logging.warning("未找到可解析的清单（核算报告/审核报告；newwrap=%s output=%s），跳过写入",
                        newwrap_dir, output_dir)
        repair_record_file(record_file)
        return 0
    logging.info("使用清单: %s", checklist)

    info = parse_checklist(checklist)
    if info is None:
        logging.warning("清单解析失败，跳过写入")
        repair_record_file(record_file)
        return 0

    project_name = lookup_project(project_db, info["station_name"]) if project_db else ""
    if not project_name:
        project_name = info["station_name"]

    images = info["images"]
    selected = random.sample(images, min(3, len(images))) if images else []
    logging.info("随机选中 %s 张图片（候选 %s）", len(selected), len(images))

    week_key = iso_week_key(info["exec_date"])

    wb = load_or_create_workbook(record_file)
    ws = ensure_week_sheet(wb, week_key)
    purge_week_sheets(wb)
    refresh_existing_row_styles(ws)

    project_key = (project_name or info["station_name"]).strip()
    station_key = info["station_name"].strip()
    existing_row = find_existing_row(ws, project_key, station_key)
    if existing_row is not None:
        logging.info("本周已有同项目+同站点记录（行 %s），将覆盖并清理旧图",
                     existing_row)
        purge_station_week_images(images_root, week_key, station_key)

    copied = copy_images(
        selected=selected,
        images_root=images_root,
        week_key=week_key,
        exec_date=info["exec_date"],
        station_name=info["station_name"],
        missing_image=missing_image,
    )
    logging.info("已复制 %s 张图片到 %s", len(copied), images_root / week_key)

    append_record(ws, info, project_name, copied)
    cleanup_expired(wb, images_root, args.retention_days, keep_sheet=week_key)

    record_file.parent.mkdir(parents=True, exist_ok=True)
    wb.save(record_file)
    logging.info("记录已保存: %s（sheet=%s）", record_file, week_key)
    
    # 清理用完的隐藏临时图片目录
    if output_dir:
        tmp_img_dir = Path(output_dir) / ".workload_images"
        if tmp_img_dir.is_dir():
            try:
                shutil.rmtree(tmp_img_dir, ignore_errors=True)
            except Exception as exc:
                logging.warning("清理临时图片目录失败: %s (%s)", tmp_img_dir, exc)
                
    return 0


if __name__ == "__main__":
    sys.exit(main())
