#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py
修复工作量记录文件图片丢失，改用隐藏临时目录并自动清理。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

def find_root(start: Path) -> Path:
    current = start.resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "Cargo.toml").is_file() and (candidate / "model").is_dir():
            return candidate
    raise RuntimeError(f"未找到项目根（需含 Cargo.toml 和 model/）: {start}")

ROOT = find_root(Path(__file__).resolve().parent)
MODEL_DIR = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
INTERACTIVE = MODEL_DIR / "interactive_mode.py"
WORKLOAD_RECORD = MODEL_DIR / "workload_record.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

INTERACTIVE_PATCHES: list[tuple[str, str, str]] = [
    (
        "修改 backup_dir 为隐藏目录 .workload_images",
        """        self.backup_dir = temp_root / "review_checklist_images"
""",
        """        # 改为存放在输出目录的隐藏文件夹，供后续 workload_record 使用，用完即删
        self.backup_dir = self.output_root / ".workload_images"
""",
    ),
]

WORKLOAD_PATCHES: list[tuple[str, str, str]] = [
    (
        "在 workload_record.py 运行结束后清理隐藏目录",
        """    wb.save(record_file)
    logging.info("记录已保存: %s（sheet=%s）", record_file, week_key)
    return 0
""",
        """    wb.save(record_file)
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
""",
    ),
]

def read_raw(path: Path) -> tuple[str, bool, bool]:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), has_bom, has_crlf

def write_raw(path: Path, text: str, has_bom: bool, has_crlf: bool) -> None:
    if has_crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)

def backup(path: Path) -> None:
    if not path.is_file():
        return
    target = BACKUP_DIR / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)

def apply_patches(path: Path, patches: list[tuple[str, str, str]], dry_run: bool) -> tuple[int, int, int]:
    if not path.is_file():
        print(f"[ERROR] 目标文件不存在: {path}")
        return 0, 0, 1
    text, has_bom, has_crlf = read_raw(path)
    applied = 0
    skipped = 0
    errors = 0
    for label, old, new in patches:
        old_n = old.replace("\r\n", "\n")
        new_n = new.replace("\r\n", "\n")
        if new_n in text:
            print(f"[SKIP] {path.name} :: {label} (已存在)")
            skipped += 1
            continue
        count = text.count(old_n)
        if count != 1:
            print(f"[ERROR] {path.name} :: {label} (old 命中 {count} 次，应为 1 次)")
            errors += 1
            continue
        text = text.replace(old_n, new_n, 1)
        print(f"[OK]   {path.name} :: {label}")
        applied += 1
    if errors > 0:
        print(f"[ERROR] {path.name} 有 {errors} 个补丁失败，整文件未写入")
        return applied, skipped, errors
    if applied == 0:
        print(f"[NOOP] {path.name} 无变更")
        return 0, skipped, 0
    if dry_run:
        print(f"[DRY]  {path.name} 未写入（dry-run）")
        return applied, skipped, 0
    backup(path)
    write_raw(path, text, has_bom, has_crlf)
    return applied, skipped, 0

def main() -> int:
    parser = argparse.ArgumentParser(description="修复工作量图片记录及清理")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()
    print(f"[ROOT] {ROOT}")
    print(f"[MODE] {'dry-run' if args.dry_run else 'execute'}")
    
    targets = [
        (INTERACTIVE, INTERACTIVE_PATCHES),
        (WORKLOAD_RECORD, WORKLOAD_PATCHES),
    ]
    
    total_errors = 0
    for path, patches in targets:
        applied, skipped, errors = apply_patches(path, patches, args.dry_run)
        total_errors += errors
        print(f"[STAT] {path.name}: applied={applied} skipped={skipped} errors={errors}")
        
    if total_errors > 0:
        print(f"[ERROR] 共 {total_errors} 个补丁失败，未写入任何文件")
        return 1
    if args.dry_run:
        print("[DRY-DONE] 所有 old 匹配通过")
    else:
        if total_errors == 0:
            print(f"[BACKUP] {BACKUP_DIR}")
            print("[DONE] 补丁已写入")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())