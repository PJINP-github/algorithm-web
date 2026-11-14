#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py
修复导出压缩包时，异常点位图片丢失、未正确覆盖及下载链接失效的问题。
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
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

INTERACTIVE_PATCHES: list[tuple[str, str, str]] = [
    # 1) 修复文件名超链接特殊字符
    (
        "清理 selected_filename_for_item 中的 # 等特殊字符",
        """def selected_filename_for_item(item: dict[str, Any], original_name: str) -> str:
    suffix = Path(original_name).suffix.lower() or ".jpg"
    recognition = str(item.get("recognition") or "").strip()
    point_name = str(item.get("pointName") or "").strip()
    point_code = str(item.get("pointCode") or "").strip()
    fallback = Path(original_name).stem
    parts = [part for part in (recognition, point_name or point_code) if part]
    stem = sanitize_stem("-".join(parts), fallback)
    return f"{stem}{suffix}"
""",
        """def selected_filename_for_item(item: dict[str, Any], original_name: str) -> str:
    suffix = Path(original_name).suffix.lower() or ".jpg"
    recognition = str(item.get("recognition") or "").strip()
    point_name = str(item.get("pointName") or "").strip()
    point_code = str(item.get("pointCode") or "").strip()
    fallback = Path(original_name).stem
    parts = [part for part in (recognition, point_name or point_code) if part]
    stem = sanitize_stem("-".join(parts), fallback)
    # 去除对 Excel/WPS 超链接有影响的特殊字符
    stem = stem.replace("#", "").replace("%", "").replace("&", "").replace("?", "")
    return f"{stem}{suffix}"
""",
    ),
    # 2) 强制保留带有异常状态的图片（即使 save_problem_images=n）
    (
        "修改 prepare_accuracy_for_export 保留带有异常状态的图片",
        """        if not save_problem_images:
            images = stat.get("imagesData")
            if not isinstance(images, list):
                raise ValueError(f"imagesData 不是数组: {stat.get('algoType', '')}")
            stat["imagesData"] = [
                item
                for item in images
                if status_value(item.get("auditStatus")) in (1, 2)
            ]
        
        # 清理异常状态标记字段
        for item in stat.get("imagesData", []):
            if isinstance(item, dict):
                item.pop("abnormal_type", None)
""",
        """        if not save_problem_images:
            images = stat.get("imagesData")
            if not isinstance(images, list):
                raise ValueError(f"imagesData 不是数组: {stat.get('algoType', '')}")
            stat["imagesData"] = [
                item
                for item in images
                if status_value(item.get("auditStatus")) in (1, 2) or item.get("abnormal_type")
            ]
        
        # 清理异常状态标记字段
        for item in stat.get("imagesData", []):
            if isinstance(item, dict):
                item.pop("abnormal_type", None)
""",
    ),
    # 3) 为打包函数增加 detail_records 参数
    (
        "export_reviewed_package 增加 detail_records 参数",
        """    metadata: dict[str, str] | None = None,
) -> Path:
    timestamp = datetime.now().replace(microsecond=0)
""",
        """    metadata: dict[str, str] | None = None,
    detail_records: dict[str, dict[str, Any]] | None = None,
) -> Path:
    timestamp = datetime.now().replace(microsecond=0)
""",
    ),
    # 4) 在写入压缩包前，用 OpenCV 渲染带标定框的图片（直接覆盖内存目录中的图）
    (
        "在 export_reviewed_package 中渲染并覆盖偏移图片",
        """    image_tree = image_root / "image"
    validate_reviewed_package(exported_accuracy, image_tree)
""",
        """    image_tree = image_root / "image"
    # === patch-render-offset-cover ===
    if detail_records:
        import cv2
        import numpy as np
        from PIL import Image
        for stat in exported_accuracy.get("data", {}).get("statistic", []):
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData", []):
                if isinstance(item, dict) and item.get("abnormal_type") == "偏移":
                    image_name = str(item.get("imageName") or "").strip()
                    if not image_name:
                        continue
                    target_img = image_tree / algo_type / image_name
                    if not target_img.is_file():
                        continue
                    
                    record = None
                    key = f"{algo_type}|{image_name}"
                    if key in detail_records:
                        record = detail_records[key]
                    else:
                        for k, v in detail_records.items():
                            if isinstance(v, dict) and v.get("algo_type") == algo_type and Path(str(v.get("image_url"))).name == image_name:
                                record = v
                                break
                    if record:
                        pts = _detail_raw_points(record, algo_type)
                        if pts:
                            try:
                                pil_img = Image.open(target_img).convert('RGB')
                                cv_img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                                polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
                                cv2.polylines(cv_img, [polygon], isClosed=True, color=(255, 150, 200), thickness=2)
                                is_success, im_buf_arr = cv2.imencode(target_img.suffix, cv_img)
                                if is_success:
                                    im_buf_arr.tofile(str(target_img))
                            except Exception as exc:
                                logging.warning("覆盖偏移图片失败: %s (%s)", target_img, exc)
    # === /patch-render-offset-cover ===
    
    validate_reviewed_package(exported_accuracy, image_tree)
""",
    ),
    # 5) 在调用时传入 detail_records
    (
        "ReviewSession.export 传入 detail_records",
        """            self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
                metadata=dict(self.metadata),
            )
""",
        """            self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
                metadata=dict(self.metadata),
                detail_records=self.detail_records,
            )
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
    parser = argparse.ArgumentParser(description="修复导出包异常图片丢失与覆盖")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()
    print(f"[ROOT] {ROOT}")
    print(f"[MODE] {'dry-run' if args.dry_run else 'execute'}")
    
    applied, skipped, errors = apply_patches(INTERACTIVE, INTERACTIVE_PATCHES, args.dry_run)
    
    if errors > 0:
        print(f"[ERROR] 共 {errors} 个补丁失败，未写入任何文件")
        return 1
    if args.dry_run:
        print("[DRY-DONE] 所有 old 匹配通过")
    else:
        if applied > 0:
            print(f"[BACKUP] {BACKUP_DIR}")
            print("[DONE] 补丁已写入")
        else:
            print("[DONE] 无需变更")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())