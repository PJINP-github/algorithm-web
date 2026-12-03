#!/usr/bin/env python3
"""从已导出的 accuracy.zip 独立生成清单.xlsx。

绕开审核工具在 1283 张图嵌图时的长时间阻塞；图片列按既定约定只显示
图片文件名（不嵌入图片），与用户此前"图片只显示图片id"的要求一致。

用法：
  python build_checklist_from_export.py \
      --accuracy-zip <导出目录>/accuracy_*.zip \
      --out <目标清单.xlsx>
"""
import argparse
import collections
import json
import re
import zipfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


STATUS_TEXT = {0: "未审核", 1: "准确", 2: "不准确", 3: "拍照问题"}
REASON_TEXT = {
    "OFFSET": "偏移", "BLUR": "模糊", "OCCLUSION": "遮掩",
    "OTHER": "失误", "偏移": "偏移", "模糊": "模糊", "遮掩": "遮掩", "失误": "失误",
}


def load_accuracy(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith("accuracy.json")]
        if not names:
            raise ValueError("accuracy.zip 内没有 accuracy.json")
        return json.loads(zf.read(names[0]))


def format_date(value) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if re.fullmatch(r"\d{14}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]} {text[8:10]}:{text[10:12]}:{text[12:]}"
    return text or "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--accuracy-zip", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="审核报告")
    args = ap.parse_args()

    data = load_accuracy(Path(args.accuracy_zip))
    station = str(data.get("stationName") or "变电站").strip()
    payload = data.get("data") or {}

    rows = []
    for stat in payload.get("statistic") or []:
        algo = str(stat.get("algoType") or "").strip()
        for item in stat.get("imagesData") or []:
            if not isinstance(item, dict):
                continue
            status = int(item.get("auditStatus") or 0)
            reason = str(item.get("abnormal_type") or "").strip()
            rows.append({
                "algo": algo,
                "point": str(item.get("pointName") or item.get("pointCode") or ""),
                "image": str(item.get("imageName") or ""),
                "recognition": str(item.get("recognition") or "无分析结果"),
                "status": status,
                "reason": REASON_TEXT.get(reason, reason),
                "code": str(item.get("pointCode") or ""),
            })

    counts = collections.Counter(r["status"] for r in rows)
    total = len(rows)
    correct = counts.get(1, 0)
    incorrect = counts.get(2, 0)
    problem = counts.get(3, 0)
    unmarked = counts.get(0, 0)
    algo_count = len({r["algo"] for r in rows})
    acc_rate = (correct / (correct + incorrect) * 100) if (correct + incorrect) else 0.0
    prob_rate = (problem / total * 100) if total else 0.0

    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrapped = Alignment(horizontal="left", vertical="center", wrap_text=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "审核报告"
    ws.sheet_view.showGridLines = False

    ws.merge_cells("A1:H1")
    ws["A1"] = f"{station} 站算法审核报告"
    ws["A1"].font = Font(bold=True, size=18)
    ws["A1"].alignment = centered
    ws.row_dimensions[1].height = 36

    headers = [
        ("任务名称", str(payload.get("taskName") or ""), "任务编号", str(payload.get("taskID") or "")),
        ("站点名称", station, "算法数量", str(algo_count)),
        ("项目编号", str(data.get("projectSN") or ""), "站点编号", str(data.get("stationSN") or "")),
        ("审核时间", format_date(payload.get("taskRunTime") or data.get("taskRunTime")), "报告生成", format_date(__import__("datetime").datetime.now())),
    ]
    for r_idx, (h1, v1, h2, v2) in enumerate(headers, start=2):
        ws.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=3)
        ws.merge_cells(start_row=r_idx, start_column=5, end_row=r_idx, end_column=8)
        ws.cell(r_idx, 1, h1).font = Font(bold=True)
        ws.cell(r_idx, 2, v1)
        ws.cell(r_idx, 4, h2).font = Font(bold=True)
        ws.cell(r_idx, 5, v2)
        for c in range(1, 9):
            ws.cell(r_idx, c).border = border
            ws.cell(r_idx, c).alignment = wrapped

    ws.merge_cells("A6:H6")
    ws["A6"] = (
        f"总点位 {total} 条，准确 {correct} 条，不准确 {incorrect} 条，"
        f"拍照问题 {problem} 条，未审核 {unmarked} 条，"
        f"准确率 {acc_rate:.1f}%，问题率 {prob_rate:.1f}%，覆盖算法 {algo_count} 种。"
    )
    ws["A6"].font = Font(bold=True)
    ws["A6"].alignment = wrapped
    ws.row_dimensions[6].height = 28

    ws.merge_cells("A7:H7")
    ws["A7"] = f"审核结论：发现不准确 {incorrect} 条、拍照问题 {problem} 条，请安排复核。"
    ws["A7"].alignment = wrapped

    detail_headers = ["序号", "点位名称", "点位编码", "算法类型", "识别结果", "审核结论", "问题类型", "图片"]
    header_row = 9
    for c, h in enumerate(detail_headers, 1):
        cell = ws.cell(header_row, c, h)
        cell.font = Font(bold=True)
        cell.border = border
        cell.alignment = centered
        cell.fill = PatternFill("solid", fgColor="DDDDDD")

    for idx, r in enumerate(rows, 1):
        line = header_row + idx
        values = [
            idx, r["point"], r["code"], r["algo"], r["recognition"],
            STATUS_TEXT.get(r["status"], "未审核"), r["reason"], r["image"],
        ]
        for c, value in enumerate(values, 1):
            cell = ws.cell(line, c, value)
            cell.border = border
            cell.alignment = centered if c in (1, 6, 7) else wrapped

    widths = [8, 38, 24, 22, 32, 12, 12, 42]
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = f"A{header_row + 1}"

    # Sheet 2：算法统计
    ws2 = wb.create_sheet("算法准确率")
    stat_headers = ["序号", "算法类型", "记录总数", "准确", "不准确", "拍照问题", "未审核", "准确率"]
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
        for c, value in enumerate([
            i, algo, a_total, a_ok, a_bad, counter.get(3, 0),
            counter.get(0, 0), f"{a_rate:.1f}%",
        ], 1):
            cell = ws2.cell(i + 1, c, value)
            cell.border = border
            cell.alignment = centered if c != 2 else wrapped
    for i, width in enumerate([8, 26, 12, 10, 10, 12, 10, 12], 1):
        ws2.column_dimensions[get_column_letter(i)].width = width

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"saved {out} rows={total} correct={correct} incorrect={incorrect} problem={problem}")


if __name__ == "__main__":
    main()
