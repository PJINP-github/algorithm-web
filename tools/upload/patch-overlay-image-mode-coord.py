#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-image-mode-coord.py

default 模式把底图放大了，主图像素空间就不再等于标定/推理用的坐标空间：
标定点、标定框、点击取点、自动聚焦 bbox 全都会按 1.5 倍偏移。

本补丁把「坐标空间」显式化：
  1. 后端 render_overlay 记录每张图的实际缩放比 overlay_coord_scales
  2. state() 给每个 item 下发 imageCoordScale（= 显示像素 / 坐标像素）
  3. 前端 app.imageCoordScale 跟着当前点位走（default 模式取 item 值，其余为 1）
  4. natW/natH 两个辅助函数返回坐标空间宽高，标定相关换算统一走它们
  5. 自动聚焦的 bbox 乘 imageCoordScale 换到像素空间

依赖：patch-overlay-image-mode.py 已应用。

用法：
    python patch-overlay-image-mode-coord.py --dry-run
    python patch-overlay-image-mode-coord.py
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

PATCHES = [
    {
        "label": "ReviewSession：记录每张图的缩放比",
        "expect": 1,
        "skip_if": "self.overlay_coord_scales: dict",
        "old": (
            "        self.overlay_cache: dict[str, bytes] = {}\n"
            "        self.overlay_done = 0\n"
        ),
        "new": (
            "        self.overlay_cache: dict[str, bytes] = {}\n"
            "        # patch-overlay-image-mode-coord: (algo, name) -> 显示像素/坐标像素\n"
            "        self.overlay_coord_scales: dict[tuple[str, str], float] = {}\n"
            "        self.overlay_done = 0\n"
        ),
    },
    {
        "label": "render_overlay：default 模式落下实际缩放比",
        "expect": 1,
        "skip_if": "self.overlay_coord_scales[(algo_type, image_name)] = scale",
        "old": (
            "            if max_width:\n"
            "                base_width = _overlay_image_size(base)[0]\n"
            "                if base_width and base_width * scale > max_width:\n"
            "                    scale = max_width / base_width\n"
            "\n"
            "        payload = render_overlay_image(\n"
        ),
        "new": (
            "            if max_width:\n"
            "                base_width = _overlay_image_size(base)[0]\n"
            "                if base_width and base_width * scale > max_width:\n"
            "                    scale = max_width / base_width\n"
            "\n"
            "        if active == \"default\":\n"
            "            # 放大后的像素空间 / 标注坐标空间，前端用它换算标定点与框\n"
            "            with self.overlay_lock:\n"
            "                self.overlay_coord_scales[(algo_type, image_name)] = float(scale)\n"
            "\n"
            "        payload = render_overlay_image(\n"
        ),
    },
    {
        "label": "state：给每个点位补 imageCoordScale",
        "expect": 1,
        "skip_if": "def _decorate_coord_scale",
        "old": (
            "    def state(self) -> dict[str, Any]:\n"
            "        with self.lock:\n"
            "            categories = self._current_categories()\n"
        ),
        "new": (
            "    # === patch-overlay-image-mode-coord ===\n"
            "    def _decorate_coord_scale(self, categories: list[dict[str, Any]]) -> None:\n"
            "        \"\"\"给每个点位补 imageCoordScale（显示像素 / 标定坐标像素）。\n"
            "\n"
            "        default 模式底图被放大过，前端画标定点、取点、自动聚焦都要按这个比例换算；\n"
            "        其余模式为 1，保持原有行为。\n"
            "        \"\"\"\n"
            "        scales = getattr(self, \"overlay_coord_scales\", None) or {}\n"
            "        for category in categories:\n"
            "            algo_type = str(category.get(\"algoType\") or \"\")\n"
            "            for item in category.get(\"images\") or []:\n"
            "                if not isinstance(item, dict):\n"
            "                    continue\n"
            "                name = str(item.get(\"imageName\") or \"\")\n"
            "                item[\"imageCoordScale\"] = float(scales.get((algo_type, name), 1.0) or 1.0)\n"
            "    # === /patch-overlay-image-mode-coord ===\n"
            "\n"
            "    def state(self) -> dict[str, Any]:\n"
            "        with self.lock:\n"
            "            categories = self._current_categories()\n"
        ),
    },
    {
        "label": "state：调用 _decorate_coord_scale",
        "expect": 1,
        "skip_if": "self._decorate_coord_scale(categories)",
        "old": (
            "            self._decorate_device_point_names(categories)\n"
            "            return {\n"
        ),
        "new": (
            "            self._decorate_device_point_names(categories)\n"
            "            self._decorate_coord_scale(categories)\n"
            "            return {\n"
        ),
    },
    {
        "label": "前端 app：imageCoordScale 默认值",
        "expect": 1,
        "skip_if": "imageCoordScale: 1,",
        "old": '      imageMode: "default",\n',
        "new": (
            '      imageMode: "default",\n'
            "      // patch-overlay-image-mode-coord: 显示像素 / 标定坐标像素（default 模式可能 >1）\n"
            "      imageCoordScale: 1,\n"
        ),
    },
    {
        "label": "前端 render：按点位取坐标比例",
        "expect": 1,
        "skip_if": "app.imageCoordScale = app.imageMode === \"default\"",
        "old": (
            "      const overlayOn = app.overlayEnabled === true && app.overlayReady === true;\n"
        ),
        "new": (
            "      const overlayOn = app.overlayEnabled === true && app.overlayReady === true;\n"
            "      // patch-overlay-image-mode-coord: default 模式底图被放大，标定坐标按比例换算\n"
            "      app.imageCoordScale = app.imageMode === \"default\"\n"
            "        ? Number(item.imageCoordScale || 1) || 1\n"
            "        : 1;\n"
        ),
    },
    {
        "label": "前端：natW/natH 坐标空间宽高",
        "expect": 1,
        "skip_if": "function natW(image)",
        "old": "    const OVERLAY_MODE_CYCLE = [\"default\", \"overlay\", \"plain\"];\n",
        "new": (
            "    // === patch-overlay-image-mode-coord ===\n"
            "    // 主图可能是放大后的版本（default 模式），标定/推理的坐标空间仍是原图尺寸。\n"
            "    // natW/natH 返回坐标空间宽高：显示像素 / imageCoordScale。\n"
            "    function natW(image) { return image[\"naturalWidth\"] / (Number(app.imageCoordScale) || 1); }\n"
            "    function natH(image) { return image[\"naturalHeight\"] / (Number(app.imageCoordScale) || 1); }\n"
            "    // === /patch-overlay-image-mode-coord ===\n"
            "    const OVERLAY_MODE_CYCLE = [\"default\", \"overlay\", \"plain\"];\n"
        ),
    },
    {
        "label": "前端：自动聚焦 bbox 换算到像素空间",
        "expect": 1,
        "skip_if": "item.bbox.map(v => Number(v) * cs)",
        "old": "      const [x1, y1, x2, y2] = item.bbox.map(Number);\n",
        "new": (
            "      // patch-overlay-image-mode-coord: bbox 与坐标空间一致，主图放大后要乘比例\n"
            "      const cs = Number(app.imageCoordScale) || 1;\n"
            "      const [x1, y1, x2, y2] = item.bbox.map(v => Number(v) * cs);\n"
        ),
    },
    {
        "label": "前端按钮：切模式后重算坐标比例并重绘标定层",
        "expect": 1,
        "skip_if": "// patch-overlay-image-mode-coord: 只有 default 模式底图被放大",
        "old": (
            "        const next = `${base}?mode=${encodeURIComponent(app.imageMode)}`;\n"
            "        image.dataset.baseSrc = next;\n"
            "        image.src = `${next}&t=${Date.now()}`;\n"
            "        return;\n"
        ),
        "new": (
            "        const next = `${base}?mode=${encodeURIComponent(app.imageMode)}`;\n"
            "        image.dataset.baseSrc = next;\n"
            "        image.src = `${next}&t=${Date.now()}`;\n"
            "        // patch-overlay-image-mode-coord: 只有 default 模式底图被放大\n"
            "        app.imageCoordScale = app.imageMode === \"default\"\n"
            "          ? Number(item.imageCoordScale || 1) || 1\n"
            "          : 1;\n"
            "        renderPointOverlays();\n"
            "        renderBoxOverlays();\n"
            "        return;\n"
        ),
    },
]

# 标定相关换算统一走 natW/natH（4 份重复函数一起换）
RAW_REPLACEMENTS = [
    ("img.naturalWidth", "natW(img)"),
    ("img.naturalHeight", "natH(img)"),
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
    parser = argparse.ArgumentParser(description="default 模式的标定坐标换算")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    if "OVERLAY_MODE_DEFAULT = " not in text:
        print("[ERROR] 请先应用 patch-overlay-image-mode.py")
        return 1

    applied = skipped = errors = 0
    for patch in PATCHES:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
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

    # 标定换算统一走 natW/natH
    replaced = 0
    for old, new in RAW_REPLACEMENTS:
        count = text.count(old)
        if new in text and count:
            # 已替换过的行不会命中 old（old 是 img.naturalWidth），这里 count 才是待换数量
            pass
        if count:
            text = text.replace(old, new)
            replaced += count
            print(f"[OK]   {old} → {new}（{count} 处）")

    if applied == 0 and replaced == 0:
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
