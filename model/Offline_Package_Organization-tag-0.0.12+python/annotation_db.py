from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Callable


VALID_AUDIT_STATUSES = (1, 2, 3)
INDEX_TABLE = "station_index"
LEGACY_TABLE = "annotations"
STATION_COLUMNS = {
    "id",
    "point_code",
    "recognition",
    "audit_status",
    "updated_at",
}
RESERVED_TABLE_NAMES = {
    INDEX_TABLE.casefold(),
    LEGACY_TABLE.casefold(),
    "sqlite_sequence",
}


@dataclass(frozen=True)
class AnnotationRecord:
    station_sn: str
    point_code: str
    recognition: str
    audit_status: int
    updated_at: str


class AnnotationDatabase:
    """Persistent audit history shared by Y/N processing and review mode."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _transaction(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._transaction() as connection:
            self._ensure_index_table(connection)
            if self._table_exists(connection, LEGACY_TABLE):
                self._migrate_legacy_table(connection)
            self._repair_index(connection)

    def _ensure_index_table(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_quote_identifier(INDEX_TABLE)} (
                station_sn TEXT PRIMARY KEY
            )
            """
        )

    def _migrate_legacy_table(self, connection: sqlite3.Connection) -> None:
        columns = _table_columns(connection, LEGACY_TABLE)
        missing_columns = (STATION_COLUMNS | {"station_sn"}) - columns
        if missing_columns:
            raise ValueError(
                f"旧 annotations 表缺少字段: {sorted(missing_columns)}"
            )

        rows = connection.execute(
            f"""
            SELECT id, station_sn, point_code, recognition, audit_status, updated_at
            FROM {_quote_identifier(LEGACY_TABLE)}
            ORDER BY id
            """
        ).fetchall()
        migrated = 0
        skipped = 0
        for row in rows:
            station_sn = _text(row[1])
            if not _valid_station_sn(station_sn):
                skipped += 1
                continue
            self._ensure_station_table(connection, station_sn)
            connection.execute(
                f"""
                INSERT INTO {_quote_identifier(station_sn)} (
                    id, point_code, recognition, audit_status, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (point_code) DO UPDATE SET
                    recognition = excluded.recognition,
                    audit_status = excluded.audit_status,
                    updated_at = excluded.updated_at
                """,
                (row[0], row[2], row[3], row[4], row[5]),
            )
            connection.execute(
                f"""
                INSERT OR IGNORE INTO {_quote_identifier(INDEX_TABLE)} (station_sn)
                VALUES (?)
                """,
                (station_sn,),
            )
            migrated += 1

        connection.execute(f"DROP TABLE {_quote_identifier(LEGACY_TABLE)}")
        logging.info(
            "SQLite 标注数据库已从旧大表拆分: migrated=%s skipped=%s",
            migrated,
            skipped,
        )

    def _repair_index(self, connection: sqlite3.Connection) -> None:
        station_tables = {
            name
            for name in _table_names(connection)
            if name.casefold() not in RESERVED_TABLE_NAMES
            and _is_station_table(connection, name)
        }
        for station_sn in station_tables:
            if _valid_station_sn(station_sn):
                connection.execute(
                    f"""
                    INSERT OR IGNORE INTO {_quote_identifier(INDEX_TABLE)} (station_sn)
                    VALUES (?)
                    """,
                    (station_sn,),
                )
            else:
                connection.execute(
                    f"DROP TABLE {_quote_identifier(station_sn)}"
                )

        indexed_stations = {
            str(row[0])
            for row in connection.execute(
                f"SELECT station_sn FROM {_quote_identifier(INDEX_TABLE)}"
            ).fetchall()
        }
        for station_sn in indexed_stations - station_tables:
            connection.execute(
                f"""
                DELETE FROM {_quote_identifier(INDEX_TABLE)}
                WHERE station_sn = ?
                """,
                (station_sn,),
            )
        connection.execute(
            f"""
            DELETE FROM {_quote_identifier(INDEX_TABLE)}
            WHERE lower(station_sn) = 'testcode'
            """
        )

    def _ensure_station_table(
        self,
        connection: sqlite3.Connection,
        station_sn: str,
    ) -> None:
        if not _valid_station_sn(station_sn):
            raise ValueError(f"不允许使用的 stationSN: {station_sn!r}")
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_quote_identifier(station_sn)} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                point_code TEXT NOT NULL UNIQUE,
                recognition TEXT NOT NULL,
                audit_status INTEGER NOT NULL CHECK (audit_status IN (1, 2, 3)),
                updated_at TEXT NOT NULL
            )
            """
        )
        if _table_columns(connection, station_sn) != STATION_COLUMNS:
            raise ValueError(f"stationSN 子表字段不符合要求: {station_sn}")

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
        row = connection.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table_name,),
        ).fetchone()
        return row is not None

    def get(self, station_sn: str, point_code: str) -> AnnotationRecord | None:
        station_sn = _text(station_sn)
        point_code = _text(point_code)
        if not _valid_station_sn(station_sn) or not point_code:
            return None

        with self._transaction() as connection:
            if not self._station_is_indexed(connection, station_sn):
                return None
            row = connection.execute(
                f"""
                SELECT point_code, recognition, audit_status, updated_at
                FROM {_quote_identifier(station_sn)}
                WHERE point_code = ?
                """,
                (point_code,),
            ).fetchone()
        if row is None:
            return None
        return AnnotationRecord(
            station_sn=station_sn,
            point_code=str(row[0]),
            recognition=str(row[1]),
            audit_status=int(row[2]),
            updated_at=str(row[3]),
        )

    def get_station(self, station_sn: str) -> dict[str, AnnotationRecord]:
        station_sn = _text(station_sn)
        if not _valid_station_sn(station_sn):
            return {}

        with self._transaction() as connection:
            if not self._station_is_indexed(connection, station_sn):
                return {}
            rows = connection.execute(
                f"""
                SELECT point_code, recognition, audit_status, updated_at
                FROM {_quote_identifier(station_sn)}
                ORDER BY point_code
                """
            ).fetchall()
        return {
            str(row[0]): AnnotationRecord(
                station_sn=station_sn,
                point_code=str(row[0]),
                recognition=str(row[1]),
                audit_status=int(row[2]),
                updated_at=str(row[3]),
            )
            for row in rows
        }

    def get_all(self) -> list[AnnotationRecord]:
        with self._transaction() as connection:
            station_names = [
                str(row[0])
                for row in connection.execute(
                    f"""
                    SELECT station_sn
                    FROM {_quote_identifier(INDEX_TABLE)}
                    ORDER BY station_sn
                    """
                ).fetchall()
            ]
            records: list[AnnotationRecord] = []
            for station_sn in station_names:
                rows = connection.execute(
                    f"""
                    SELECT point_code, recognition, audit_status, updated_at
                    FROM {_quote_identifier(station_sn)}
                    ORDER BY point_code
                    """
                ).fetchall()
                records.extend(
                    AnnotationRecord(
                        station_sn=station_sn,
                        point_code=str(row[0]),
                        recognition=str(row[1]),
                        audit_status=int(row[2]),
                        updated_at=str(row[3]),
                    )
                    for row in rows
                )
        return records

    def station_names(self) -> list[str]:
        with self._transaction() as connection:
            return [
                str(row[0])
                for row in connection.execute(
                    f"""
                    SELECT station_sn
                    FROM {_quote_identifier(INDEX_TABLE)}
                    ORDER BY station_sn
                    """
                ).fetchall()
            ]

    def upsert(
        self,
        station_sn: str,
        point_code: str,
        recognition: str,
        audit_status: int,
    ) -> None:
        self.upsert_many(
            [
                {
                    "stationSN": station_sn,
                    "pointCode": point_code,
                    "recognition": recognition,
                    "auditStatus": audit_status,
                }
            ]
        )

    def upsert_many(
        self,
        items: list[dict[str, Any]],
        *,
        updated_at: str | None = None,
        only_if_newer: bool = False,
    ) -> int:
        rows: list[tuple[str, str, str, int, str]] = []
        updated_at = updated_at or datetime.now().isoformat(timespec="seconds")
        for item in items:
            station_sn = _text(item.get("stationSN"))
            point_code = _text(item.get("pointCode"))
            recognition = _text(item.get("recognition"))
            audit_status = _audit_status(item.get("auditStatus"))
            if (
                _valid_station_sn(station_sn)
                and point_code
                and audit_status in VALID_AUDIT_STATUSES
            ):
                rows.append((station_sn, point_code, recognition, audit_status, updated_at))
        if not rows:
            return 0

        with self._transaction() as connection:
            grouped: dict[str, list[tuple[str, str, int, str]]] = {}
            for station_sn, point_code, recognition, audit_status, row_updated_at in rows:
                grouped.setdefault(station_sn, []).append(
                    (point_code, recognition, audit_status, row_updated_at)
                )
            for station_sn, station_rows in grouped.items():
                self._ensure_station_table(connection, station_sn)
                connection.execute(
                    f"""
                    INSERT OR IGNORE INTO {_quote_identifier(INDEX_TABLE)} (station_sn)
                    VALUES (?)
                    """,
                    (station_sn,),
                )
                if only_if_newer:
                    connection.executemany(
                        f"""
                        INSERT INTO {_quote_identifier(station_sn)} (
                            point_code, recognition, audit_status, updated_at
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT (point_code) DO UPDATE SET
                            recognition = excluded.recognition,
                            audit_status = excluded.audit_status,
                            updated_at = excluded.updated_at
                        WHERE excluded.updated_at >= {_quote_identifier(station_sn)}.updated_at
                        """,
                        station_rows,
                    )
                else:
                    connection.executemany(
                        f"""
                        INSERT INTO {_quote_identifier(station_sn)} (
                            point_code, recognition, audit_status, updated_at
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT (point_code) DO UPDATE SET
                            recognition = excluded.recognition,
                            audit_status = excluded.audit_status,
                            updated_at = excluded.updated_at
                        """,
                        station_rows,
                    )
        return len(rows)

    def _station_is_indexed(
        self,
        connection: sqlite3.Connection,
        station_sn: str,
    ) -> bool:
        row = connection.execute(
            f"""
            SELECT 1
            FROM {_quote_identifier(INDEX_TABLE)}
            WHERE station_sn = ? COLLATE NOCASE
            """,
            (station_sn,),
        ).fetchone()
        return row is not None

    def apply_to_accuracy(
        self,
        accuracy: dict[str, Any],
        skip_statuses: tuple[int, ...] = (),
        recognition_variants: Callable[[str, dict[str, Any]], list[str]] | None = None,
        *,
        strict_key: bool = False,
    ) -> int:
        """Apply pointCode + recognition matches and move them to the end.

        recognition_variants 用于含 detail_*.zip 的包：accuracy.json 里的
        recognition 往往只是占位符（如 ok），真实识别文本在 detail.json。

        strict_key=True（detail 包）时**只**用 detail 文本作比较键：
        accuracy.json 的占位值 recognition 一律不参与匹配，拿不到 detail 文本
        的点位也不沿用，宁可回到未标注，避免「数据已变却仍套用旧结论」。
        """
        station_sn = find_metadata_value(accuracy, "stationSN")
        if not station_sn:
            return 0

        records, resolved_sn = self._station_records(station_sn)
        if resolved_sn and resolved_sn != station_sn:
            logging.info(
                "m/h 模式历史库站点匹配: accuracy.stationSN=%s → 使用子表 %s",
                station_sn,
                resolved_sn,
            )
        applied = 0
        missing_points = 0
        text_mismatch = 0
        no_detail_text = 0
        for statistic in accuracy.get("data", {}).get("statistic", []):
            if not isinstance(statistic, dict):
                continue
            images = statistic.get("imagesData")
            if not isinstance(images, list):
                continue
            algo_type = _text(statistic.get("algoType"))

            confirmed: list[Any] = []
            unconfirmed: list[Any] = []
            for item in images:
                if not isinstance(item, dict):
                    unconfirmed.append(item)
                    continue

                record = None
                if _audit_status(item.get("auditStatus")) == 0:
                    point_code = _text(item.get("pointCode"))
                    record = records.get(point_code)
                    if record is None:
                        missing_points += 1
                    elif record.audit_status in skip_statuses:
                        record = None
                    else:
                        candidates = _recognition_candidates(
                            item,
                            algo_type,
                            recognition_variants,
                            include_raw=not strict_key,
                        )
                        if strict_key and not any(_text(c) for c in candidates):
                            # detail 包拿不到 detail 文本：没有可信口径，不得沿用
                            record = None
                            no_detail_text += 1
                        elif not _recognition_matches(record.recognition, candidates):
                            record = None
                            text_mismatch += 1

                if record is None:
                    unconfirmed.append(item)
                    continue

                item["auditStatus"] = record.audit_status
                confirmed.append(item)
                applied += 1

            if confirmed:
                statistic["imagesData"] = unconfirmed + confirmed
                _recompute_statistic(statistic)

        if text_mismatch or missing_points or no_detail_text:
            logging.info(
                "m/h 模式历史匹配明细: 站点 %s，复用 %d，点位未收录 %d，"
                "识别文本不一致 %d，缺 detail 文本 %d",
                resolved_sn,
                applied,
                missing_points,
                text_mismatch,
                no_detail_text,
            )
        return applied

    def _station_records(
        self,
        station_sn: str,
    ) -> tuple[dict[str, AnnotationRecord], str]:
        """按 stationSN 取历史记录，必要时做一次无歧义的后缀/前缀兼容。"""
        records = self.get_station(station_sn)
        if records:
            return records, station_sn

        # 只有「该 stationSN 在库里根本不存在」时才尝试前缀兼容；
        # 表存在但为空说明这站确实没有历史，不能拿兄弟站的数据顶上。
        indexed = {name.casefold() for name in self.station_names()}
        if _text(station_sn).casefold() in indexed:
            return {}, station_sn

        for candidate in self._station_candidates(station_sn):
            candidate_records = self.get_station(candidate)
            if candidate_records:
                return candidate_records, candidate
        return {}, station_sn

    def get_station_resolved(self, station_sn: str) -> dict[str, AnnotationRecord]:
        """按 stationSN 取整站记录，兼容「-序号」后缀差异（与匹配同口径）。"""
        records, _ = self._station_records(station_sn)
        return records

    def _station_candidates(self, station_sn: str) -> list[str]:
        """stationSN 只差「-序号」后缀时，返回唯一的候选子表名（多处命中则放弃）。"""
        station_sn = _text(station_sn)
        if not station_sn:
            return []
        names = self.station_names()
        prefix = station_sn.rsplit("-", 1)[0] if "-" in station_sn else station_sn
        base = station_sn if "-" in station_sn else f"{station_sn}-"
        matches = [
            name
            for name in names
            if name.casefold() != station_sn.casefold()
            and (
                name.casefold().startswith(f"{prefix.casefold()}-")
                if "-" in station_sn
                else name.casefold().startswith(base.casefold())
            )
        ]
        return matches if len(matches) == 1 else []

    def upsert_marked_accuracy(
        self,
        accuracy: dict[str, Any],
        *,
        updated_at: str | None = None,
        only_if_newer: bool = False,
        recognition_resolver: Callable[[str, dict[str, Any]], str] | None = None,
    ) -> int:
        """Store only confirmed audit results from an accuracy document.

        recognition_resolver 用于含 detail_*.zip 的包：历史库该存的是前端显示的
        detail 结果文本，而不是 accuracy.json 的占位值（如 ok）。回调按
        (algoType, item) 返回显示文本；返回空表示这条拿不到可信结果，
        **不写库**，避免把占位值写进去污染后续匹配。

        写入前统一去掉「第N个目标:」「N.」「N:」等自由前缀（normalize_recognition_for_store），
        与匹配侧同口径。
        """
        station_sn = find_metadata_value(accuracy, "stationSN")
        if not station_sn:
            return 0

        items: list[dict[str, Any]] = []
        skipped_no_text = 0
        for statistic in accuracy.get("data", {}).get("statistic", []):
            if not isinstance(statistic, dict):
                continue
            images = statistic.get("imagesData")
            if not isinstance(images, list):
                continue
            algo_type = _text(statistic.get("algoType"))
            for item in images:
                if not isinstance(item, dict):
                    continue
                audit_status = _audit_status(item.get("auditStatus"))
                point_code = _text(item.get("pointCode"))
                if audit_status not in VALID_AUDIT_STATUSES or not point_code:
                    continue
                recognition = _text(item.get("recognition"))
                if recognition_resolver is not None:
                    try:
                        resolved = _text(recognition_resolver(algo_type, item))
                    except Exception:  # noqa: BLE001 - 解析失败不应中断导出
                        logging.debug("历史库存档识别文本解析失败", exc_info=True)
                        resolved = ""
                    if not resolved:
                        skipped_no_text += 1
                        continue
                    recognition = normalize_recognition_for_store(resolved)
                items.append(
                    {
                        "stationSN": station_sn,
                        "pointCode": point_code,
                        "recognition": recognition,
                        "auditStatus": audit_status,
                    }
                )
        if skipped_no_text:
            logging.info(
                "历史库存档跳过 %d 条：这些点位拿不到 detail 识别文本，不写入占位值",
                skipped_no_text,
            )
        return self.upsert_many(
            items,
            updated_at=updated_at,
            only_if_newer=only_if_newer,
        )


def find_metadata_value(value: Any, target_key: str) -> str:
    target_key = target_key.casefold()

    def walk(node: Any) -> str:
        if isinstance(node, dict):
            for key, child in node.items():
                if str(key).casefold() == target_key and child is not None:
                    text = _text(child)
                    if text:
                        return text
                found = walk(child)
                if found:
                    return found
        elif isinstance(node, list):
            for child in node:
                found = walk(child)
                if found:
                    return found
        return ""

    return walk(value)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


# === patch-history-recognition-match ===
# 含 detail_*.zip 的包，accuracy.json 的 recognition 常常只是占位符（如 ok / 空），
# 真实识别文本来自 detail.json（「第N个目标:xxx」/「1.xxx」）。
# 口径统一为「去前缀后的结果文本」（strip_result_prefixes）：
#   - 写入历史库前先归一（normalize_recognition_for_store），库里不存前缀；
#   - 匹配时两侧都归一后比较；detail 包额外要求只认 detail 文本（strict_key），
#     绝不拿 accuracy.json 的占位值去比对，避免「数据已变却沿用旧结论」。
_TARGET_SEGMENT_RE = re.compile(
    r"^[{\[（(]?\s*第\s*\d+\s*个目标\s*[:：]\s*(.+?)\s*[}\]）)]?$"
)
_TARGET_SPLIT_RE = re.compile(r"\s*[,，、;；]\s*")
# 识别结果前面的序号（「1.正常」「2、合闸」）。要求序号后紧跟非数字，
# 避免把「00.00」「1.5」这类读数误当成序号剥掉。
_ENUM_PREFIX_RE = re.compile(r"^\d{1,2}\s*[.．、,，)）:：]\s*(?=\D)")
# 不同算法版本/不同轮次对「无异常」的写法，视为同一结果。
_NORMAL_ALIASES = {"正常", "未发现异常", "无异常", "没有异常", "一切正常"}
_NORMAL_MARKER = "\x00normal"


def _compact_text(value: Any) -> str:
    """NFKC 归一（全角转半角）后去掉全部空白并统一大小写，用于比较。"""
    text = _text(value)
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", "", text).casefold()


def mask_target_prefix_for_match(value: Any) -> str:
    """把「第1个目标:红灯亮」压成「红灯亮」，多目标文本逐段处理。"""
    text = _text(value)
    if not text:
        return ""
    parts: list[str] = []
    for segment in _TARGET_SPLIT_RE.split(text):
        segment = segment.strip()
        if not segment:
            continue
        matched = _TARGET_SEGMENT_RE.match(segment)
        parts.append(matched.group(1) if matched else segment)
    return ", ".join(parts) if parts else text


def strip_result_prefixes(value: Any) -> str:
    """去掉结果文本的自由前缀，保留原措辞（写入历史库与匹配共用同一口径）。

    逐段处理，依次剥掉：
    - 「第N个目标:」/「{第N个目标:…}」；
    - 段首序号「1.」「1、」「1:」「1）」（序号后必须是非数字，「00.00」「1.5」不动）。
    判断词本身保留，例如「1.其他型分合指示: 合」只去掉「1.」。
    """
    text = _text(value)
    if not text:
        return ""
    parts: list[str] = []
    for segment in _TARGET_SPLIT_RE.split(text):
        segment = segment.strip().strip("{}[]（）() ").strip()
        if not segment:
            continue
        matched = _TARGET_SEGMENT_RE.match(segment)
        if matched:
            segment = matched.group(1).strip()
        segment = _ENUM_PREFIX_RE.sub("", segment).strip()
        if segment:
            parts.append(segment)
    return ", ".join(parts) if parts else text


def normalize_recognition_for_store(value: Any) -> str:
    """历史库写入口径：去前缀 + 压缩空白，中文原样保留。

    例：「第1个目标:无压板」→「无压板」；「1.无压板, 2.柜门关闭」→「无压板, 柜门关闭」。
    """
    text = strip_result_prefixes(value)
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _recognition_match_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    compact = _compact_text(strip_result_prefixes(value))
    if not compact:
        return keys
    keys.add(compact)
    if compact in _NORMAL_ALIASES:
        keys.add(_NORMAL_MARKER)
    return keys


def _recognition_matches(record_value: Any, candidates: list[str]) -> bool:
    stored_keys = _recognition_match_keys(record_value)
    if not stored_keys:
        # 历史值本身为空时，只与空结果匹配（保持原有行为）
        return not any(_text(candidate) for candidate in candidates)
    for candidate in candidates:
        if stored_keys & _recognition_match_keys(candidate):
            return True
    return False


def _recognition_candidates(
    item: dict[str, Any],
    algo_type: str,
    resolver: Callable[[str, dict[str, Any]], list[str]] | None,
    *,
    include_raw: bool = True,
) -> list[str]:
    """比较用的识别文本候选。

    include_raw=False（detail 包）时不把 accuracy.json 的 recognition 纳入比较，
    只认 resolver 给出的 detail 显示文本。
    """
    values = [_text(item.get("recognition"))] if include_raw else []
    if resolver is not None:
        try:
            extra = resolver(algo_type, item) or []
        except Exception:  # noqa: BLE001 - 历史匹配失败不应中断审核
            logging.debug("识别文本候选解析失败", exc_info=True)
            extra = []
        if isinstance(extra, str):
            extra = [extra]
        values.extend(_text(value) for value in extra)
    return values
# === /patch-history-recognition-match ===


def _valid_station_sn(station_sn: str) -> bool:
    return bool(station_sn) and station_sn.casefold() != "testcode"


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row[1])
        for row in connection.execute(
            f"PRAGMA table_info({_quote_identifier(table_name)})"
        ).fetchall()
    }


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
    }


def _is_station_table(connection: sqlite3.Connection, table_name: str) -> bool:
    return _table_columns(connection, table_name) == STATION_COLUMNS


def _audit_status(value: Any) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return value if value in (0, *VALID_AUDIT_STATUSES) else 0


def _recompute_statistic(statistic: dict[str, Any]) -> None:
    images = statistic.get("imagesData") or []
    total = len(images)
    correct = sum(
        1 for item in images if isinstance(item, dict) and _audit_status(item.get("auditStatus")) == 1
    )
    inaccuracy = sum(
        1 for item in images if isinstance(item, dict) and _audit_status(item.get("auditStatus")) == 2
    )
    problem = sum(
        1 for item in images if isinstance(item, dict) and _audit_status(item.get("auditStatus")) == 3
    )
    detected = correct + inaccuracy

    statistic["pointTotal"] = total
    if "correct" in statistic:
        statistic["correct"] = correct
    if "inaccuracy" in statistic:
        statistic["inaccuracy"] = inaccuracy
    if "blur" in statistic:
        statistic["blur"] = problem
    if "accuracyRate" in statistic:
        statistic["accuracyRate"] = int(correct * 100 / detected) if detected else 0
    if "detectionRate" in statistic:
        statistic["detectionRate"] = int(detected * 100 / total) if total else 0
