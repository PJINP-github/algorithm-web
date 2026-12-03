#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-label-font.py

小目标黄框的文字太大，8 个小框的标签叠在一起把设备挡住了（闵村
light_pgxzsd_mn 第 100 张就是典型）。本补丁：

1. 字号改成按「框体横向宽度 / 整张图片宽度」的比例决定：
       字号 = 图宽 × (框宽/图宽) × scale = 框宽 × scale
   再夹到 [min, max]，小框只配小字号；默认 scale=0.7、12~36px，
   三个参数都在 config-*.yaml 里可调（Annotation_Label_Font_*）。
2. 文字从「框体左上角向左展开」改成锚在「框体右上角向右展开」；
   右边放不下时自动右对齐到框右边缘，顶部放不下时贴框内上沿。
3. 描边宽度随字号缩放，小字不再被 3px 黑描边糊成一团。

依赖：patch-annotation-overlay.py / patch-overlay-label-index.py 已应用。

用法：
    python patch-overlay-label-font.py --dry-run
    python patch-overlay-label-font.py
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

CONSTANTS_BLOCK = '''# === patch-overlay-label-font ===
# 小目标黄框文字字号默认值；config-*.yaml 的 Annotation_Label_Font_* 可覆盖。
# 字号 = 图宽 × (框宽 / 图宽) × SCALE，再夹到 [MIN, MAX]，小框只配小字号。
OVERLAY_LABEL_FONT_SCALE = 0.7
OVERLAY_LABEL_FONT_MIN = 12
OVERLAY_LABEL_FONT_MAX = 36
# === /patch-overlay-label-font ===


'''

CONFIG_BLOCK = '''
# === patch-overlay-label-font ===
# 小目标黄框的文字字号：字号 = 图宽 × (框宽/图宽) × 该系数，再受下面最小/最大值限制。
# 框越小字号越小，避免黄字过大遮蔽图像里要看的设备。
Annotation_Label_Font_Scale: 0.7
Annotation_Label_Font_Min: 12
Annotation_Label_Font_Max: 36
# === /patch-overlay-label-font ===
'''

INIT_BLOCK = '''            self.image_max_width,
        )
        # === patch-overlay-label-font ===
        # 黄框文字字号：字号 = 图宽 × (框宽/图宽) × scale，夹到 [min, max]
        try:
            self.label_font_scale = float(
                load_yaml_scalar(
                    self.config_path, "Annotation_Label_Font_Scale", str(OVERLAY_LABEL_FONT_SCALE)
                )
            )
        except (TypeError, ValueError):
            self.label_font_scale = OVERLAY_LABEL_FONT_SCALE
        try:
            self.label_font_min = int(
                float(
                    load_yaml_scalar(
                        self.config_path, "Annotation_Label_Font_Min", str(OVERLAY_LABEL_FONT_MIN)
                    )
                )
            )
        except (TypeError, ValueError):
            self.label_font_min = OVERLAY_LABEL_FONT_MIN
        try:
            self.label_font_max = int(
                float(
                    load_yaml_scalar(
                        self.config_path, "Annotation_Label_Font_Max", str(OVERLAY_LABEL_FONT_MAX)
                    )
                )
            )
        except (TypeError, ValueError):
            self.label_font_max = OVERLAY_LABEL_FONT_MAX
        if self.label_font_scale <= 0:
            self.label_font_scale = OVERLAY_LABEL_FONT_SCALE
        if self.label_font_min < 6:
            self.label_font_min = 6
        if self.label_font_max < self.label_font_min:
            self.label_font_max = self.label_font_min
        logging.info(
            "黄框文字字号: 框宽×%.2f（%d~%d px）",
            self.label_font_scale,
            self.label_font_min,
            self.label_font_max,
        )
        # === /patch-overlay-label-font ===
'''

