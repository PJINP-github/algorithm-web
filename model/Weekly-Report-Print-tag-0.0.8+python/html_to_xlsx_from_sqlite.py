#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""html_to_xlsx_from_sqlite.py

从 weekly_sites.sqlite3 的 station_accuracy(kind='result2') 直接生成
upload-2.xlsx（b 模式），完全复用 html_to_xlsx-abnm.py 里的
remove_empty_sites_for_mode_b / sort_data_for_mode_b / create_excel /
load_config 等函数，不改动原文件。

用法：
    python html_to_xlsx_from_sqlite.py --db <weekly_sites.sqlite3> \
        --out <upload.xlsx> [--mode b]
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ABNM_PATH = HERE / "date_review" / "html_to_xlsx-abnm.py"

# 与 html_to_xlsx-abnm.py 的 FILTER_FIELDS 保持一致，顺序不能变
FILTER_FIELDS = [
    "站点",
    "算法小类",
    "任务日期",
    "准确率",
    "审核后准确率",
    "点位数量",
    "准确数量",
    "审核后准确数量",
    "拍照模糊数量",
    "审核后拍照模糊数量",
]


def load_abnm_module():
    if not ABNM_PATH.is_file():
        raise FileNotFoundError(f"未找到 {ABNM_PATH}")
    spec = importlib.util.spec_from_file_location("_abnm_module", str(ABNM_PATH))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {ABNM_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)   # 因为 __name__ != "__main__"，不会执行它自己的 main()
    return module


def _task_date_sort_key(value):
    """task_date 排序键。返回 (kind, a, b, c)，kind 越小越新：
    0 = YYYY-MM-DD；1 = M-D；2 = 空/无效。"""
    if value is None:
        return (2, 0, 0, 0)
    s = str(value).strip()
    if s in ("", "-", "--"):
        return (2, 0, 0, 0)
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{1,2})-(\d{1,2})$", s)
    if m:
        return (1, 0, int(m.group(1)), int(m.group(2)))
    return (2, 0, 0, 0)


def _clean_path(path):
    """剥离 Windows 长路径前缀 \\?\，还原成普通路径。"""
    s = str(path)
    if s.startswith("\\\\?\\"):
        s = s[4:]
    elif s.startswith("\\\\?"):
        s = s[4:]
    return Path(s)


def load_sqlite_rows(db_path, kind: str = "result2", composite_fn=None):
    db_path = _clean_path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    try:
        conn = sqlite3.connect(str(db_path))
    except sqlite3.OperationalError as exc:
        raise sqlite3.OperationalError(
            f"打开数据库失败: {db_path} ({exc})"
        ) from exc
    try:
        cur = conn.execute(
            """
            SELECT station, project_name, algorithm_class, task_date,
                   accuracy, audited_accuracy,
                   point_count, accurate_count, audited_accurate_count,
                   blur_count, audited_blur_count
              FROM station_accuracy
             WHERE kind = ?
             ORDER BY station_id, algorithm_class, id
            """,
            (kind,),
        )
        raw_rows = []
        for raw in cur.fetchall():
            station_raw = raw[0]
            project_raw = raw[1]
            station = "-" if station_raw is None else str(station_raw)
            project = "" if project_raw is None else str(project_raw)
            if composite_fn is not None:
                station = composite_fn(station, project)
            rest = ["-" if v is None else str(v) for v in raw[2:]]
            raw_rows.append([station] + rest)
        # 按 (站点, 算法小类) 去重，只保留 task_date 最新的一条。
        # 原 SQL 表主键是 (kind, station_id, algorithm_class, task_date)，
        # 同一站点同一算法小类存在多个历史任务日期时会有多行；
        # html_to_xlsx-abnm.py 从 page.html 只抓到最新一行，
        # 这里做等价处理，避免 upload-2.xlsx 里出现重复算法小类。
        dedup = {}
        dup_count = 0
        for row in raw_rows:
            if len(row) < 3:
                continue
            key = (row[0], row[1])  # (站点, 算法小类)
            cur_row = dedup.get(key)
            if cur_row is None:
                dedup[key] = row
            else:
                dup_count += 1
                if _task_date_sort_key(row[2]) > _task_date_sort_key(cur_row[2]):
                    dedup[key] = row
        if dup_count:
            print("[INFO] 站点+算法小类去重：丢弃 %d 条历史任务日期" % dup_count)
        data = [list(FILTER_FIELDS)]
        data.extend(dedup.values())
        return data
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--mode", default="b")
    args = parser.parse_args()

    db_path = Path(args.db).resolve()
    out_path = Path(args.out).resolve()
    if not db_path.is_file():
        print(f"[ERROR] SQLite 不存在: {db_path}", file=sys.stderr)
        return 2

    abnm = load_abnm_module()
    abnm.CURRENT_CONFIG = abnm.load_config()
    abnm.BASE_OUTPUT_NAME = str(out_path)

    data = load_sqlite_rows(db_path, "result2", composite_fn=abnm.composite_site_key)
    if len(data) <= 1:
        print("[ERROR] SQLite 中无 kind=result2 数据", file=sys.stderr)
        return 1

    if args.mode == "b":
        data = abnm.remove_empty_sites_for_mode_b(data)
        if len(data) <= 1:
            print("[WARN] SQLite 数据全部无有效字段")
            return 0
        data = abnm.sort_data_for_mode_b(data, abnm.CURRENT_CONFIG)

    abnm.create_excel(data, out_path, args.mode, abnm.CURRENT_CONFIG)
    print(f"[OK] 输出: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
