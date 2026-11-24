#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-label-index.py

标注页三框渲染的补充改动（仅对含 detail_*.zip 的离线包生效）：

1. 小识别框标签加序号，便于和平台 result_items 的「第 N 个目标」对照：
      1:压板合 0.896
      2:压板分 0.920
   序号按日志槽位顺序从 1 开始，与 result_kv 的过滤后编号一致。

2. 该点位在 detail.json 里查不到记录时，底图回退到平台已渲染图（image/），
   避免出现「干净原图、一个框都没有」的突兀退化；
   有记录时仍用 orig_images 原图作底图，避免平台框与自绘框叠两层。

3. 前端主图加 onerror 兜底：三框图请求失败时回退到平台渲染图，
   避免标注页出现一张空白的主图（无图就无法标注）。

用法：
    python patch-overlay-label-index.py --dry-run   # 只校验锚点
    python patch-overlay-label-index.py             # 写入并备份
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
        "label": "小框循环带序号",
        "expect": 1,
        "old": "            for item in boxes:\n",
        "new": "            for index, item in enumerate(boxes, 1):\n",
    },
    {
        "label": "小框标签 N:状态 置信度",
        "expect": 1,
        "old": (
            '                text = f\'{item["name"]} {item["conf"]:.3f}\' '
            'if cjk_ready else f\'{item["conf"]:.3f}\'\n'
        ),
        "new": (
            '                tag = f\'{item["name"]} {item["conf"]:.3f}\' '
            'if cjk_ready else f\'{item["conf"]:.3f}\'\n'
            '                text = f"{index}:{tag}"\n'
        ),
    },
    {
        "label": "无 detail 记录时回退平台渲染图",
        "expect": 1,
        "sentinel": "        if record is not None and self.detail_root is not None:",
        "old": (
            "        base: Path | None = None\n"
            "        if self.detail_root is not None:\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            candidate = self.image_tree / algo_type / image_name\n"
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        payload = render_overlay_image(base, record, algo_type)\n"
        ),
        "new": (
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        base: Path | None = None\n"
            "        if record is not None and self.detail_root is not None:\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            candidate = self.image_tree / algo_type / image_name\n"
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        payload = render_overlay_image(base, record, algo_type)\n"
        ),
    },
    {
        "label": "主图 onerror 回退平台渲染图",
        "expect": 1,
        "sentinel": "      image.onerror = () => {",
        "old": (
            "      // === /patch-annotation-overlay ===\n"
            "      // 同一张图重复 render（标注后刷新状态等）不再重设 src：\n"
            "      // 否则浏览器会取消上一个还没下载完的请求，服务端写 socket 时报 WinError 10053。\n"
            "      if (image.dataset.baseSrc !== baseSrc) {\n"
        ),
        "new": (
            "      // === patch-annotation-overlay ===\n"
            "      // 三框图取图失败（缓存缺图 / 包内无原图）时回退平台渲染图，\n"
            "      // 否则标注页会出现一张空白主图，用户无法继续标注。\n"
            "      image.onerror = () => {\n"
            '        const current = image.dataset.baseSrc || "";\n'
            '        if (current.indexOf("/api/overlay_image/") === 0) {\n'
            "          const fallback = `/image/${encodeURIComponent(category.algoType)}/"
            "${encodeURIComponent(item.imageName)}`;\n"
            "          image.dataset.baseSrc = fallback;\n"
            "          image.src = `${fallback}?t=${Date.now()}`;\n"
            "        }\n"
            "      };\n"
            "      // === /patch-annotation-overlay ===\n"
            "      // 同一张图重复 render（标注后刷新状态等）不再重设 src：\n"
            "      // 否则浏览器会取消上一个还没下载完的请求，服务端写 socket 时报 WinError 10053。\n"
            "      if (image.dataset.baseSrc !== baseSrc) {\n"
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
    parser = argparse.ArgumentParser(description="标注页小框序号补丁")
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
