"""批量目录推理：按子目录名匹配算法能力，逐图本地推理并输出统计 xlsx。

目录约定（与「模型推理 → 导入目录」一致）：
    <批次根目录>/
        light_pgdzsd_mn/            <- 一级子目录名 = 算法能力 id
            a.jpg
            b.jpg
        meter_digital_ylb/
            ...
        _backup/                    <- 不匹配能力 id 的目录，默认跳过

产物（全部落在目标根目录，不写入算法子目录、也不改动原图）：
    - 推理统计_<YYYYMMDD>.xlsx：所有算法逐图一行 + 合计行，含算法类别与结果摘要
        「图片」列只写文件名（不含母文件夹）；行序为已检出在前、未检出在后，
        同一「结果摘要」的行聚成一组
    - 推理结果_<YYYYMMDD>/：按检出结果分类归档的图片副本
        已检出/<算法类别>/<结果摘要>.jpg
        未检出/<算法类别>/<结果摘要>.jpg   （推理失败也归到这里）
      文件名取统计表「结果摘要」列，重复时追加 _2、_3

进度协议：向 stdout 打印 `@@PROGRESS done total label`，
由 Rust 侧转成任务进度条（不会进入运行日志）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import portal_bridge as bridge

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
PROGRESS_PREFIX = "@@PROGRESS"
STATUS_DETECTED = "已检出"
STATUS_EMPTY = "未检出"
STATUS_FAILED = "推理失败"

# 结果图片归档目录：<根目录>/推理结果_<日期>/{已检出,未检出}/<算法类别>/<结果摘要>.jpg
EXPORT_DIR_PREFIX = "推理结果_"
EXPORT_DETECTED = "已检出"
EXPORT_UNDETECTED = "未检出"
# Windows 文件名非法字符（冒号单独处理成全角，保留摘要可读性）
INVALID_NAME_CHARS = re.compile(r'[\\/*?"<>|\x00-\x1f]')

# 统计表嵌图配置所在文件（model/authority.yaml），可用 Trueno_Batch_Stats 覆盖
CONFIG_FILE = Path(__file__).resolve().parent.parent / "authority.yaml"

DEFAULT_IMAGE_OPTIONS: dict[str, Any] = {
    # 是否把「原图 / 推理图」嵌进统计表
    "embed_images": True,
    # 长边像素上限：0 = 保持原尺寸。越小表格越轻，细节越少
    "max_side": 320,
    # 嵌入格式：png（无损）/ jpeg（有损、体积小）
    "format": "png",
    # png 压缩级别 0-9（无损，越大体积越小、写入越慢）
    "compress_level": 6,
    # jpeg 质量 40-100（仅 format=jpeg 生效）
    "jpeg_quality": 88,
    # 最多为多少行嵌图，0 = 不限制
    "embed_image_limit": 0,
}

# 表格里图片列的显示高度（像素）；嵌入数据本身不缩放，只是显示尺寸
DISPLAY_IMAGE_HEIGHT = 120


def clamp(value: Any, low: int, high: int, fallback: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def load_image_options() -> dict[str, Any]:
    """读取 model/authority.yaml 的 Trueno_Batch_Stats 块，缺失时用默认值。"""
    options = dict(DEFAULT_IMAGE_OPTIONS)
    try:
        import yaml

        data = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - 配置缺失/损坏时退回默认值，不阻断推理
        return options
    block = data.get("Trueno_Batch_Stats") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return options
    if "embed_images" in block:
        options["embed_images"] = bool(block.get("embed_images"))
    fmt = str(block.get("format", options["format"]) or "png").strip().lower()
    options["format"] = "jpeg" if fmt in {"jpeg", "jpg"} else "png"
    options["max_side"] = clamp(block.get("max_side", options["max_side"]), 0, 4096, 320)
    options["compress_level"] = clamp(block.get("compress_level", 6), 0, 9, 6)
    options["jpeg_quality"] = clamp(block.get("jpeg_quality", 88), 40, 100, 88)
    options["embed_image_limit"] = clamp(block.get("embed_image_limit", 0), 0, 100000, 0)
    return options


def encode_image(image: Any, options: dict[str, Any]) -> dict[str, Any]:
    """按配置缩放长边后编码，PNG 为无损；返回嵌入字节与像素尺寸。"""
    import cv2

    target = image
    max_side = int(options["max_side"])
    height, width = image.shape[:2]
    if max_side > 0 and max(height, width) > max_side:
        scale = max_side / float(max(height, width))
        target = cv2.resize(
            image,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    if options["format"] == "jpeg":
        params = [int(cv2.IMWRITE_JPEG_QUALITY), int(options["jpeg_quality"])]
        ok, buffer = cv2.imencode(".jpg", target, params)
    else:
        params = [int(cv2.IMWRITE_PNG_COMPRESSION), int(options["compress_level"])]
        ok, buffer = cv2.imencode(".png", target, params)
    if not ok:
        raise ValueError("图片编码失败")
    return {
        "data": buffer.tobytes(),
        "width": int(target.shape[1]),
        "height": int(target.shape[0]),
    }


def decode_data_url(value: Any) -> Any:
    """把推理结果里的 JPEG/PNG data URL 还原成 BGR 图；失败返回 None。"""
    import base64

    import cv2
    import numpy as np

    text = str(value or "")
    if "," not in text:
        return None
    try:
        raw = base64.b64decode(text.split(",", 1)[1])
    except Exception:  # noqa: BLE001 - 结果图缺失时只影响嵌图
        return None
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)



# 真正的 stdout：库的噪声会被静音，只有这里的输出会进入运行日志
_REPORTER = sys.stdout


def emit_progress(done: int, total: int, label: str) -> None:
    """输出进度标记，Rust 侧解析后更新进度条。"""
    print(f"{PROGRESS_PREFIX} {done} {total} {label}", file=_REPORTER, flush=True)


def log(text: str) -> None:
    print(text, file=_REPORTER, flush=True)


def silence_libraries() -> None:
    """静音 ultralytics / onnxruntime / trueno3 的加载与推理日志。

    运行日志只保留进度条与少量里程碑，避免逐图推理时刷屏。
    """
    import logging
    import os

    logging.getLogger().setLevel(logging.ERROR)
    for name in ("ultralytics", "trueno3", "local_inference", "PIL", "matplotlib"):
        logging.getLogger(name).setLevel(logging.ERROR)
    # 库走 sys.stdout 打印的进度条 / 加载提示
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
    # C 扩展（onnxruntime 等）直接写 fd 2 的告警
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull_fd, 2)
        os.close(devnull_fd)
    except OSError:
        pass


def nonconflicting_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.stem}_{int(time.time())}{path.suffix}")


def safe_stem(value: Any, fallback: str = "未命名") -> str:
    """结果摘要 → 可用的文件名主干。

    冒号换成全角（Windows 不允许半角冒号，但全角可读性更好），其余非法字符换成下划线，
    并裁掉首尾的点与空格、限制长度，避免超长路径无法创建。
    """
    text = str(value or "").strip().replace(":", "：")
    text = INVALID_NAME_CHARS.sub("_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > 80:
        text = text[:80].rstrip(" .")
    return text or fallback


def export_result_images(root: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把图片按「已检出 / 未检出」复制到根目录下的结果文件夹。

    结构：<根目录>/推理结果_<日期>/{已检出,未检出}/<算法类别>/<结果摘要>.<原扩展名>
    只复制原图（不改动、不删除源文件），推理失败的图片归入「未检出」。
    """
    import shutil

    base = nonconflicting_path(root / f"{EXPORT_DIR_PREFIX}{datetime.now().strftime('%Y%m%d')}")
    folders = {True: base / EXPORT_DETECTED, False: base / EXPORT_UNDETECTED}
    counts = {True: 0, False: 0}
    errors = 0
    seen: dict[Path, set[str]] = {}

    sources = [row for row in rows if isinstance(row.get("path"), Path) and row["path"].is_file()]
    if not sources:
        return {"dir": "", "detected_dir": "", "undetected_dir": "", "detected": 0,
                "undetected": 0, "errors": 0}
    # 两个分类目录都先建好，即使某一类为空，结构也与约定一致
    for folder in folders.values():
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            errors += 1
            log(f"[WARN] 创建结果目录失败 {folder}：{exc}")

    for row in sources:
        source = row["path"]
        detected = bool(row.get("detected"))
        category = safe_stem(row.get("ability"), "未分类")
        target_dir = folders[detected] / category
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            errors += 1
            log(f"[WARN] 创建结果目录失败 {target_dir}：{exc}")
            continue

        default_stem = STATUS_FAILED if row.get("status") == STATUS_FAILED else STATUS_EMPTY
        summary_text = str(row.get("summary") or "").strip()
        if summary_text in {"", "-", "—"}:
            summary_text = default_stem
        stem = safe_stem(summary_text, default_stem)
        suffix = source.suffix.lower() or ".jpg"
        names = seen.setdefault(target_dir, set())
        name = f"{stem}{suffix}"
        index = 2
        while name.lower() in names or (target_dir / name).exists():
            name = f"{stem}_{index}{suffix}"
            index += 1
        names.add(name.lower())
        try:
            shutil.copy2(source, target_dir / name)
            counts[detected] += 1
        except OSError as exc:
            errors += 1
            log(f"[WARN] 复制结果图片失败 {source.name}：{exc}")

    total = counts[True] + counts[False]
    if not total:
        return {"dir": "", "detected_dir": "", "undetected_dir": "", "detected": 0,
                "undetected": 0, "errors": errors}
    return {
        "dir": str(base),
        "detected_dir": str(folders[True]),
        "undetected_dir": str(folders[False]),
        "detected": counts[True],
        "undetected": counts[False],
        "errors": errors,
    }