DRAW_BLOCK_OLD = '''        boxes = _detail_instance_boxes(record)
        if boxes:
            font_size = max(16, min(64, int(round(width / 70))))
            font = None
            for candidate in OVERLAY_FONT_CANDIDATES:
                try:
                    font = ImageFont.truetype(candidate, font_size)
                    break
                except (OSError, ValueError):
                    continue
            cjk_ready = font is not None
            if font is None:
                font = ImageFont.load_default()
            for index, item in enumerate(boxes, 1):
                bx1, by1, bx2, by2 = item["box"]
                x1 = max(0, int(round(bx1 * factor)))
                y1 = max(0, int(round(by1 * factor)))
                x2 = min(width - 1, int(round(bx2 * factor)))
                y2 = min(height - 1, int(round(by2 * factor)))
                if x2 <= x1 or y2 <= y1:
                    continue
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_SMALL_COLOR,
                               width=OVERLAY_SMALL_WIDTH)
                tag = f'{item["name"]} {item["conf"]:.3f}' if cjk_ready else f'{item["conf"]:.3f}'
                number = item.get("idx") or str(index)
                text = f"{number}:{tag}"
                text_width = draw.textlength(text, font=font)
                text_x, text_y = x2, y1 - 6
                if text_y - font_size < 0:
                    text_y = y1 + font_size
                if text_x - text_width < 2:
                    text_x = text_width + 4
                draw.text((text_x, text_y), text, font=font, fill=OVERLAY_SMALL_COLOR,
                          anchor="rs", stroke_width=3, stroke_fill=(0, 0, 0))
'''

DRAW_BLOCK_NEW = '''        boxes = _detail_instance_boxes(record)
        if boxes:
            # === patch-overlay-label-font ===
            # 字号 = 图宽 × (框宽/图宽) × 系数，再夹到 [min, max]：小框只配小字号。
            label_scale = float(label_font_scale or OVERLAY_LABEL_FONT_SCALE)
            label_min = int(label_font_min or OVERLAY_LABEL_FONT_MIN)
            label_max = int(label_font_max or OVERLAY_LABEL_FONT_MAX)
            font_pool: dict[int, tuple[Any, bool]] = {}

            def _label_font(box_width: float) -> tuple[Any, int, bool]:
                ratio = (box_width / width) if width else 0.0
                size = int(round(width * ratio * label_scale))
                size = max(label_min, min(label_max, size))
                cached = font_pool.get(size)
                if cached is not None:
                    return cached[0], size, cached[1]
                loaded = None
                for candidate in OVERLAY_FONT_CANDIDATES:
                    try:
                        loaded = ImageFont.truetype(candidate, size)
                        break
                    except (OSError, ValueError):
                        continue
                has_cjk = loaded is not None
                if loaded is None:
                    loaded = ImageFont.load_default()
                font_pool[size] = (loaded, has_cjk)
                return loaded, size, has_cjk
            # === /patch-overlay-label-font ===
            for index, item in enumerate(boxes, 1):
                bx1, by1, bx2, by2 = item["box"]
                x1 = max(0, int(round(bx1 * factor)))
                y1 = max(0, int(round(by1 * factor)))
                x2 = min(width - 1, int(round(bx2 * factor)))
                y2 = min(height - 1, int(round(by2 * factor)))
                if x2 <= x1 or y2 <= y1:
                    continue
                # 「正常」这类整图结论框不画：黄框盖满整幅画面反而挡住标注
                if (x2 - x1) * (y2 - y1) >= 0.9 * width * height:
                    continue
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_SMALL_COLOR,
                               width=OVERLAY_SMALL_WIDTH)
                # === patch-overlay-label-font ===
                font, font_size, cjk_ready = _label_font(float(x2 - x1))
                tag = f'{item["name"]} {item["conf"]:.3f}' if cjk_ready else f'{item["conf"]:.3f}'
                number = item.get("idx") or str(index)
                text = f"{number}:{tag}"
                text_width = draw.textlength(text, font=font)
                # 锚在框体右上角向右展开；右边不够时改为右对齐（向左展开）
                text_x = x2 + 4
                text_y = y1 - 2
                anchor = "lb"
                if text_x + text_width > width - 2:
                    text_x = x2 - 2
                    anchor = "rb"
                if text_y - font_size < 1:
                    # 上方空间不足 → 贴框内上沿
                    text_y = y1 + 2
                    anchor = "lt" if anchor == "lb" else "rt"
                draw.text(
                    (text_x, max(0, text_y)),
                    text,
                    font=font,
                    fill=OVERLAY_SMALL_COLOR,
                    anchor=anchor,
                    stroke_width=max(1, min(3, font_size // 12)),
                    stroke_fill=(0, 0, 0),
                )
                # === /patch-overlay-label-font ===
'''

