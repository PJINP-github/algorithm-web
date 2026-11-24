#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-item-idx.py

小框标签的序号改为「detail.json 给定」，不再用渲染时的自增计数。

背景：一张图里有两套编号
    algo_log 的 `result: {0: ..., 1: ..., 5: ..., 6: ...}`
        键是检测槽位，类别被过滤后会出现空洞，不是目标序号。
    detail.json 的 `result_items[].idx`
        平台展示的目标序号（1/2/3/4），与 result: 的有效框按顺序一一对应。

本补丁取后者：`1:压板合 0.896` 里的 1 来自 result_items[].idx。
result_items 可能含「识别为空」占位项（无 box），因此先按 conf 精确匹配，
匹配不到再按非空项顺序兜底；两者都拿不到才退回渲染顺序。

用法：
    python patch-overlay-item-idx.py --dry-run
    python patch-overlay-item-idx.py
"""
from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    cur = start.resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / "Cargo.toml").is_file() and (candidate / "model").is_dir():
            return candidate
    raise RuntimeError(f"未找到项目根: {start}")


ROOT = find_root(Path(__file__).resolve().parent)
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

NEW_FUNC = '''def _overlay_assign_idx(record: dict[str, Any], boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给每个小框配上 detail.json 自带的 result_items[].idx。

    序号取自 detail.json，不是渲染时的自增计数：同一张图里 `result:` 的键是
    检测槽位（类别被过滤后可能 0/1/5/6 跳号），而 result_items[].idx 才是
    平台展示的目标序号（1/2/3/4）。result_items 可能含「识别为空」占位项
    （无 box），所以优先按 conf 精确匹配，匹配不到再按非空项顺序兜底。
    """
    items = record.get("result_items") if isinstance(record, dict) else None
    candidates: list[Any] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict) or item.get("empty") is True:
                continue
            candidates.append(item)

    used: set[int] = set()
    for order, box in enumerate(boxes, 1):
        slot_hit = -1
        for slot, item in enumerate(candidates):
            if slot in used:
                continue
            try:
                if abs(float(item.get("conf")) - float(box.get("conf"))) < 1e-9:
                    slot_hit = slot
                    break
            except (TypeError, ValueError):
                continue
        if slot_hit < 0:
            for slot in range(len(candidates)):
                if slot not in used:
                    slot_hit = slot
                    break
        if slot_hit < 0:
            box["idx"] = str(order)
            continue
        used.add(slot_hit)
        idx = candidates[slot_hit].get("idx")
        box["idx"] = str(idx) if idx not in (None, "") else str(order)
    return boxes


'''

PATCHES = [
    {
        "label": "新增 _overlay_assign_idx（读 result_items[].idx）",
        "expect": 1,
        "sentinel": "def _overlay_assign_idx(",
        "skip_if": "def _overlay_assign_idx(",
        "old": "def _detail_outer_rect(record: dict[str, Any]) -> tuple[float, float, float, float] | None:\n",
        "new": NEW_FUNC
        + "def _detail_outer_rect(record: dict[str, Any]) -> tuple[float, float, float, float] | None:\n",
    },
    {
        "label": "_detail_instance_boxes 返回前赋 idx",
        "expect": 1,
        "sentinel": "return _overlay_assign_idx(record, _detail_log_boxes(record))",
        "old": "    return _detail_log_boxes(record)\n",
        "new": "    return _overlay_assign_idx(record, _detail_log_boxes(record))\n",
    },
    {
        "label": "标签序号取 item[\"idx\"]",
        "expect": 1,
        "sentinel": 'number = item.get("idx") or str(index)',
        "old": '                text = f"{index}:{tag}"\n',
        "new": (
            '                number = item.get("idx") or str(index)\n'
            '                text = f"{number}:{tag}"\n'
        ),
    },
]


def read_raw(path: Path):
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), has_bom, has_crlf


def write_raw(path: Path, text: str, has_bom: bool, has_crlf: bool):
    if has_crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def backup(path: Path):
    if not path.is_file():
        return
    target = BACKUP_DIR / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)


def _line_offsets(text: str) -> list[int]:
    offsets = [0]
    for index, char in enumerate(text):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def find_matches(text: str, old: str) -> list[tuple[int, int]]:
    """行级宽松匹配（忽略行尾空白），返回字符区间。"""
    text_lines = text.split("\n")
    old_lines = old.rstrip("\n").split("\n")
    count = len(old_lines)
    if count == 0:
        return []
    norm_old = [line.rstrip() for line in old_lines]
    offsets = _line_offsets(text)
    results: list[tuple[int, int]] = []
    for index in range(len(text_lines) - count + 1):
        if [text_lines[index + k].rstrip() for k in range(count)] == norm_old:
            start = offsets[index]
            end = offsets[index + count] if index + count < len(offsets) else len(text)
            results.append((start, end))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="小框序号改用 detail.json 的 result_items[].idx")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    applied = skipped = errors = 0
    for patch in PATCHES:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        sentinel = patch.get("sentinel") or patch["new"].strip().splitlines()[-1].strip()
        if sentinel and sentinel in text and patch["old"].strip() not in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        applied += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁锚点不匹配，未写入")
        return 1
    if applied == 0:
        print("[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("[DRY] 全部匹配通过，未写入")
        return 0

    backup(INTERACTIVE)
    write_raw(INTERACTIVE, text, has_bom, has_crlf)
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