def match_ability(folder: str, ability_ids: list[str]) -> str:
    """文件夹名 → 能力 id：先精确匹配，再容忍拼写差异（isolar_* ↔ isolator_*）。

    只做两类收敛，避免 switch_pgbhyb_mn / switch_pgkqkg_mn 这类近似算法被错配：
    1) 词尾 -ator/-tor/-or/-ar 归一（isolator / isolar → isol）
    2) 一侧多出的尾部标记只能是 p / mn / n / h
    """
    if folder in ability_ids:
        return folder
    lowered = {item.lower(): item for item in ability_ids}
    if folder.lower() in lowered:
        return lowered[folder.lower()]

    parts = [token for token in (_canon_token(piece) for piece in folder.lower().split("_")) if token]
    for candidate in ability_ids:
        other = [
            token
            for token in (_canon_token(piece) for piece in candidate.lower().split("_"))
            if token
        ]
        if parts == other:
            return candidate
        shorter, longer = (parts, other) if len(parts) <= len(other) else (other, parts)
        if (
            len(longer) - len(shorter) <= 2
            and longer[: len(shorter)] == shorter
            and set(longer[len(shorter):]) <= {"p", "mn", "n", "h"}
        ):
            return candidate
    return ""


def _canon_token(token: str) -> str:
    return re.sub(r"(?:ator|tor|or|ar)$", "", token) or token


