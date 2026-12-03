#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-mode-default-persist.py

两件事：

1. 主图默认模式改成「原图三框」(overlay)：config-*.yaml 的
   Annotation_Image_Mode 改为 overlay，代码里的兜底默认值
   OVERLAY_MODE_DEFAULT 也改成 overlay。
2. 前端切换要「有记忆」：以前每次 state 刷新（判定、跳点位都会刷新）
   都会用 config 的 imageMode 覆盖 app.imageMode，用户点了切换立刻被打回去。
   现在只要用户点过一次主图按钮，本次标注任务内就一直保持所选模式
   （app.imageModeUserSet），直到再次点击切换。

依赖：patch-overlay-image-mode.py / patch-overlay-calib-conflict.py 已应用。

用法：
    python patch-overlay-mode-default-persist.py --dry-run
    python patch-overlay-mode-default-persist.py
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
MODEL = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
INTERACTIVE = MODEL / "interactive_mode.py"
CONFIGS = [MODEL / "config-1.yaml", MODEL / "config-2.yaml", MODEL / "config-3.yaml"]
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

PATCHES = [
    {
        "label": "后端兜底默认模式改为 overlay",
        "expect": 1,
        "skip_if": 'OVERLAY_MODE_DEFAULT = "overlay"',
        "old": 'OVERLAY_MODE_DEFAULT = "default"\n',
        "new": 'OVERLAY_MODE_DEFAULT = "overlay"\n',
    },
    {
        "label": "前端：新增 imageModeUserSet 初值",
        "expect": 1,
        "skip_if": "imageModeUserSet: false",
        "old": (
            "      // patch-overlay-image-mode: 主图模式 default/overlay/plain（初值来自 state）\n"
            '      imageMode: "default",\n'
        ),
        "new": (
            "      // patch-overlay-image-mode: 主图模式 default/overlay/plain（初值来自 state）\n"
            '      imageMode: "overlay",\n'
            "      // patch-overlay-mode-persist: 用户点过切换后，本次任务内保持选择\n"
            "      imageModeUserSet: false,\n"
        ),
    },
    {
        "label": "前端：state 刷新不再覆盖用户所选模式",
        "expect": 1,
        "skip_if": "if (!app.imageModeUserSet)",
        "old": (
            "      // patch-overlay-image-mode: 主图模式由 config 的 Annotation_Image_Mode 决定\n"
            '      app.imageMode = String(state.imageMode || "default");\n'
        ),
        "new": (
            "      // patch-overlay-image-mode: 主图模式由 config 的 Annotation_Image_Mode 决定\n"
            "      // patch-overlay-mode-persist: 用户点过切换后，本次任务内保持选择，\n"
            "      // 不被每次 state 刷新（判定/跳点位）打回 config 默认值。\n"
            "      if (!app.imageModeUserSet) {\n"
            '        app.imageMode = String(state.imageMode || "overlay");\n'
            "      }\n"
        ),
    },
    {
        "label": "前端：点击切换时记住用户选择",
        "expect": 1,
        "skip_if": "app.imageModeUserSet = true",
        "old": (
            "        const at = OVERLAY_MODE_CYCLE.indexOf(app.imageMode);\n"
            "        app.imageMode = OVERLAY_MODE_CYCLE[(at + 1) % OVERLAY_MODE_CYCLE.length];\n"
            "        btn.textContent = overlayModeLabel(app.imageMode);\n"
        ),
        "new": (
            "        const at = OVERLAY_MODE_CYCLE.indexOf(app.imageMode);\n"
            "        app.imageMode = OVERLAY_MODE_CYCLE[(at + 1) % OVERLAY_MODE_CYCLE.length];\n"
            "        // patch-overlay-mode-persist\n"
            "        app.imageModeUserSet = true;\n"
            "        btn.textContent = overlayModeLabel(app.imageMode);\n"
        ),
    },
]

CONFIG_OLD = (
    "#   default —— 底图用 image_result_*.zip 的平台渲染图，放大后叠加黄色小目标框（默认）\n"
    "#   overlay —— 底图用 detail 包内原图，叠加小目标框 + 推理大框 + 标定框（上一版行为）\n"
    "#   plain   —— 同 default 底图，但不画任何识别框\n"
    "Annotation_Image_Mode: default\n"
)
CONFIG_NEW = (
    "#   default —— 底图用 image_result_*.zip 的平台渲染图，放大后叠加黄色小目标框\n"
    "#   overlay —— 底图用 detail 包内原图，叠加小目标框 + 推理大框 + 标定框（默认）\n"
    "#   plain   —— 同 default 底图，但不画任何识别框\n"
    "Annotation_Image_Mode: overlay\n"
)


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


def apply_patches(path: Path, patches: list[dict], dry_run: bool, pending: list) -> int:
    text, has_bom, has_crlf = read_raw(path)
    errors = 0
    changed = False
    for patch in patches:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        changed = True
    if changed:
        if dry_run and path.suffix == ".py":
            compile(text, str(path), "exec")
        pending.append((path, text, has_bom, has_crlf))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="主图默认原图三框 + 前端模式记忆")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, _, _ = read_raw(INTERACTIVE)
    if "OVERLAY_MODE_CYCLE" not in text or "overlayModeLabel" not in text:
        print("[ERROR] 请先应用 patch-overlay-image-mode.py / patch-overlay-calib-conflict.py")
        return 1

    errors = 0
    pending: list[tuple[Path, str, bool, bool]] = []
    errors += apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)

    config_patch = [
        {
            "label": "config: Annotation_Image_Mode 默认改 overlay",
            "expect": 1,
            "skip_if": "Annotation_Image_Mode: overlay",
            "old": CONFIG_OLD,
            "new": CONFIG_NEW,
        }
    ]
    for config_path in CONFIGS:
        errors += apply_patches(config_path, config_patch, args.dry_run, pending)

    if errors:
        print(f"\n[ERROR] {errors} 个补丁锚点不匹配，未写入任何文件")
        return 1
    if not pending:
        print("\n[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("\n[DRY] 全部匹配通过，未写入")
        return 0

    for path, text, has_bom, has_crlf in pending:
        backup(path)
    for path, text, has_bom, has_crlf in pending:
        write_raw(path, text, has_bom, has_crlf)
        print(f"[WRITE] {path.relative_to(ROOT)}")
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
