#!/usr/bin/env python3
"""生成带「判定依据」和嵌入式图片的审核清单.xlsx。

与 build_checklist_from_export.py 的区别：
1. 判定依据来自原始 detail.json 的真实识别结果（desc/conf/pos/algo_points），
   而不是把 recognition=ok 直接当成"准确"。
2. 图片列嵌入原图（不重新编码、不压缩），解决"图片不显示在表格中"。
   仅当用户显式传 --compress 时才生成 JPEG 缩略图。
3. 判定逻辑：
   - 有结果、有框、描述与点位类型一致 -> 准确
   - 无结果 / res_raw=null -> 问题图片（无分析结果）
   - 置信度低于阈值 -> 不准确（低置信）

用法（默认原图，Excel 内按比例缩小显示，行高/列宽自适应）：
  python build_checklist_evidence.py \
      --package <原始离线包.zip> \
      --accuracy-zip <导出目录>/accuracy_*.zip \
      --out <清单.xlsx> \
      --display-width 300

用法（仅用户明确要求压缩时）：
  python build_checklist_evidence.py ... --compress --thumb-width 160
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image as PillowImage

from strict_verdict import decide_strict

STATUS_TEXT = {0: "待人工", 1: "准确", 2: "不准确", 3: "问题图片"}
HEADERS = ["序号", "点位名称", "点位编码", "算法类型", "识别结果",
           "AI判定", "置信度", "map@50", "小pt结果", "三方一致性",
           "判定依据", "人工", "图片"]
LAST_COL = get_column_letter(len(HEADERS))  # M
REASON_TEXT = {
    "OFFSET": "偏移", "BLUR": "模糊", "OCCLUSION": "遮掩",
    "OTHER": "失误", "偏移": "偏移", "模糊": "模糊", "遮掩": "遮掩", "失误": "失误",
    "NO_RESULT": "无分析结果", "LOW_CONF": "置信度不足",
    "BOX_M50": "框未达到map@50", "BOX_OFFSET": "框偏移",
    "SMALL_PT_MISMATCH": "小pt结果不一致", "NO_REFERENCE": "无独立参考需人工",
    "AGENT_INCORRECT": "agent判不准确", "AGENT_PROBLEM": "agent判问题图片",
}

# 低置信阈值：低于此值判不准确
LOW_CONF = 0.80
# 显式 --compress 时才使用；默认原图不压缩
THUMB_WIDTH = 160
# 每多少行写一次进度
LOG_EVERY = 200
# Excel 中嵌入原图时的显示宽度（像素）。图片字节不压缩，仅按比例缩放显示区域。
DISPLAY_WIDTH = 300


def _read_json_from_zip(zf: zipfile.ZipFile, suffix: str) -> dict:
    names = [n for n in zf.namelist() if n.lower().endswith(suffix)]
    if not names:
        raise ValueError(f"压缩包内没有 {suffix}")
    return json.loads(zf.read(names[0]))


def _fmt_box(pos: Any) -> str:
    """把 res_raw.results[].pos 转成人读的框描述。"""
    try:
        groups = pos or []
        pts = []
        for g in groups:
            for a in (g.get("areas") or []):
                pts.append((int(a.get("x") or 0), int(a.get("y") or 0)))
        if not pts:
            return "无框"
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return f"框({min(xs)},{min(ys)})-({max(xs)},{max(ys)})"
    except Exception:
        return "框信息异常"


def _fmt_points(points: Any) -> str:
    try:
        items = [p for p in (points or []) if isinstance(p, dict)]
        if not items:
            return ""
        return "定位点:" + ",".join(
            f"{p.get('name')}({p.get('x')},{p.get('y')})" for p in items[:4]
        )
    except Exception:
        return ""


def build_detail_index(package: Path) -> dict[str, dict]:
    """从原始包的 detail.json 建立 key -> 识别结果 索引。"""
    with zipfile.ZipFile(package) as outer:
        detail_name = next(n for n in outer.namelist() if n.lower().startswith("detail_") and n.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(outer.read(detail_name))) as zf:
            detail = _read_json_from_zip(zf, "detail.json")
    records = detail.get("records") or {}
    index: dict[str, dict] = {}
    for key, rec in records.items():
        raw = rec.get("res_raw") or {}
        results = [x for x in (raw.get("results") or []) if isinstance(x, dict)]
        index[key] = {
            "algo_type": str(rec.get("algo_type") or ""),
            "point_name": str(rec.get("point_name") or ""),
            "results": results,
            "algo_points": rec.get("algo_points") or [],
            "result_text": str(rec.get("result_text") or ""),
            "result_desc": str(rec.get("result_desc") or ""),
            "raw_desc": str(raw.get("desc") or ""),
            # 严格判定所需：标定框、小pt目标、请求参数
            "areas": rec.get("areas") or [],
            "targets": rec.get("targets") or [],
            "req": rec.get("req") or {},
        }
    return index


def build_image_index(package: Path) -> dict[str, tuple[str, bytes]]:
    """从 image_result.zip 建立 imageName -> (zip内路径, jpg字节) 索引。"""
    with zipfile.ZipFile(package) as outer:
        ir_name = next(n for n in outer.namelist() if n.lower().startswith("image_result_") and n.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(outer.read(ir_name))) as zf:
            out: dict[str, tuple[str, bytes]] = {}
            for n in zf.namelist():
                if not n.lower().endswith((".jpg", ".jpeg", ".png")):
                    continue
                out[Path(n).name] = (n, zf.read(n))
            return out


def decide(rec: dict | None, algo: str, point: str, low_conf: float = LOW_CONF,
           agent_status: int = 0, allow_no_reference_accurate: bool = False):
    """兼容旧调用的严格判定包装。

    返回 (status, reason, recognition, confidence, basis, map50, small_pt, consistency)。
    """
    result = decide_strict(rec, algo, point, low_conf, agent_status,
                           allow_no_reference_accurate)
    return (result["status"], result["reason"], result["recognition"],
            result["confidence"], result["basis"], result["map50"],
            result["small_pt"], result["consistency"])


def format_date(value) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if re.fullmatch(r"\d{14}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]} {text[8:10]}:{text[10:12]}:{text[12:]}"
    return text or "-"


def image_payload(jpg_bytes: bytes, compress: bool,
                  thumb_width: int = THUMB_WIDTH,
                  display_width: int | None = None) -> tuple[bytes | None, int, int]:
    """返回 (图片字节, 显示宽, 显示高)。

    默认 compress=False：直接返回原始 jpg 字节，不重新编码、不压缩；
    显示宽高按 display_width 等比例缩放（仅影响 Excel 里的显示尺寸，
    不改变像素数据），用户放大查看时仍是原图质量。
    compress=True 时才用 Pillow 生成 JPEG 缩略图，显示宽高等于缩略图尺寸。
    """
    try:
        im = PillowImage.open(io.BytesIO(jpg_bytes))
        src_w, src_h = im.width, im.height
        if src_w <= 0 or src_h <= 0:
            return None, 0, 0
    except Exception:
        return None, 0, 0

    if compress:
        w = thumb_width
        h = max(1, round(src_h * w / src_w))
        try:
            small = im.convert("RGB").resize((w, h), PillowImage.Resampling.LANCZOS)
            buf = io.BytesIO()
            small.save(buf, format="JPEG", quality=70, optimize=True)
            return buf.getvalue(), w, h
        except Exception:
            return None, 0, 0

    # 原图：数据原样嵌入，仅按比例给出显示尺寸（不重编码、不压缩）
    disp_w = max(1, int(display_width or src_w))
    disp_h = max(1, round(src_h * disp_w / src_w))
    return jpg_bytes, disp_w, disp_h


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", required=True, help="原始离线包 ZIP")
    ap.add_argument("--accuracy-zip", required=True, help="导出目录的 accuracy_*.zip")
    ap.add_argument("--out", required=True, help="输出清单.xlsx")
    ap.add_argument("--compress", action="store_true",
                    help="压缩图片为 JPEG 缩略图（默认不压缩，嵌入原图）")
    ap.add_argument("--thumb-width", type=int, default=THUMB_WIDTH,
                    help="--compress 时缩略图宽度，默认 160")
    ap.add_argument("--display-width", type=int, default=DISPLAY_WIDTH,
                    help=f"图片在 Excel 中的显示宽度像素（默认 {DISPLAY_WIDTH}；"
                         "原图数据不压缩，仅按比例缩放显示区域，行高/列宽随之自适应）")
    ap.add_argument("--low-conf", type=float, default=LOW_CONF)
    ap.add_argument("--allow-no-reference-accurate", action="store_true",
                    help="无标定框且无小pt目标时仍按置信度判准确（默认判待人工，更严谨）")
    ap.add_argument("--no-images", action="store_true", help="不嵌入图片（调试用）")
    args = ap.parse_args()

    with zipfile.ZipFile(args.accuracy_zip) as zf:
        data = _read_json_from_zip(zf, "accuracy.json")

    detail = build_detail_index(Path(args.package))
    images = {} if args.no_images else build_image_index(Path(args.package))

    station = str(data.get("stationName") or "变电站").strip()
    payload = data.get("data") or {}

    rows = []
    for stat in payload.get("statistic") or []:
        algo = str(stat.get("algoType") or "").strip()
        for item in stat.get("imagesData") or []:
            if not isinstance(item, dict):
                continue
            point = str(item.get("pointName") or item.get("pointCode") or "")
            code = str(item.get("pointCode") or "")
            image = str(item.get("imageName") or "")
            key = f"{algo}|{image}"
            rec = detail.get(key)
            try:
                prior_status = int(item.get("auditStatus") or 0)
            except (TypeError, ValueError):
                prior_status = 0
            (status, reason, recognition, conf, basis,
             map50, small_pt, consistency) = decide(
                rec, algo, point, args.low_conf, prior_status,
                args.allow_no_reference_accurate,
            )
            rows.append({
                "algo": algo, "point": point, "code": code, "image": image,
                "recognition": recognition, "status": status,
                "reason": REASON_TEXT.get(reason, ""), "conf": conf,
                "basis": basis, "key": key, "map50": map50,
                "small_pt": small_pt, "consistency": consistency,
            })

    counts = collections.Counter(r["status"] for r in rows)
    total = len(rows)
    correct = counts.get(1, 0)
    incorrect = counts.get(2, 0)
    problem = counts.get(3, 0)
    unmarked = counts.get(0, 0)
    algo_count = len({r["algo"] for r in rows})
    acc_rate = (correct / (correct + incorrect) * 100) if (correct + incorrect) else 0.0

    thin = Side(style="thin", color="B0B0B0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrapped = Alignment(horizontal="left", vertical="center", wrap_text=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "审核报告"
    ws.sheet_view.showGridLines = False

    # 表头区域 A1:M1
    ws.merge_cells(f"A1:{LAST_COL}1")
    ws["A1"] = f"{station} 站算法审核报告（含判定依据）"
    ws["A1"].font = Font(bold=True, size=16)
    ws["A1"].alignment = centered
    ws.row_dimensions[1].height = 32

    meta = [
        ("任务名称", str(payload.get("taskName") or ""), "任务编号", str(payload.get("taskID") or "")),
        ("站点名称", station, "算法数量", str(algo_count)),
        ("项目编号", str(data.get("projectSN") or ""), "站点编号", str(data.get("stationSN") or "")),
        ("审核时间", format_date(payload.get("taskRunTime") or data.get("taskRunTime")),
         "报告生成", format_date(__import__("datetime").datetime.now())),
    ]
    for r_idx, (h1, v1, h2, v2) in enumerate(meta, start=2):
        ws.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=4)
        ws.merge_cells(start_row=r_idx, start_column=6, end_row=r_idx, end_column=len(HEADERS))
        ws.cell(r_idx, 1, h1).font = Font(bold=True)
        ws.cell(r_idx, 2, v1)
        ws.cell(r_idx, 5, h2).font = Font(bold=True)
        ws.cell(r_idx, 6, v2)
        for c in range(1, len(HEADERS) + 1):
            ws.cell(r_idx, c).border = border
            ws.cell(r_idx, c).alignment = wrapped

    ws.merge_cells(f"A6:{LAST_COL}6")
    ws["A6"] = (
        f"总点位 {total} 条，准确 {correct} 条，不准确 {incorrect} 条，"
        f"问题图片 {problem} 条，待人工 {unmarked} 条，准确率 {acc_rate:.1f}%。"
        f"判定依据严格取 detail.json：① map@50 框重合 ② 小pt模型结果 ③ agent判定一致性；"
        f"三项缺一则不以「准确」结论交付。"
    )
    ws["A6"].font = Font(bold=True)
    ws["A6"].alignment = wrapped
    ws.row_dimensions[6].height = 30

    ws.merge_cells(f"A7:{LAST_COL}7")
    ws["A7"] = (
        f"审核结论：发现不准确 {incorrect} 条、问题图片 {problem} 条、待人工 {unmarked} 条"
        f"（其中无分析结果 {sum(1 for r in rows if r['reason'] == '无分析结果')} 条），请安排复核。"
    )
    ws["A7"].alignment = wrapped
    ws.row_dimensions[7].height = 24

    headers = HEADERS
    header_row = 9
    for c, h in enumerate(headers, 1):
        cell = ws.cell(header_row, c, h)
        cell.font = Font(bold=True)
        cell.border = border
        cell.alignment = centered
        cell.fill = PatternFill("solid", fgColor="D9E1F2")

    disp_h_seen = 0
    disp_w_seen = 0
    for idx, r in enumerate(rows, 1):
        line = header_row + idx
        values = [
            idx, r["point"], r["code"], r["algo"], r["recognition"],
            STATUS_TEXT.get(r["status"], "待人工"),
            f"{r['conf']:.2f}" if r["conf"] else "-",
            r["map50"], r["small_pt"], r["consistency"],
            r["basis"], "", r["image"],
        ]
        for c, value in enumerate(values, 1):
            cell = ws.cell(line, c, value)
            cell.border = border
            cell.alignment = centered if c in (1, 6, 7, 8, 10, 12) else wrapped
        ws.row_dimensions[line].height = 72

        if not args.no_images and r["image"] in images:
            image_bytes, disp_w, disp_h = image_payload(
                images[r["image"]][1], args.compress, args.thumb_width,
                args.display_width,
            )
            if image_bytes:
                img = ExcelImage(io.BytesIO(image_bytes))
                # 原图字节原样嵌入，这里只设置 Excel 里的显示矩形；
                # 图片数据与质量完全不受影响。
                img.width = disp_w
                img.height = disp_h
                ws.add_image(img, f"{LAST_COL}{line}")
                disp_h_seen = max(disp_h_seen, disp_h)
                disp_w_seen = max(disp_w_seen, disp_w)
        if idx % LOG_EVERY == 0:
            print(f"  ... {idx}/{total}")

    ws.row_dimensions[header_row].height = 24
    if disp_h_seen:
        # px -> pt (96 DPI: 1pt = 4/3px)，额外留 10pt 避免图片压到相邻行。
        row_h = max(72, math.ceil(disp_h_seen * 0.75 + 10))
        for line in range(header_row + 1, header_row + 1 + len(rows)):
            ws.row_dimensions[line].height = row_h
    else:
        for line in range(header_row + 1, header_row + 1 + len(rows)):
            ws.row_dimensions[line].height = 72

    image_col_w = max(24, math.ceil(disp_w_seen / 7) + 2) if disp_w_seen else 24
    widths = [7, 34, 15, 20, 24, 10, 9, 22, 34, 36, 72, 9, image_col_w]
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = f"B{header_row + 1}"

    # Sheet 2：算法统计
    ws2 = wb.create_sheet("算法准确率")
    stat_headers = ["序号", "算法类型", "记录总数", "准确", "不准确", "问题图片", "待人工", "准确率"]
    for c, h in enumerate(stat_headers, 1):
        cell = ws2.cell(1, c, h)
        cell.font = Font(bold=True)
        cell.border = border
        cell.alignment = centered
    by_algo = collections.defaultdict(collections.Counter)
    for r in rows:
        by_algo[r["algo"]][r["status"]] += 1
    for i, (algo, counter) in enumerate(sorted(by_algo.items()), 1):
        a_total = sum(counter.values())
        a_ok = counter.get(1, 0)
        a_bad = counter.get(2, 0)
        a_rate = (a_ok / (a_ok + a_bad) * 100) if (a_ok + a_bad) else 0.0
        for c, value in enumerate([i, algo, a_total, a_ok, a_bad, counter.get(3, 0),
                                   counter.get(0, 0), f"{a_rate:.1f}%"], 1):
            cell = ws2.cell(i + 1, c, value)
            cell.border = border
            cell.alignment = centered if c != 2 else wrapped
    for i, width in enumerate([8, 26, 12, 10, 10, 12, 10, 12], 1):
        ws2.column_dimensions[get_column_letter(i)].width = width

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"saved {out} rows={total} correct={correct} incorrect={incorrect} problem={problem} unmarked={unmarked} images={len(ws._images)}")


if __name__ == "__main__":
    main()