def collect_images(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )


def prefer_onnx(candidates: list[Any]) -> list[Any]:
    """本地推理优先 onnx；没有 onnx 时返回空列表，由调用方回退。"""
    return [item for item in candidates if str(item.suffix).lower() == ".onnx"]


def resolve_plan(
    current: Any,
    ability: str,
    entry: dict[str, Any],
    onnx_candidates: list[Any],
    all_candidates: list[Any],
) -> tuple[str, dict[str, str], str, bool]:
    """复刻 portal_bridge.infer 的能力/权重解析，返回 (真实能力名, 阶段覆盖, 权重, 是否 onnx)。

    权重选择：有 onnx 就用 onnx（本地推理链路约定），没有 onnx 才回退最新 .pt 并告警。
    """
    newest = bridge.mapped_model(entry, all_candidates)
    onnx_best = bridge.mapped_model(entry, onnx_candidates) if onnx_candidates else None
    used_onnx = onnx_best is not None
    selected = onnx_best if onnx_best is not None else newest
    selected_rel = str(getattr(selected, "relative_path", "") or "")
    if not selected_rel:
        raise ValueError("该算法没有可用权重文件")
    used_onnx = used_onnx or selected_rel.lower().endswith(".onnx")

    catalog_ability = ability
    selected_name = Path(selected_rel).name.lower()
    uses_portal_pipeline = bridge.OCR_MODEL_HINT in selected_name or any(
        token in selected_name
        for token in ("pose-meter-single", "pose-pointer-single", "pose-marks-single")
    )
    if not uses_portal_pipeline:
        catalog_ability = bridge.resolve_ability_name(current, ability, selected_rel)
    ability_name = bridge.selected_ability(current, catalog_ability, selected_rel)
    overrides = bridge.stage_overrides(current, ability_name, selected_rel)
    overrides.update(
        bridge.chain_overrides(current, ability_name, selected_rel, all_candidates)
    )
    return ability_name, overrides, selected_rel, used_onnx


