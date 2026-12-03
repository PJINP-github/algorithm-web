#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_result2_to_sqlite.py

把 result-2.xlsx（本周）和 old.xlsx（上周）同步到
<sources>/database/weekly_sites.sqlite3，并计算"周量变化"。

路径语义（v2，对齐用户隔离）：
  扫描 sources/produced/weekly/*/work/ 下所有用户目录里的
  result-2.xlsx / old.xlsx，合并后一次性 upsert。
  - 单文件模式（--result2 / --old / --data-dir）：仍兼容，用于 Rust 侧
    指定具体用户的场景。
  - 完全不再依赖 date_review/0Work/。

变化检测：多文件合并 hash（任一用户文件变了就触发）。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

HEADERS = [
    "业务线", "项目名称", "工程组", "站点", "服务器状态", "算法状态", "达标率", "更新计划",
    "算法小类", "任务日期", "点位数量", "准确数量", "审核后准确数量", "拍照模糊数量",
    "审核后拍照模糊数量", "准确率", "审核后准确率", "误报率", "审核后误报率", "漏报率",
    "审核后漏报率", "当前版本", "计划数据上传日期", "计划训练日期", "下一版本当前阶段",
    "下一版本计划更新日期",
]
INT_FIELDS = {
    "点位数量", "准确数量", "审核后准确数量",
    "拍照模糊数量", "审核后拍照模糊数量",
}
DB_FIELDS = [
    ("business_line",               "业务线"),
    ("project_name",                "项目名称"),
    ("engineering_group",           "工程组"),
    ("station",                     "站点"),
    ("server_status",               "服务器状态"),
    ("algorithm_status",            "算法状态"),
    ("compliance_rate",             "达标率"),
    ("update_plan",                 "更新计划"),
    ("algorithm_class",             "算法小类"),
    ("task_date",                   "任务日期"),
    ("point_count",                 "点位数量"),
    ("accurate_count",              "准确数量"),
    ("audited_accurate_count",      "审核后准确数量"),
    ("blur_count",                  "拍照模糊数量"),
    ("audited_blur_count",          "审核后拍照模糊数量"),
    ("accuracy",                    "准确率"),
    ("audited_accuracy",            "审核后准确率"),
    ("false_positive_rate",         "误报率"),
    ("audited_false_positive_rate", "审核后误报率"),
    ("miss_rate",                   "漏报率"),
    ("audited_miss_rate",           "审核后漏报率"),
    ("current_version",             "当前版本"),
    ("plan_upload_date",            "计划数据上传日期"),
    ("plan_train_date",             "计划训练日期"),
    ("next_version_stage",          "下一版本当前阶段"),
    ("next_version_plan_date",      "下一版本计划更新日期"),
]
DIFF_FIELDS = [
    ("task_date",                   "任务日期"),
    ("point_count",                 "点位数量"),
    ("accurate_count",              "准确数量"),
    ("audited_accurate_count",      "审核后准确数量"),
    ("blur_count",                  "拍照模糊数量"),
    ("audited_blur_count",          "审核后拍照模糊数量"),
    ("accuracy",                    "准确率"),
    ("audited_accuracy",            "审核后准确率"),
    ("false_positive_rate",         "误报率"),
    ("audited_false_positive_rate", "审核后误报率"),
    ("miss_rate",                   "漏报率"),
    ("audited_miss_rate",           "审核后漏报率"),
    ("current_version",             "当前版本"),
    ("plan_upload_date",            "计划数据上传日期"),
    ("plan_train_date",             "计划训练日期"),
    ("next_version_stage",          "下一版本当前阶段"),
    ("next_version_plan_date",      "下一版本计划更新日期"),
]

# 中文字段名 → DB 列名反查表（从 DB_FIELDS 派生）
CN_TO_DB = {cn: col for col, cn in DB_FIELDS}

# weekly_sqlite 段的默认值（config.yaml 缺失或字段无效时使用）
DEFAULT_WEEKLY_SQLITE_CONFIG = {
    "retention_days": 15,
    "diff_fields": list(DIFF_FIELDS),
}


def load_weekly_sqlite_config(config_path):
    """从 config.yaml 读 weekly_sqlite 段。

    每次调用都重新读文件；脚本每次执行是新进程，等价于"需要时读取"。
    无效字段名会被忽略，缺失时回退到 DEFAULT_WEEKLY_SQLITE_CONFIG。
    """
    result = {
        "retention_days": DEFAULT_WEEKLY_SQLITE_CONFIG["retention_days"],
        "diff_fields": list(DEFAULT_WEEKLY_SQLITE_CONFIG["diff_fields"]),
    }
    config_path = Path(config_path)
    if not config_path.is_file():
        return result
    try:
        import yaml
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    except Exception as exc:
        print(f"[WARN] 读 config.yaml 失败，使用默认值：{exc}")
        return result
    if not isinstance(cfg, dict):
        return result
    weekly = cfg.get("weekly_sqlite") or {}
    if not isinstance(weekly, dict):
        return result
    rd = weekly.get("retention_days")
    if isinstance(rd, int) and rd >= 0:
        result["retention_days"] = rd
    names = weekly.get("diff_fields")
    if isinstance(names, list):
        fields = []
        unknown = []
        for name in names:
            key = str(name).strip()
            if not key:
                continue
            col = CN_TO_DB.get(key)
            if col:
                fields.append((col, key))
            else:
                unknown.append(key)
        if unknown:
            print(f"[WARN] weekly_sqlite.diff_fields 未识别字段：{unknown}")
        if fields:
            result["diff_fields"] = fields
    return result

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS import_meta (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    kind           TEXT NOT NULL UNIQUE,
    source_path    TEXT NOT NULL,
    source_sha256  TEXT NOT NULL,
    source_mtime   TEXT,
    row_count      INTEGER NOT NULL DEFAULT 0,
    imported_at    TEXT NOT NULL,
    updated_at     TEXT
);
CREATE TABLE IF NOT EXISTS station_index (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    station_name   TEXT NOT NULL UNIQUE,
    project_name   TEXT,
    business_line  TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS station_accuracy (
    id                            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind                          TEXT NOT NULL,
    station_id                    INTEGER NOT NULL,
    business_line                 TEXT,
    project_name                  TEXT,
    engineering_group             TEXT,
    station                       TEXT,
    server_status                 TEXT,
    algorithm_status              TEXT,
    compliance_rate               TEXT,
    update_plan                   TEXT,
    algorithm_class               TEXT,
    task_date                     TEXT,
    point_count                   INTEGER,
    accurate_count                INTEGER,
    audited_accurate_count        INTEGER,
    blur_count                    INTEGER,
    audited_blur_count            INTEGER,
    accuracy                      TEXT,
    audited_accuracy              TEXT,
    false_positive_rate           TEXT,
    audited_false_positive_rate   TEXT,
    miss_rate                     TEXT,
    audited_miss_rate             TEXT,
    current_version               TEXT,
    plan_upload_date              TEXT,
    plan_train_date               TEXT,
    next_version_stage            TEXT,
    next_version_plan_date        TEXT,
    source_row_hash               TEXT NOT NULL,
    imported_at                   TEXT NOT NULL,
    FOREIGN KEY(station_id) REFERENCES station_index(id)
);
CREATE INDEX IF NOT EXISTS idx_station_accuracy_kind_station
    ON station_accuracy(kind, station_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_station_accuracy_unique
    ON station_accuracy(kind, station_id, algorithm_class, task_date);
CREATE INDEX IF NOT EXISTS idx_station_accuracy_algo
    ON station_accuracy(kind, algorithm_class);
CREATE TABLE IF NOT EXISTS station_weekly_change (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id        TEXT NOT NULL,
    station_id      INTEGER NOT NULL,
    station_name    TEXT NOT NULL,
    project_name    TEXT,
    change_type     TEXT NOT NULL,
    algorithm_class TEXT NOT NULL,
    field_name      TEXT,
    old_value       TEXT,
    new_value       TEXT,
    old_task_date   TEXT,
    new_task_date   TEXT,
    detected_at     TEXT NOT NULL,
    FOREIGN KEY(station_id) REFERENCES station_index(id)
);
CREATE INDEX IF NOT EXISTS idx_weekly_change_station
    ON station_weekly_change(station_id, detected_at);
CREATE INDEX IF NOT EXISTS idx_weekly_change_batch
    ON station_weekly_change(batch_id);
CREATE INDEX IF NOT EXISTS idx_weekly_change_detected
    ON station_weekly_change(detected_at);
CREATE INDEX IF NOT EXISTS idx_weekly_change_type
    ON station_weekly_change(change_type, detected_at);
"""


# ---------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------

def find_model_root(start: Path) -> Path:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    while True:
        if (current / "weekly_report.py").is_file():
            return current
        if current.parent == current:
            return start.resolve().parent
        current = current.parent


def find_project_root_from_model(model_root: Path):
    current = model_root.resolve()
    while True:
        if (current / "Cargo.toml").is_file() and (current / "model").is_dir():
            return current
        if current.parent == current:
            return None
        current = current.parent


def find_weekly_work_dirs(project_root: Path):
    """扫描 sources/produced/weekly/*/work/ 下的所有用户目录。"""
    root = project_root / "sources" / "produced" / "weekly"
    if not root.is_dir():
        return []
    dirs = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        work = entry / "work"
        if work.is_dir():
            dirs.append(work)
    return sorted(dirs, key=lambda p: str(p))


def resolve_paths(args, project_root: Path, model_root: Path):
    """返回 (result2_paths, old_paths, mode)。"""
    if args.result2 or args.old:
        r2 = [Path(args.result2)] if args.result2 else []
        old = [Path(args.old)] if args.old else []
        return r2, old, "single-file"

    if args.data_dir:
        d = Path(args.data_dir)
        return [d / "result-2.xlsx"], [d / "old.xlsx"], "single-dir"

    if project_root is not None:
        work_dirs = find_weekly_work_dirs(project_root)
        if work_dirs:
            r2 = [d / "result-2.xlsx" for d in work_dirs]
            old = [d / "old.xlsx" for d in work_dirs]
            return r2, old, "scan"

    # 兼容旧路径，但明确警告
    compat = model_root / "date_review" / "0Work"
    return [compat / "result-2.xlsx"], [compat / "old.xlsx"], "legacy"


# ---------------------------------------------------------------------
# 文件读取
# ---------------------------------------------------------------------

def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def combined_sha256(paths):
    """多文件合并 hash：任一文件增删改都会变化。"""
    h = hashlib.sha256()
    for p in sorted(paths, key=lambda x: str(x)):
        if p.is_file():
            h.update(b"F\x00")
            h.update(str(p).encode("utf-8"))
            h.update(b"\x00")
            h.update(file_sha256(p).encode("ascii"))
            h.update(b"\x00")
        else:
            h.update(b"M\x00")
            h.update(str(p).encode("utf-8"))
            h.update(b"\x00")
    return h.hexdigest()


def normalize_cell(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value
    s = str(value).strip()
    if s in ("", "-", "--"):
        return None
    return s


def parse_int(value):
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    s = str(value).replace(",", "").replace("，", "").strip()
    if s == "" or s == "-":
        return None
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def read_xlsx(path: Path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        return []
    header_index = 0
    for i, row in enumerate(rows[:10]):
        values = [str(c).strip() if c is not None else "" for c in row]
        if "站点" in values and "算法小类" in values:
            header_index = i
            break
    header_row = rows[header_index]
    header_map = {}
    for idx, cell in enumerate(header_row):
        if cell is None:
            continue
        name = str(cell).strip()
        if name in HEADERS and name not in header_map:
            header_map[name] = idx
    out = []
    for row in rows[header_index + 1:]:
        if row is None or all(c is None or str(c).strip() == "" for c in row):
            continue
        record = {}
        for name, idx in header_map.items():
            raw = row[idx] if idx < len(row) else None
            norm = normalize_cell(raw)
            record[name] = parse_int(norm) if name in INT_FIELDS else norm
        if not record.get("站点"):
            continue
        out.append(record)
    return out


def _dedup_key(record):
    """多用户合并去重键：站点名（去日期）+ 算法小类 + 任务日期。

    站点名统一为"去尾部日期"的形式，避免"马王风电场"和
    "马王风电场 2024-09-30"被当作两个站点。
    """
    station = strip_station_date(str(record.get("站点") or ""))
    algo = record.get("算法小类")
    date = record.get("任务日期")
    return (station, algo, date)


def collect_rows(paths):
    """读取多个 xlsx，合并按 key 去重后返回 (rows, used_paths, dup_count)。

    去重规则：同一 key 保留最后一次出现的记录（后面的用户目录覆盖
    前面的）。文件扫描顺序由 find_weekly_work_dirs 决定，已按目录名
    排序（u1_... 在前，u2_... 在后）。
    """
    ordered = {}   # key -> record（保留后出现的）
    used = []
    raw_count = 0
    for p in paths:
        if not p.is_file():
            continue
        used.append(str(p))
        for record in read_xlsx(p):
            raw_count += 1
            ordered[_dedup_key(record)] = record
    dup_count = raw_count - len(ordered)
    return list(ordered.values()), used, dup_count


def row_hash(record: dict) -> str:
    parts = []
    for h in HEADERS:
        v = record.get(h)
        parts.append("\x00" if v is None else str(v))
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()


def strip_station_date(name: str) -> str:
    text = str(name or "").strip()
    text = re.sub(r"\s+\d{4}-\d{2}-\d{2}$", "", text)
    return text.strip() or text


# ---------------------------------------------------------------------
# SQLite 操作
# ---------------------------------------------------------------------

def ensure_station(conn, station_name, project_name, business_line, now):
    canonical = strip_station_date(station_name)
    row = conn.execute(
        "SELECT id FROM station_index WHERE station_name = ?", (canonical,)
    ).fetchone()
    if row:
        conn.execute(
            """UPDATE station_index
               SET project_name = COALESCE(?, project_name),
                   business_line = COALESCE(?, business_line),
                   updated_at = ?
               WHERE id = ?""",
            (project_name, business_line, now, row[0]),
        )
        return row[0]
    conn.execute(
        """INSERT INTO station_index
           (station_name, project_name, business_line, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?)""",
        (canonical, project_name, business_line, now, now),
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def get_import_meta(conn, kind):
    row = conn.execute(
        "SELECT source_sha256 FROM import_meta WHERE kind = ?", (kind,)
    ).fetchone()
    return row[0] if row else None


def upsert_import_meta(conn, kind, source_path, sha, mtime, row_count, now,
                       update_updated_at=False):
    if update_updated_at:
        conn.execute(
            """INSERT INTO import_meta
               (kind, source_path, source_sha256, source_mtime, row_count,
                imported_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(kind) DO UPDATE SET
                   source_path = excluded.source_path,
                   source_sha256 = excluded.source_sha256,
                   source_mtime = excluded.source_mtime,
                   row_count = excluded.row_count,
                   imported_at = excluded.imported_at,
                   updated_at = excluded.updated_at""",
            (kind, source_path, sha, mtime, row_count, now, now),
        )
    else:
        conn.execute(
            """INSERT INTO import_meta
               (kind, source_path, source_sha256, source_mtime, row_count,
                imported_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(kind) DO UPDATE SET
                   source_path = excluded.source_path,
                   source_sha256 = excluded.source_sha256,
                   source_mtime = excluded.source_mtime,
                   row_count = excluded.row_count,
                   imported_at = excluded.imported_at""",
            (kind, source_path, sha, mtime, row_count, now),
        )


def _insert_sql():
    cols = ["kind", "station_id"] + [c for c, _ in DB_FIELDS] + \
           ["source_row_hash", "imported_at"]
    return (f"INSERT INTO station_accuracy ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' * len(cols))})")


def _insert_params(values):
    cols = ["kind", "station_id"] + [c for c, _ in DB_FIELDS] + \
           ["source_row_hash", "imported_at"]
    return tuple(values.get(c) for c in cols)


def _update_sql():
    set_cols = [c for c, _ in DB_FIELDS] + ["source_row_hash", "imported_at"]
    assignments = ", ".join(f"{c} = ?" for c in set_cols)
    return (f"UPDATE station_accuracy SET {assignments} "
            f"WHERE kind = ? AND station_id = ? "
            f"AND algorithm_class IS ? AND task_date IS ?")


def _update_params(values, kind, station_id, algo, date):
    cols = [c for c, _ in DB_FIELDS] + ["source_row_hash", "imported_at"]
    return tuple([values.get(c) for c in cols] + [kind, station_id, algo, date])


def sync_source(conn, kind, xlsx_paths, now, *, force=False, dry_run=False):
    """xlsx_paths: List[Path]，会合并所有文件的行。"""
    existing_files = [p for p in xlsx_paths if p.is_file()]
    if not existing_files:
        return False, (f"{kind}：未找到任何文件\n" +
                       "\n".join(f"    {p}" for p in xlsx_paths))

    sha = combined_sha256(xlsx_paths)
    mtimes = [p.stat().st_mtime for p in existing_files]
    mtime = datetime.fromtimestamp(max(mtimes)).isoformat(timespec="seconds")
    prev_sha = get_import_meta(conn, kind)

    if prev_sha == sha and not force:
        return False, f"{kind}：内容未变化（{len(existing_files)} 个文件）"

    rows, used, dup_count = collect_rows(xlsx_paths)
    if not rows:
        return False, f"{kind}：解析为空，未写入"

    if dry_run:
        extra = f"，去重 {dup_count} 条" if dup_count else ""
        return True, (f"{kind}：将写入 {len(rows)} 行（来自 {len(used)} 个文件）"
                      f"{extra}（dry-run）")

    conn.execute("BEGIN IMMEDIATE")
    try:
        if kind == "result2":
            conn.execute("DROP TABLE IF EXISTS station_accuracy_prev")
            conn.execute(
                "CREATE TABLE station_accuracy_prev AS "
                "SELECT * FROM station_accuracy WHERE kind = 'result2'"
            )

        existing = {}
        cur = conn.execute(
            "SELECT station_id, algorithm_class, task_date, source_row_hash "
            "FROM station_accuracy WHERE kind = ?", (kind,)
        )
        for sid, algo, date, h in cur.fetchall():
            existing[(sid, algo, date)] = h

        new_keys = set()
        inserted = updated = skipped = 0
        # 防御性再聚合：即使 collect_rows 已去重，此处仍以最后一条为准，
        # 避免同一 key 因大小写/空格差异被写入两次导致 UNIQUE 冲突。
        final_rows = {}
        for record in rows:
            station_id = ensure_station(
                conn, record.get("站点"), record.get("项目名称"),
                record.get("业务线"), now,
            )
            algo = record.get("算法小类")
            date = record.get("任务日期")
            final_rows[(station_id, algo, date)] = record

        for key, record in final_rows.items():
            station_id, algo, date = key
            new_keys.add(key)
            h = row_hash(record)
            existing_hash = existing.get(key)
            if existing_hash == h:
                skipped += 1
                continue
            values = {
                "kind": kind, "station_id": station_id,
                "source_row_hash": h, "imported_at": now,
            }
            for col, cn in DB_FIELDS:
                values[col] = record.get(cn)
            if existing_hash is None:
                if algo is None or date is None:
                    conn.execute(
                        "DELETE FROM station_accuracy WHERE kind=? AND station_id=? "
                        "AND algorithm_class IS ? AND task_date IS ?",
                        (kind, station_id, algo, date),
                    )
                conn.execute(_insert_sql(), _insert_params(values))
                inserted += 1
            else:
                conn.execute(_update_sql(),
                             _update_params(values, kind, station_id, algo, date))
                updated += 1

        # 删除：以合并后的全集为准。多用户目录场景下，
        # 某个用户目录里没有的站点，只要其他用户有，就不会被删。
        to_delete = [k for k in existing if k not in new_keys]
        for sid, algo, date in to_delete:
            conn.execute(
                "DELETE FROM station_accuracy WHERE kind=? AND station_id=? "
                "AND algorithm_class IS ? AND task_date IS ?",
                (kind, sid, algo, date),
            )

        upsert_import_meta(
            conn, kind, ";".join(used), sha, mtime, len(rows), now,
            update_updated_at=(kind == "old"),
        )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise

    dup_note = f"，去重 {dup_count} 条" if dup_count else ""
    return True, (f"{kind}：{len(rows)} 行（来自 {len(used)} 个文件）{dup_note}，"
                  f"新增 {inserted}，更新 {updated}，"
                  f"跳过 {skipped}，删除 {len(to_delete)}")


# ---------------------------------------------------------------------
# 周量变化
# ---------------------------------------------------------------------

def _load_snapshot(conn, kind, diff_fields):
    cols = ", ".join(f"sa.{c}" for c, _ in diff_fields)
    cur = conn.execute(f"""
        SELECT sa.station_id, si.station_name, si.project_name,
               sa.algorithm_class, {cols}
        FROM station_accuracy sa
        JOIN station_index si ON si.id = sa.station_id
        WHERE sa.kind = ?
    """, (kind,))
    out = {}
    for row in cur.fetchall():
        sid, sname, pname, algo = row[0], row[1], row[2], row[3]
        # algorithm_class 允许 NULL；作为字典 key 参与后续 sorted() 时，
        # None 与 str 无法比较，会抛 "'<' not supported between ..."。
        # 归一化为空字符串，让排序和差异比对保持稳定。
        if algo is None:
            algo = ""
        values = dict(zip([c for c, _ in diff_fields], row[4:]))
        out[(sid, algo)] = {
            "station_id": sid, "station_name": sname, "project_name": pname,
            "algorithm_class": algo, "values": values,
        }
    return out


def _safe_change_sort_key(key):
    """周量变化排序 key：station_id 升序，算法名 None 兜底为空串。"""
    sid, algo = key
    return (sid, algo if algo is not None else "")


def compute_weekly_changes(conn, diff_fields):
    new_map = _load_snapshot(conn, "result2", diff_fields)
    old_map = _load_snapshot(conn, "old", diff_fields)
    new_keys = set(new_map)
    old_keys = set(old_map)
    changes = []
    for k in sorted(new_keys - old_keys, key=_safe_change_sort_key):
        n = new_map[k]
        changes.append({
            "change_type": "algorithm_added",
            "station_id": n["station_id"], "station_name": n["station_name"],
            "project_name": n["project_name"], "algorithm_class": n["algorithm_class"],
            "field_name": None, "old_value": None, "new_value": None,
            "old_task_date": None, "new_task_date": n["values"].get("task_date"),
        })
    for k in sorted(old_keys - new_keys, key=_safe_change_sort_key):
        o = old_map[k]
        changes.append({
            "change_type": "algorithm_removed",
            "station_id": o["station_id"], "station_name": o["station_name"],
            "project_name": o["project_name"], "algorithm_class": o["algorithm_class"],
            "field_name": None, "old_value": None, "new_value": None,
            "old_task_date": o["values"].get("task_date"), "new_task_date": None,
        })
    for k in sorted(new_keys & old_keys, key=_safe_change_sort_key):
        n, o = new_map[k], old_map[k]
        nv, ov = n["values"], o["values"]
        for col, cn in diff_fields:
            if nv.get(col) != ov.get(col):
                changes.append({
                    "change_type": "metric_changed",
                    "station_id": n["station_id"], "station_name": n["station_name"],
                    "project_name": n["project_name"], "algorithm_class": n["algorithm_class"],
                    "field_name": cn,
                    "old_value": None if ov.get(col) is None else str(ov.get(col)),
                    "new_value": None if nv.get(col) is None else str(nv.get(col)),
                    "old_task_date": ov.get("task_date"), "new_task_date": nv.get("task_date"),
                })
    return changes


def persist_weekly_changes(conn, changes, batch_id, now):
    sql = """
        INSERT INTO station_weekly_change
        (batch_id, station_id, station_name, project_name, change_type,
         algorithm_class, field_name, old_value, new_value,
         old_task_date, new_task_date, detected_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    for c in changes:
        conn.execute(sql, (
            batch_id, c["station_id"], c["station_name"], c["project_name"],
            c["change_type"], c["algorithm_class"], c["field_name"],
            c["old_value"], c["new_value"],
            c["old_task_date"], c["new_task_date"], now,
        ))


def prune_weekly_changes(conn, retention_days: int, now: datetime) -> int:
    if retention_days <= 0:
        return 0
    cutoff = (now - timedelta(days=retention_days)).isoformat(timespec="seconds")
    cur = conn.execute(
        "DELETE FROM station_weekly_change WHERE detected_at < ?", (cutoff,)
    )
    return cur.rowcount or 0


# ---------------------------------------------------------------------
# main
# ---------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="同步 result-2.xlsx / old.xlsx 到 weekly_sites.sqlite3"
    )
    parser.add_argument("--result2", default="",
                        help="单文件覆盖（Rust 侧调用）")
    parser.add_argument("--old", default="",
                        help="单文件覆盖（Rust 侧调用）")
    parser.add_argument("--data-dir", default="",
                        help="指定单个用户 work 目录")
    parser.add_argument("--db", default="",
                        help="SQLite 路径，默认 <project>/sources/database/weekly_sites.sqlite3")
    parser.add_argument(
        "--retention-days", type=int, default=None,
        help="周量变化保留天数；默认从 config.yaml 的 weekly_sqlite.retention_days 读取",
    )
    parser.add_argument("--skip-diff", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    model_root = find_model_root(Path(__file__))
    project_root = find_project_root_from_model(model_root)

    r2_paths, old_paths, mode = resolve_paths(args, project_root, model_root)

    if args.db:
        db_path = Path(args.db)
    elif project_root is not None:
        db_path = project_root / "sources" / "database" / "weekly_sites.sqlite3"
    else:
        db_path = model_root / "weekly_sites.sqlite3"

    # === patch-weekly-sqlite-config ===
    # 每次执行重读 config.yaml（改配置立即生效）
    config_path = model_root / "config.yaml"
    weekly_cfg = load_weekly_sqlite_config(config_path)
    diff_fields = weekly_cfg["diff_fields"]
    retention_days = (
        args.retention_days
        if args.retention_days is not None
        else weekly_cfg["retention_days"]
    )

    log = (lambda msg: None) if args.quiet else (lambda msg: print(msg, flush=True))
    log(f"模型目录: {model_root}")
    log(f"项目根  : {project_root}")
    log(f"SQLite  : {db_path}")
    log(f"模式    : {mode}")
    log(f"差异字段: {len(diff_fields)} 项，保留 {retention_days} 天")
    log("result2 候选：")
    for p in r2_paths:
        mark = "✓" if p.is_file() else "✗"
        log(f"  [{mark}] {p}")
    log("old 候选：")
    for p in old_paths:
        mark = "✓" if p.is_file() else "✗"
        log(f"  [{mark}] {p}")

    if mode == "legacy":
        log("[WARN] 未找到 sources/produced/weekly/*/work/，"
            "回退到 date_review/0Work/（兼容模式）")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.isolation_level = None
    try:
        conn.executescript(SCHEMA_SQL)
        now = datetime.now().isoformat(timespec="seconds")
        now_dt = datetime.fromisoformat(now)
        any_changed = False
        for kind, paths in (("result2", r2_paths), ("old", old_paths)):
            try:
                changed, msg = sync_source(
                    conn, kind, paths, now,
                    force=args.force, dry_run=args.dry_run,
                )
                log(msg)
                any_changed = any_changed or changed
            except Exception as exc:
                log(f"[ERROR] {kind} 同步失败：{exc}")

        # 每次运行都清理一次过期变化记录（即使本次没检测到新变化）。
        if not args.skip_diff and not args.dry_run:
            try:
                removed = prune_weekly_changes(conn, retention_days, now_dt)
                if removed:
                    log(f"已清理 {removed} 条超过 {retention_days} 天的变化记录")
            except Exception as exc:
                log(f"[ERROR] 清理过期变化记录失败：{exc}")
        if not args.skip_diff and (any_changed or args.force):
            try:
                changes = compute_weekly_changes(conn, diff_fields)
                log(f"周量变化：{len(changes)} 条")
                if not args.dry_run and changes:
                    batch_id = f"batch-{int(time.time())}"
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        persist_weekly_changes(conn, changes, batch_id, now)
                        conn.execute("COMMIT")
                    except Exception:
                        conn.execute("ROLLBACK")
                        raise
                    log(f"batch_id = {batch_id}")
            except Exception as exc:
                log(f"[ERROR] 周量变化计算失败：{exc}")
    finally:
        conn.close()

    if args.dry_run:
        log("(dry-run 完成)")
    elif any_changed:
        log("同步完成。")
    else:
        log("无需同步。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
