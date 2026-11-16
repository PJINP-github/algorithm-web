#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extract_funcs.py —— 提取 interactive_mode.py 中两个目标函数的完整源码"""
import re
from pathlib import Path

FILE = Path(r"C:\code\AlgorithmWeb\model\Offline_Package_Organization-tag-0.0.12+python\interactive_mode.py")
TEXT = FILE.read_text(encoding="utf-8")
LINES = TEXT.splitlines()


def find_function_span(name: str):
    pat = re.compile(rf"^([ \t]*)def {re.escape(name)}\b")
    for i, ln in enumerate(LINES):
        m = pat.match(ln)
        if not m:
            continue
        base = len(m.group(1).expandtabs(4))
        j = i + 1
        while j < len(LINES):
            s = LINES[j]
            if s.strip() == "":
                j += 1
                continue
            cur = len(s.expandtabs(4)) - len(s.expandtabs(4).lstrip())
            if cur <= base:
                break
            j += 1
        return i, j
    return None


for name in ("_zip_unmarked_error_orig_images", "_write_mode2_workbook"):
    span = find_function_span(name)
    print(f"\n{'=' * 78}\n===== {name} =====\n{'=' * 78}")
    if span is None:
        print("  [未找到该函数]")
        continue
    start, end = span
    print(f"  # 行 {start + 1} ~ {end}，共 {end - start} 行")
    for i in range(start, end):
        print(f"{i + 1:5d}: {LINES[i]}")