def summarise_detections(result: dict[str, Any]) -> tuple[int, float | None, str]:
    detections = result.get("detections") or []
    if not isinstance(detections, list):
        detections = []
    confidences = [
        float(item.get("confidence"))
        for item in detections
        if isinstance(item, dict) and item.get("confidence") is not None
    ]
    best = max(confidences) if confidences else None
    names: list[str] = []
    for item in detections[:5]:
        if not isinstance(item, dict):
            continue
        text = (
            item.get("display_name")
            or item.get("value")
            or item.get("class_name")
            or ""
        )
        if text and str(text) not in names:
            names.append(str(text))
    summary = "、".join(names)
    if len(detections) > 5:
        summary += "…"
    desc = str(result.get("desc") or "").strip()
    if desc:
        summary = desc if not summary else f"{summary}（{desc}）"
    return len(detections), best, summary or "-"


def group_key(row: dict[str, Any]) -> tuple[bool, str]:
    """统计表分组键：先是否检出，再「结果摘要」。"""
    return (bool(row.get("detected")), str(row.get("summary") or "").strip() or "-")


def order_rows_for_sheet(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """统计表行序：已检出全部在前、未检出在后；同「结果摘要」的行聚成一组。

    组内按算法类别、原始顺序排列，保持同一类别内的图片连续可读。
    """
    indexed = list(enumerate(rows))
    indexed.sort(
        key=lambda item: (
            0 if bool(item[1].get("detected")) else 1,
            str(item[1].get("summary") or "").strip(),
            str(item[1].get("ability") or ""),
            item[0],
        )
    )
    return [row for _, row in indexed]


def write_statistics_xlsx(
    directory: Path,
    rows: list[dict[str, Any]],
    total_detected: int,
    total_undetected: int,
    total_failed: int,
) -> Path:
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    # 已检出在前、同「结果摘要」聚组，嵌图与行高都按这个顺序对齐
    rows = order_rows_for_sheet(rows)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "推理统计"
    headers = [
        "图片",
        "算法类别",
        "是否检出",
        "检测数",
        "最高置信度",
        "原图",
        "推理图",
        "结果摘要",
        "耗时(ms)",
        "状态",
    ]
    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    # 分组底色：同「结果摘要」的行同色，相邻组交替，方便一眼看出分组边界
    band_fills = (None, PatternFill("solid", fgColor="F5F8FC"))
    for column, title in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=column, value=title)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    previous_group: tuple[bool, str] | None = None
    group_index = -1
    for index, row in enumerate(rows, start=2):
        key = group_key(row)
        if key != previous_group:
            previous_group = key
            group_index += 1
        band = band_fills[group_index % len(band_fills)]

        source = row.get("path")
        relative = str(row.get("image") or "")
        # 「图片」列只显示文件名，母文件夹放进单元格批注里保留溯源信息
        name = Path(source).name if isinstance(source, Path) else Path(relative).name
        values = [
            name,
            row.get("ability", ""),
            "是" if row["detected"] else "否",
            row["count"],
            "" if row["confidence"] is None else round(row["confidence"], 4),
            "",
            "",
            row["summary"],
            row["elapsed_ms"],
            row["status"],
        ]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=index, column=column, value=value)
            cell.border = border
            cell.alignment = Alignment(vertical="center", wrap_text=column in (1, 8))
            if band is not None:
                cell.fill = band
        if relative and relative != name:
            sheet.cell(row=index, column=1).comment = Comment(relative, "批量推理")

    # 原图 / 推理图：按显示高度等比缩放到单元格内，嵌入数据本身不缩放
    streams: list[Any] = []
    column_px = [0, 0]
    for offset, row in enumerate(rows):
        excel_row = offset + 2
        placed = False
        for slot, key in enumerate(("original", "annotated")):
            payload = row.get(key)
            if not payload:
                continue
            stream = BytesIO(payload["data"])
            picture = XLImage(stream)
            picture.height = DISPLAY_IMAGE_HEIGHT
            picture.width = max(
                1,
                round(DISPLAY_IMAGE_HEIGHT * payload["width"] / max(payload["height"], 1)),
            )
            sheet.add_image(picture, f"{get_column_letter(6 + slot)}{excel_row}")
            streams.append(stream)  # openpyxl 保存时才读流，必须保活
            column_px[slot] = max(column_px[slot], picture.width)
            placed = True
        if placed:
            sheet.row_dimensions[excel_row].height = DISPLAY_IMAGE_HEIGHT * 0.75 + 6

    summary_row = len(rows) + 2
    sheet.cell(row=summary_row, column=1, value="合计").font = Font(bold=True)
    sheet.cell(row=summary_row, column=2, value=len(rows))
    sheet.cell(row=summary_row, column=3, value=f"已检出 {total_detected}")
    sheet.cell(row=summary_row, column=4, value=f"未检出 {total_undetected}")
    sheet.cell(row=summary_row, column=10, value=f"失败 {total_failed}")

    widths = [42, 20, 10, 8, 12, 0, 0, 46, 12, 12]
    widths[5] = max(12, round(column_px[0] / 7) + 2) if column_px[0] else 14
    widths[6] = max(12, round(column_px[1] / 7) + 2) if column_px[1] else 14
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "A2"

    target = nonconflicting_path(directory / f"推理统计_{datetime.now().strftime('%Y%m%d')}.xlsx")
    workbook.save(target)
    return target


