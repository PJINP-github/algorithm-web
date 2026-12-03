#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 tools/json/accuracy.json 或 accuracy-<数字>.json 导入标注数据到 todo.db。

表结构（参照 model/.../annotation_db.py）：
  station_index(station_sn TEXT PRIMARY KEY)
  "<station_sn>"(id, point_code UNIQUE, recognition, audit_status, updated_at)

冲突策略：同 point_code 时 updated_at 较新的覆盖较旧的。

用法：
    python tools/import_accuracy.py                 # 正式导入
    python tools/import_accuracy.py --dry-run       # 只统计不写库
    python tools/import_accuracy.py --all-status    # 连 auditStatus=0 也写入
    python tools/import_accuracy.py --db path.db    # 指定数据库
    python tools/import_accuracy.py --dir path      # 指定 json 目录
"""
import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


INDEX_TABLE = "station_index"
LEGACY_TABLE = "annotations"
VALID_AUDIT_STATUSES = (1, 2, 3)
STATION_COLUMNS = {"id", "point_code", "recognition", "audit_status", "updated_at"}
RESERVED_TABLES = {
    INDEX_TABLE.casefold(),
    LEGACY_TABLE.casefold(),
    "sqlite_sequence",
    "todos",
    "users",
    "authorization_codes",
}

ACCURACY_FILENAME_RE = re.compile(r"^accuracy(?:-\d+)?\.json$", re.IGNORECASE)


# ---------- 时间解析 ----------
def parse_accuracy_time(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).replace(tzinfo=None).isoformat(
            timespec="seconds"
        )
    except ValueError:
        pass
    for pattern in ("%Y%m%d%H%M%S", "%Y%m%d"):
        try:
            return datetime.strptime(text, pattern).isoformat(timespec="seconds")
        except ValueError:
            continue
    if text.isdigit():
        numeric = int(text)
        if numeric > 10_000_000_000:
            numeric /= 1000
        try:
            return datetime.fromtimestamp(numeric).isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return None
    return None


def find_metadata_value(node, target_key):
    target = target_key.casefold()

    def walk(n):
        if isinstance(n, dict):
            for key, child in n.items():
                if str(key).casefold() == target and child is not None:
                    text = str(child).strip()
                    if text:
                        return text
                found = walk(child)
                if found:
                    return found
        elif isinstance(n, list):
            for child in n:
                found = walk(child)
                if found:
                    return found
        return ""

    return walk(node)


def accuracy_updated_at(accuracy, json_path):
    for key in (
        "taskRunTime",
        "taskRuntime",
        "updatedAt",
        "updateTime",
        "runTime",
        "statisticDate",
    ):
        ts = parse_accuracy_time(find_metadata_value(accuracy, key))
        if ts:
            return ts
    fallback = datetime.fromtimestamp(json_path.stat().st_mtime).isoformat(
        timespec="seconds"
    )
    print(f"  [WARN] {json_path.name} 未找到审核时间，用文件修改时间：{fallback}")
    return fallback


# ---------- JSON 解析 ----------
def iter_accuracy_items(accuracy, include_unmarked=False):
    """产出 (station_sn, point_code, recognition, audit_status)。"""
    station_sn = find_metadata_value(accuracy, "stationSN")
    if not station_sn:
        return
    statistics = accuracy.get("data", {}).get("statistic")
    if not isinstance(statistics, list):
        return
    for stat in statistics:
        if not isinstance(stat, dict):
            continue
        for item in stat.get("imagesData") or []:
            if not isinstance(item, dict):
                continue
            try:
                audit_status = int(item.get("auditStatus", 0))
            except (TypeError, ValueError):
                audit_status = 0
            if audit_status not in (0, 1, 2, 3):
                audit_status = 0
            if not include_unmarked and audit_status not in VALID_AUDIT_STATUSES:
                continue
            point_code = str(item.get("pointCode") or "").strip()
            if not point_code:
                continue
            recognition = str(item.get("recognition") or "").strip()
            yield station_sn, point_code, recognition, audit_status


# ---------- 数据库操作 ----------
def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def table_exists(conn, name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def table_columns(conn, name):
    return {
        str(row[1])
        for row in conn.execute(f"PRAGMA table_info({quote_identifier(name)})").fetchall()
    }


def table_names(conn):
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def valid_station_sn(station_sn):
    return bool(station_sn) and station_sn.casefold() != "testcode"


def ensure_index_table(conn):
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {quote_identifier(INDEX_TABLE)} "
        f"(station_sn TEXT PRIMARY KEY)"
    )


def ensure_station_table(conn, station_sn):
    if not valid_station_sn(station_sn):
        raise ValueError(f"不允许的 stationSN: {station_sn!r}")
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {quote_identifier(station_sn)} ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  point_code TEXT NOT NULL UNIQUE,"
        "  recognition TEXT NOT NULL,"
        "  audit_status INTEGER NOT NULL CHECK (audit_status IN (1, 2, 3)),"
        "  updated_at TEXT NOT NULL"
        ")"
    )
    cols = table_columns(conn, station_sn)
    if cols != STATION_COLUMNS:
        raise ValueError(f"stationSN 子表字段不符合要求: {station_sn} -> {sorted(cols)}")


def upsert_records(conn, station_sn, records, only_if_newer=True):
    """records: list of (point_code, recognition, audit_status, updated_at)"""
    if not records:
        return 0
    ensure_station_table(conn, station_sn)
    conn.execute(
        f"INSERT OR IGNORE INTO {quote_identifier(INDEX_TABLE)} (station_sn) VALUES (?)",
        (station_sn,),
    )
    if only_if_newer:
        conn.executemany(
            f"INSERT INTO {quote_identifier(station_sn)} "
            "(point_code, recognition, audit_status, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(point_code) DO UPDATE SET "
            "recognition=excluded.recognition, "
            "audit_status=excluded.audit_status, "
            "updated_at=excluded.updated_at "
            f"WHERE excluded.updated_at >= {quote_identifier(station_sn)}.updated_at",
            records,
        )
    else:
        conn.executemany(
            f"INSERT INTO {quote_identifier(station_sn)} "
            "(point_code, recognition, audit_status, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(point_code) DO UPDATE SET "
            "recognition=excluded.recognition, "
            "audit_status=excluded.audit_status, "
            "updated_at=excluded.updated_at",
            records,
        )
    return len(records)


# ---------- 主流程 ----------
def discover_json_files(json_dir, single_dir=None):
    if single_dir:
        p = Path(single_dir)
        if p.is_file():
            if ACCURACY_FILENAME_RE.match(p.name):
                yield p
            return
        if p.is_dir():
            json_dir = p
        else:
            raise FileNotFoundError(f"目录不存在: {p}")
    if not json_dir.is_dir():
        raise NotADirectoryError(f"目录不存在: {json_dir}")
    found = False
    for path in sorted(json_dir.iterdir()):
        if path.is_file() and ACCURACY_FILENAME_RE.match(path.name):
            found = True
            yield path
    if not found:
        raise FileNotFoundError(f"{json_dir} 下没有 accuracy.json / accuracy-N.json")


def print_db_summary(conn):
    stations = [
        str(row[0])
        for row in conn.execute(
            f"SELECT station_sn FROM {quote_identifier(INDEX_TABLE)} ORDER BY station_sn"
        ).fetchall()
    ]
    print(f"[DB] 现有站点: {len(stations)} 个")
    for station_sn in stations[:10]:
        if not table_exists(conn, station_sn):
            continue
        count = conn.execute(
            f"SELECT COUNT(*) FROM {quote_identifier(station_sn)}"
        ).fetchone()[0]
        print(f"     - {station_sn}: {count} 条")
    if len(stations) > 10:
        print(f"     ... 其余 {len(stations) - 10} 个站点省略")


def main(argv=None):
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="从 tools/json 导入 accuracy 到 todo.db")
    parser.add_argument("--db", default=str(default_root / "todo.db"))
    parser.add_argument("--dir", default=str(default_root / "tools" / "json"))
    parser.add_argument("--file", default="", help="只导一个 JSON 文件")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--all-status", action="store_true",
                        help="连 auditStatus=0 也写入（默认只写 1/2/3）")
    parser.add_argument("--no-only-if-newer", action="store_true",
                        help="直接覆盖同 point_code 的记录（默认按 updated_at 取新）")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.exists() and not args.dry_run:
        print(f"[WARN] {db_path} 不存在，将新建")

    try:
        files = list(discover_json_files(Path(args.dir), args.file.strip() or None))
    except (FileNotFoundError, NotADirectoryError) as exc:
        print(f"[ERROR] {exc}")
        return 1

    include_unmarked = args.all_status
    only_if_newer = not args.no_only_if_newer

    print(f"[INFO] 目标数据库: {db_path}")
    print(f"[INFO] JSON 文件: {len(files)} 个")
    print(f"[INFO] auditStatus 过滤: {'关闭（0 也写）' if include_unmarked else '只写 1/2/3'}")
    print(f"[INFO] 冲突策略: {'按 updated_at 取新' if only_if_newer else '无条件覆盖'}")
    print()

    total_files = 0
    total_records = 0
    skipped = 0

    conn = None
    try:
        if not args.dry_run:
            conn = sqlite3.connect(db_path, timeout=30)
            conn.execute("PRAGMA busy_timeout = 30000")
            if args.file or (args.dir and Path(args.dir).is_dir()):
                ensure_index_table(conn)
                conn.commit()
                print_db_summary(conn)
                print()

        for json_path in files:
            try:
                accuracy = json.loads(json_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                print(f"[WARN] 跳过 {json_path.name}: {exc}")
                skipped += 1
                continue

            updated_at = accuracy_updated_at(accuracy, json_path)
            records_by_station = {}
            for station_sn, point_code, recognition, audit_status in iter_accuracy_items(
                accuracy, include_unmarked
            ):
                records_by_station.setdefault(station_sn, []).append(
                    (point_code, recognition, audit_status, updated_at)
                )

            if not records_by_station:
                print(f"[SKIP] {json_path.name}: 无有效记录")
                skipped += 1
                continue

            file_records = sum(len(v) for v in records_by_station.values())
            stations_desc = ", ".join(
                f"{s}({len(v)})" for s, v in sorted(records_by_station.items())
            )
            print(f"[READ] {json_path.name}: {file_records} 条, 站点: {stations_desc}")

            if args.dry_run:
                total_files += 1
                total_records += file_records
                continue

            for station_sn, records in records_by_station.items():
                try:
                    upsert_records(conn, station_sn, records, only_if_newer)
                except ValueError as exc:
                    print(f"  [WARN] 站点无效 {station_sn!r}: {exc}")
                    continue
            conn.commit()
            total_files += 1
            total_records += file_records

        print()
        if args.dry_run:
            print(f"[DRY-RUN] {total_files} 个文件, {total_records} 条记录, 跳过 {skipped} 个，未写库")
        else:
            print(f"[DONE] {total_files} 个文件, {total_records} 条记录已写入 {db_path}, 跳过 {skipped} 个")
            print_db_summary(conn)
    finally:
        if conn is not None:
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())