PATCHES = [
    {
        "label": "模块级：字号默认常量",
        "expect": 1,
        "skip_if": "OVERLAY_LABEL_FONT_SCALE = ",
        "old": "def _overlay_normalize_mode(value: Any) -> str:\n",
        "new": CONSTANTS_BLOCK + "def _overlay_normalize_mode(value: Any) -> str:\n",
    },
    {
        "label": "render_overlay_image：新增字号参数",
        "expect": 1,
        "skip_if": "label_font_scale: float = 0.0",
        "old": (
            "    mode: str = \"overlay\",\n"
            "    scale: float = 1.0,\n"
            "    max_width: int = 0,\n"
            ") -> bytes:\n"
        ),
        "new": (
            "    mode: str = \"overlay\",\n"
            "    scale: float = 1.0,\n"
            "    max_width: int = 0,\n"
            "    label_font_scale: float = 0.0,\n"
            "    label_font_min: int = 0,\n"
            "    label_font_max: int = 0,\n"
            ") -> bytes:\n"
        ),
    },
    {
        "label": "render_overlay_image：按框宽算字号 + 文字挪到右上角",
        "expect": 1,
        "skip_if": "def _label_font(box_width: float)",
        "old": DRAW_BLOCK_OLD,
        "new": DRAW_BLOCK_NEW,
    },
    {
        "label": "render_overlay：把字号配置透传给画图函数",
        "expect": 1,
        "skip_if": "label_font_scale=self.label_font_scale",
        "old": (
            "        payload = render_overlay_image(\n"
            "            base,\n"
            '            None if active == "plain" else record,\n'
            "            algo_type,\n"
            "            mode=active,\n"
            "            scale=scale,\n"
            "            max_width=max_width,\n"
            "        )\n"
        ),
        "new": (
            "        payload = render_overlay_image(\n"
            "            base,\n"
            '            None if active == "plain" else record,\n'
            "            algo_type,\n"
            "            mode=active,\n"
            "            scale=scale,\n"
            "            max_width=max_width,\n"
            "            # patch-overlay-label-font\n"
            "            label_font_scale=self.label_font_scale,\n"
            "            label_font_min=self.label_font_min,\n"
            "            label_font_max=self.label_font_max,\n"
            "        )\n"
        ),
    },
    {
        "label": "ReviewSession：读取字号配置",
        "expect": 1,
        "skip_if": "self.label_font_scale = float(",
        "old": (
            "            self.image_max_width,\n"
            "        )\n"
            "        # === /patch-overlay-image-mode ===\n"
        ),
        "new": INIT_BLOCK + "        # === /patch-overlay-image-mode ===\n",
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
    parser = argparse.ArgumentParser(description="黄框文字字号按框宽自适应 + 右上角对齐")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, _, _ = read_raw(INTERACTIVE)
    if "def render_overlay_image" not in text or "OVERLAY_SMALL_COLOR" not in text:
        print("[ERROR] 请先应用 patch-annotation-overlay.py")
        return 1

    errors = 0
    pending: list[tuple[Path, str, bool, bool]] = []
    errors += apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)

    config_patch = [
        {
            "label": "config: Annotation_Label_Font_* 段",
            "expect": 1,
            "skip_if": "Annotation_Label_Font_Scale:",
            "old": "# === patch-calib-box-color ===\n",
            "new": CONFIG_BLOCK + "\n# === patch-calib-box-color ===\n",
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