def run(root: Path, inference_mode: str, limit: int) -> dict[str, Any]:
    started = time.perf_counter()
    current = bridge.engine()
    entries = {str(entry.get("id")): entry for entry in bridge.configured_entries(current)}
    ability_ids = list(entries.keys())
    for key in current._abilities:
        if key not in entries:
            entries[key] = {"id": key}
            ability_ids.append(key)
    candidates = current.discover_models()
    onnx_candidates = prefer_onnx(candidates)
    if not onnx_candidates:
        log("[WARN] 未发现 onnx 权重，已回退到其它格式（.pt）推理")

    matched: list[tuple[str, str, Path]] = []
    skipped: list[str] = []
    aliases: list[str] = []
    for item in sorted(root.iterdir(), key=lambda p: p.name):
        if not item.is_dir():
            continue
        ability = match_ability(item.name, ability_ids)
        if ability:
            matched.append((item.name, ability, item))
            if ability != item.name:
                aliases.append(f"{item.name}→{ability}")
        else:
            skipped.append(item.name)

    if aliases:
        log(f"近似匹配算法目录：{', '.join(aliases)}")
    if skipped:
        log(f"跳过 {len(skipped)} 个非算法目录：{', '.join(skipped[:8])}"
            + ("…" if len(skipped) > 8 else ""))
    if not matched:
        raise ValueError("所选目录下没有匹配算法 id 的子目录，未执行推理")

    plan_images = [
        (folder, ability, directory, collect_images(directory))
        for folder, ability, directory in matched
    ]
    total_images = sum(len(images) for _, _, _, images in plan_images)
    if limit > 0:
        total_images = min(total_images, limit)
    log(f"匹配算法目录 {len(matched)} 个，待推理图片 {total_images} 张")
    image_options = load_image_options()
    embed_images = bool(image_options["embed_images"])
    if embed_images:
        compress = (
            f"PNG 无损压缩级别 {image_options['compress_level']}"
            if image_options["format"] == "png"
            else f"JPEG 质量 {image_options['jpeg_quality']}"
        )
        log(
            f"统计表嵌入原图与推理图：长边 "
            f"{image_options['max_side'] or '原尺寸'} px，{compress}"
        )
    emit_progress(0, max(total_images, 1), "准备")

    abilities: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    done = 0
    total_detected = total_undetected = total_failed = 0

    for folder, ability, directory, images in plan_images:
        entry = entries[ability]
        ability_result: dict[str, Any] = {
            "ability": ability,
            "folder": folder,
            "images": len(images),
            "detected": 0,
            "undetected": 0,
            "failed": 0,
            "onnx": False,
            "error": "",
        }
        try:
            ability_name, overrides, model_rel, used_onnx = resolve_plan(
                current, ability, entry, onnx_candidates, candidates
            )
        except Exception as exc:  # noqa: BLE001 - 单个能力失败不阻断整批
            ability_result["error"] = str(exc)
            ability_result["failed"] = len(images)
            log(f"[WARN] {ability} 跳过：{exc}")
            # 仍然登记到统计表与结果归档：这些图属于「推理失败」，应能在未检出目录里找到
            for image_path in images:
                all_rows.append(
                    {
                        "image": image_path.relative_to(root).as_posix(),
                        "path": image_path,
                        "ability": ability,
                        "detected": False,
                        "count": 0,
                        "confidence": None,
                        "summary": f"{STATUS_FAILED}：{exc}",
                        "elapsed_ms": 0,
                        "status": STATUS_FAILED,
                    }
                )
            abilities.append(ability_result)
            total_failed += len(images)
            done += len(images)
            emit_progress(min(done, total_images), max(total_images, 1), ability)
            continue

        ability_result["onnx"] = used_onnx
        ability_result["model"] = model_rel
        rows: list[dict[str, Any]] = []
        ability_undetected = 0
        ability_failed = 0
        ability_detected = 0

        for image_path in images:
            if limit > 0 and done >= limit:
                break
            rel = image_path.relative_to(root).as_posix()
            row: dict[str, Any] = {
                "image": rel,
                "path": image_path,
                "detected": False,
                "count": 0,
                "confidence": None,
                "summary": "",
                "elapsed_ms": 0,
                "status": STATUS_EMPTY,
            }
            try:
                image = bridge.imread_chinese(str(image_path))
                if image is None:
                    raise ValueError("无法读取图片")
                # 引擎会在传入图上就地画框，先留一份原图给统计表用
                original = image.copy() if embed_images else image
                result = current.infer(
                    image=image,
                    ability_name=ability_name,
                    stage_models=overrides or None,
                    helpers=None,
                    calibration=None,
                    inference_mode=inference_mode,
                )
                count, confidence, summary = summarise_detections(result)
                row.update(
                    detected=count > 0,
                    count=count,
                    confidence=confidence,
                    summary=summary,
                    elapsed_ms=round(float(result.get("elapsed_ms") or 0), 1),
                    status=STATUS_DETECTED if count > 0 else STATUS_EMPTY,
                )
                if count > 0:
                    ability_detected += 1
                else:
                    ability_undetected += 1
                if embed_images and (
                    image_options["embed_image_limit"] <= 0
                    or done < image_options["embed_image_limit"]
                ):
                    try:
                        row["original"] = encode_image(original, image_options)
                        annotated = decode_data_url(result.get("annotated_image"))
                        if annotated is not None:
                            row["annotated"] = encode_image(annotated, image_options)
                    except Exception as exc:  # noqa: BLE001 - 嵌图失败不影响推理结果
                        log(f"[WARN] {rel} 嵌图失败：{exc}")
            except Exception as exc:  # noqa: BLE001 - 单图失败继续
                ability_failed += 1
                row.update(status=STATUS_FAILED, summary=f"{STATUS_FAILED}：{exc}")
            rows.append(row)
            done += 1
            emit_progress(min(done, max(total_images, 1)), max(total_images, 1), ability)

        # 统计表统一落在目标根目录：这里只把行数据汇总起来
        for row in rows:
            row["ability"] = ability
        all_rows.extend(rows)

        ability_result.update(
            detected=ability_detected,
            undetected=ability_undetected,
            failed=ability_failed,
        )
        abilities.append(ability_result)
        total_detected += ability_detected
        total_undetected += ability_undetected
        total_failed += ability_failed

    xlsx_path = Path()
    if all_rows:
        try:
            xlsx_path = write_statistics_xlsx(
                root, all_rows, total_detected, total_undetected, total_failed
            )
            log(
                f"统计表已生成：{xlsx_path.name}（{len(all_rows)} 行，"
                f"{xlsx_path.stat().st_size / 1024:.0f} KB）"
            )
        except Exception as exc:  # noqa: BLE001 - 统计失败不影响推理结果
            log(f"[WARN] 统计表写入失败：{exc}")
            xlsx_path = Path()

    export: dict[str, Any] = {"dir": "", "detected_dir": "", "undetected_dir": "",
                              "detected": 0, "undetected": 0, "errors": 0}
    if all_rows:
        try:
            export = export_result_images(root, all_rows)
            if export["dir"]:
                log(
                    f"结果图片已归档：{Path(export['dir']).name}"
                    f"（{EXPORT_DETECTED} {export['detected']} 张 / "
                    f"{EXPORT_UNDETECTED} {export['undetected']} 张）"
                )
            if export["errors"]:
                log(f"[WARN] 有 {export['errors']} 张图片归档失败")
        except Exception as exc:  # noqa: BLE001 - 归档失败不影响推理结果
            log(f"[WARN] 结果图片归档失败：{exc}")

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    emit_progress(max(total_images, 1), max(total_images, 1), "完成")
    log(
        f"批量推理完成：已检出 {total_detected} / 未检出 {total_undetected} / "
        f"失败 {total_failed}，耗时 {elapsed_ms / 1000:.1f}s"
    )
    return {
        "ok": True,
        "batch": True,
        "root": str(root),
        "inference_mode": inference_mode,
        "onnx": bool(abilities) and all(item.get("onnx") for item in abilities),
        "total": total_detected + total_undetected + total_failed,
        "detected": total_detected,
        "undetected": total_undetected,
        "failed": total_failed,
        "skipped": skipped,
        "aliases": aliases,
        "onnx_abilities": sum(1 for item in abilities if item.get("onnx")),
        "abilities": abilities,
        "xlsx": str(xlsx_path) if xlsx_path else "",
        "export_dir": export["dir"],
        "export_detected_dir": export["detected_dir"],
        "export_undetected_dir": export["undetected_dir"],
        "export_detected": export["detected"],
        "export_undetected": export["undetected"],
        "export_errors": export["errors"],
        "elapsed_ms": elapsed_ms,
        "status": "detected" if total_detected else "empty",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--result", default="")
    parser.add_argument("--inference-mode", default="local")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if not args.verbose:
        silence_libraries()

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"目录不存在：{root}")
    try:
        result = run(root, args.inference_mode, args.limit)
    except Exception as exc:  # noqa: BLE001 - 统一转成非零退出码
        if args.verbose:
            traceback.print_exc()
        raise SystemExit(f"批量推理失败：{exc}") from exc

    if args.result:
        result_path = Path(args.result).expanduser().resolve()
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(
            json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    # 结果 JSON 由 --result 落盘给 Rust 侧读取，这里不再打印以免刷屏


if __name__ == "__main__":
    main()
