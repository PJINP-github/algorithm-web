#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-replace-image-v12.py

终极修复脚本（V12）：使用精确的字符串截取，彻底修复 V9/V11 导致的多余括号和语法错误。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    while True:
        if (current / "Cargo.toml").is_file() and (current / "model").is_dir():
            return current
        if current.parent == current:
            raise RuntimeError(f"未找到项目根（Cargo.toml + model/）: {start}")
        current = current.parent


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    return raw.decode("utf-8")


def write_text(path: Path, text: str, use_bom: bool) -> None:
    data = text.encode("utf-8")
    if use_bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def has_bom(path: Path) -> bool:
    try:
        return path.read_bytes().startswith(b"\xef\xbb\xbf")
    except OSError:
        return False


def backup(root: Path, path: Path, backup_root: Path) -> Path:
    target = backup_root / path.relative_to(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="修复损坏的导出逻辑（V12）")
    parser.add_argument("--root", default="", help="项目根目录（默认自动查找）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    start = Path(args.root) if args.root else Path(__file__).resolve()
    root = find_root(start)
    print(f"[ROOT] {root}")

    target = (
        root
        / "model"
        / "Offline_Package_Organization-tag-0.0.12+python"
        / "interactive_mode.py"
    )
    if not target.is_file():
        print(f"[ERROR] 目标文件不存在: {target}", file=sys.stderr)
        return 1

    if not args.dry_run:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_root = root / "tools" / "upload" / f".backup-replace-image-v12-{stamp}"
        print(f"[BACKUP] {backup(root, target, backup_root)}")

    raw = read_text(target)
    use_bom = has_bom(target)
    modified = False

    # 1. 修复 self.exported = export_reviewed_package(...) 调用处
    start_marker = "self.exported = export_reviewed_package("
    end_marker = "workbook_path = self._write_problem_images_workbook()"
    
    start_idx = raw.find(start_marker)
    end_idx = raw.find(end_marker, start_idx)

    if start_idx != -1 and end_idx != -1:
        # 找到这两者之间的内容，整体替换掉
        new_block = """self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
            )
            
            """
        # 保留 end_marker 前面的缩进，我们直接重新拼接
        raw = raw[:start_idx] + new_block + raw[end_idx:]
        print("[OK] 修复 self.exported = export_reviewed_package(...) 的括号与缩进")
        modified = True

    # 2. 清理函数内部残留的错误逻辑（未定义的变量 source_image_tree 等）
    tree_bad_marker = "    image_tree = image_root / \"image\"\n    if source_image_tree"
    tree_good_code = """    image_tree = image_root / "image"
    validate_reviewed_package(exported_accuracy, image_tree)"""
    
    tree_start_idx = raw.find(tree_bad_marker)
    if tree_start_idx != -1:
        # 找到 validate_reviewed_package 的位置
        tree_end_marker = "validate_reviewed_package(exported_accuracy, image_tree)"
        tree_end_idx = raw.find(tree_end_marker, tree_start_idx)
        if tree_end_idx != -1:
            # 替换掉这一段
            raw = raw[:tree_start_idx] + tree_good_code + raw[tree_end_idx + len(tree_end_marker):]
            print("[OK] 清理 image_tree 处残留的错误判断逻辑")
            modified = True

    if args.dry_run:
        print(f"[DRY-RUN] 将修改 {target}")
        return 0

    if modified:
        write_text(target, raw, use_bom)
        print(f"[WRITE] {target}")
        print("\n[DONE] 修复完成！请重启服务测试导出。")
    else:
        print("\n[INFO] 未发现需要修改的内容，或者已经是正确的了。")

    return 0


if __name__ == "__main__":
    sys.exit(main())