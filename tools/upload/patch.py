#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py
- 修复 mode2 的 WPS 行高异常（原图/结果图缩到 160x120，去掉显示尺寸覆盖）
- 修复 _zip_unmarked_error_orig_images 的 orig_images 路径兼容
- 函数级替换 + 行尾空白宽松匹配，避免同代码块重复命中
"""
from __future__ import annotations

import argparse
import bisect
import re
import shutil
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    cur = start.resolve()
    for c in [cur, *cur.parents]:
        if (c / "Cargo.toml").is_file() and (c / "model").is_dir():
            return c
    raise RuntimeError(f"未找到项目根: {start}")


ROOT = find_root(Path(__file__).resolve().parent)
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"


PATCHES = [
    {
        "label": "_zip_unmarked_error_orig_images 图片路径兼容",
        "func": "_zip_unmarked_error_orig_images",
        "expect": 1,
        "old": """                    src = orig_root / algo_type / image_name
                    if not src.is_file():
                        logging.warning("导出辅助原图缺失: %s", src)
                        continue
""",
        "new": """                    src = orig_root / algo_type / image_name
                    if not src.is_file():
                        src_flat = orig_root / image_name
                        if src_flat.is_file():
                            src = src_flat
                        else:
                            matches = list(orig_root.rglob(image_name))
                            if matches:
                                src = matches[0]
                            else:
                                logging.warning("导出辅助原图缺失: %s", src)
                                continue
""",
    },
    {
        "label": "_write_mode2_workbook 原图缩到 160x120",
        "func": "_write_mode2_workbook",
        "expect": 1,
        "old": """                        pil_out = PILImage.fromarray(cv_img_rgb)
                        pil_out.thumbnail((500, 500))
                        
                        img_stream = io.BytesIO()
                        pil_out.save(img_stream, format="JPEG", quality=75)
                        img_stream.seek(0)
                        
                        img_obj = ExcelImage(img_stream)
                        img_obj.width = img_w
                        img_obj.height = img_h
                        sheet.add_image(img_obj, f"G{r}")
""",
        "new": """                        pil_out = PILImage.fromarray(cv_img_rgb)
                        pil_out.thumbnail((160, 120))
                        
                        img_stream = io.BytesIO()
                        pil_out.save(img_stream, format="JPEG", quality=75)
                        img_stream.seek(0)
                        
                        img_obj = ExcelImage(img_stream)
                        sheet.add_image(img_obj, f"G{r}")
""",
    },
    {
        "label": "_write_mode2_workbook 结果图缩到 160x120",
        "func": "_write_mode2_workbook",
        "expect": 1,
        "old": """                    import io
                    pil_out = PILImage.open(res_src).convert("RGB")
                    pil_out.thumbnail((500, 500))
                    
                    img_stream = io.BytesIO()
                    pil_out.save(img_stream, format="JPEG", quality=75)
                    img_stream.seek(0)
                    
                    img_obj = ExcelImage(img_stream)
                    img_obj.width = img_w
                    img_obj.height = img_h
                    sheet.add_image(img_obj, f"H{r}")
""",
        "new": """                    import io
                    pil_out = PILImage.open(res_src).convert("RGB")
                    pil_out.thumbnail((160, 120))
                    
                    img_stream = io.BytesIO()
                    pil_out.save(img_stream, format="JPEG", quality=75)
                    img_stream.seek(0)
                    
                    img_obj = ExcelImage(img_stream)
                    sheet.add_image(img_obj, f"H{r}")
""",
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
    for i, ch in enumerate(text):
        if ch == "\n":
            offsets.append(i + 1)
    return offsets


def find_matches(text: str, old: str) -> list[tuple[int, int]]:
    """行级宽松匹配（忽略每行尾随空白），返回字符偏移区间。"""
    text_lines = text.split("\n")
    old_lines = old.rstrip("\n").split("\n")
    n = len(old_lines)
    if n == 0:
        return []
    norm_old = [ln.rstrip() for ln in old_lines]
    offsets = _line_offsets(text)
    results = []
    for i in range(len(text_lines) - n + 1):
        if [text_lines[i + k].rstrip() for k in range(n)] == norm_old:
            start = offsets[i]
            end = offsets[i + n] if i + n < len(offsets) else len(text)
            results.append((start, end))
    return results


def find_function_span(text: str, name: str) -> tuple[int, int] | None:
    lines = text.split("\n")
    offsets = _line_offsets(text)
    pat = re.compile(rf"^([ \t]*)def {re.escape(name)}\b")
    for i, ln in enumerate(lines):
        m = pat.match(ln)
        if not m:
            continue
        base = len(m.group(1).expandtabs(4))
        j = i + 1
        while j < len(lines):
            s = lines[j]
            if s.strip() == "":
                j += 1
                continue
            cur = len(s.expandtabs(4)) - len(s.expandtabs(4).lstrip())
            if cur <= base:
                break
            j += 1
        start = offsets[i]
        end = offsets[j] if j < len(offsets) else len(text)
        return start, end
    return None


def replace_once(text: str, old: str, new: str, expect: int, func: str | None):
    if func:
        span = find_function_span(text, func)
        if not span:
            return text, "func_missing"
        fs, fe = span
        body = text[fs:fe]
    else:
        fs, fe = 0, len(text)
        body = text

    if find_matches(body, new):
        return text, "already"

    matches = find_matches(body, old)
    if not matches:
        return text, "not_found"
    if len(matches) != expect:
        return text, f"count={len(matches)} (expect {expect})"

    for s, e in reversed(matches):
        body = body[:s] + new + body[e:]
    return text[:fs] + body + text[fe:], "ok"


def main() -> int:
    ap = argparse.ArgumentParser(description="修复 mode2 行高与 orig_images 路径")
    ap.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    ap.add_argument("--dump", metavar="FUNC", help="打印指定函数源码")
    ap.add_argument("--grep", metavar="KEYWORD", help="打印关键词所在行及上下文")
    args = ap.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")

    if args.dump:
        text, _, _ = read_raw(INTERACTIVE)
        span = find_function_span(text, args.dump)
        if not span:
            print(f"[{args.dump}] 未找到")
            return 1
        s, e = span
        offsets = _line_offsets(text)
        start_line = bisect.bisect_right(offsets, s) - 1
        end_line = bisect.bisect_right(offsets, e) - 1
        lines = text.split("\n")
        for i in range(start_line, min(end_line, len(lines))):
            print(f"{i+1:5d}: {lines[i]}")
        return 0

    if args.grep:
        text, _, _ = read_raw(INTERACTIVE)
        lines = text.split("\n")
        hits = [i for i, ln in enumerate(lines) if args.grep in ln]
        print(f"=== {args.grep!r}: {len(hits)} 处 ===")
        for h in hits:
            print(f"--- 行 {h+1} ---")
            for i in range(max(0, h-5), min(len(lines), h+6)):
                mark = ">>" if i == h else "  "
                print(f"{mark}{i+1:5d}: {lines[i]}")
        return 0

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    applied = skipped = errors = 0
    for p in PATCHES:
        new_text, status = replace_once(text, p["old"], p["new"], p["expect"], p.get("func"))
        if status == "ok":
            text = new_text
            print(f"[OK]   {p['label']}")
            applied += 1
        elif status == "already":
            print(f"[SKIP] {p['label']}（已应用）")
            skipped += 1
        else:
            print(f"[ERROR] {p['label']}（{status}）")
            errors += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁失败，未写入")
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