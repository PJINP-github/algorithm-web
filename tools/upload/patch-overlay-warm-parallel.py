#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-warm-parallel.py

default 模式要把底图放大到 1.5 倍再画框，单线程预渲染 224 张约 17s，
点位多的包会等更久（进标注页前必须全部渲染完）。

本补丁把 `_warm_overlay_cache` 的串行循环改成 4 线程（PIL 的 resize/JPEG 编码
都会释放 GIL），耗时约降到 1/3；缓存读写已有 overlay_lock 保护，
overlay_done 计数也放进锁里，前端进度条不会倒退。

依赖：patch-overlay-image-mode.py 已应用。

用法：
    python patch-overlay-warm-parallel.py --dry-run
    python patch-overlay-warm-parallel.py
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
        "label": "预热改多线程（4 并发）",
        "expect": 1,
        "skip_if": "ThreadPoolExecutor(max_workers=workers)",
        "old": (
            '        logging.info("识别框预渲染开始: %d 张", self.overlay_total)\n'
            "        for algo_type, image_name in targets:\n"
            "            self.render_overlay(algo_type, image_name)\n"
            "            self.overlay_done += 1\n"
        ),
        "new": (
            '        logging.info("识别框预渲染开始: %d 张", self.overlay_total)\n'
            "        # patch-overlay-warm-parallel: default 模式要放大底图，串行太慢，\n"
            "        # PIL 的 resize/JPEG 编码会释放 GIL，多线程能明显压缩等待时间。\n"
            "        workers = min(4, max(1, (os.cpu_count() or 1)))\n"
            "        if workers <= 1 or len(targets) <= 1:\n"
            "            for algo_type, image_name in targets:\n"
            "                self.render_overlay(algo_type, image_name)\n"
            "                self.overlay_done += 1\n"
            "        else:\n"
            "            from concurrent.futures import ThreadPoolExecutor\n"
            "\n"
            "            def _warm_one(target: tuple[str, str]) -> None:\n"
            "                self.render_overlay(target[0], target[1])\n"
            "                with self.overlay_lock:\n"
            "                    self.overlay_done += 1\n"
            "\n"
            "            with ThreadPoolExecutor(max_workers=workers) as pool:\n"
            "                list(pool.map(_warm_one, targets))\n"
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
    parser = argparse.ArgumentParser(description="识别框预渲染并行化")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    if "def _warm_overlay_cache" not in text:
        print("[ERROR] 请先应用 patch-annotation-overlay.py")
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
