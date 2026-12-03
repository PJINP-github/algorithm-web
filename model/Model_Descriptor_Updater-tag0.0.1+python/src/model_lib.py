"""通用工具：配置、路径、文件分类、锚点扫描、版本号提取。"""
from __future__ import annotations

import os
import json
import re
from pathlib import Path
from typing import Any

import yaml

_MODEL_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_PATH = _MODEL_ROOT / "config.yaml"

MANIFEST_NAME = "_portal_file_manifest.json"
ANCHOR_DEF_RE = re.compile(
    r"^(?P<indent>\s*)(?P<key>[\w\-.]+)\s*:\s*&(?P<anchor>\w+)\s+(?P<value>\S.*?)\s*$",
    re.MULTILINE,
)

_DEFAULT_CONFIG: dict[str, Any] = {
    "model_file_suffixes": [".pt", ".om"],
    "model_descriptor_name": "model_descriptor.yaml",
    "output_yaml_name": "model_descriptor_updated.yaml",
    "output_folder_prefix": "model_descriptor_pack",
    "ambiguous_substring": "",
    "ambiguous_role_param": "fhzcn_role",
    "ambiguous_anchors": [],
    "ambiguous_max_imports": 2,
    "Algorithm_Order": [],
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    raw: dict[str, Any] = {}
    if _CONFIG_PATH.exists():
        with _CONFIG_PATH.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    return _deep_merge(_DEFAULT_CONFIG, raw)


def normalize_path(raw: Any) -> Path | None:
    if raw is None:
        return None
    s = str(raw).strip().strip('"').strip("'")
    if not s:
        return None
    p = Path(s)
    if p.exists():
        return p
    if os.name == "posix" and "\\" in s:
        alt = Path(s.replace("\\", "/"))
        if alt.exists():
            return alt
    return p


def strip_model_suffix(name: str, suffixes: list[str]) -> str:
    lower = name.lower()
    for suf in suffixes:
        s = str(suf).lower()
        if not s:
            continue
        if lower.endswith(s):
            return name[: -len(suf)]
    return name


def extract_version(name: str, suffixes: list[str]) -> str:
    stem = strip_model_suffix(name, suffixes)
    for i in range(len(stem) - 1, -1, -1):
        if stem[i] in "-+_":
            return stem[i + 1 :]
    return stem


def is_model_file(name: str, suffixes: list[str]) -> bool:
    lower = name.lower()
    return any(lower.endswith(str(s).lower()) for s in suffixes if str(s))


def safe_filename(name: str) -> str:
    bad = '<>:"/\\|?*\n\r\t'
    out = "".join("_" if c in bad else c for c in str(name))
    return out.strip().strip(".") or "output"


def detect_has_anchors(yaml_text: str) -> bool:
    return "&" in yaml_text


def pick_latest_model(models: list[Path], substring: str) -> Path | None:
    if not substring:
        return None
    matched: list[tuple[float, Path]] = []
    for m in models:
        try:
            if substring not in m.name:
                continue
            # === patch-model-descriptor-updater-v2 ===
            # 清单虚拟文件（未上传内容）：mtime 视为 0，真实文件优先。
            if m.is_file():
                mtime = m.stat().st_mtime
            else:
                mtime = 0.0
            matched.append((mtime, m))
        except OSError:
            continue
    if not matched:
        return None
    matched.sort(key=lambda item: item[0], reverse=True)
    return matched[0][1]


def find_models_by_substring(models: list[Path], substring: str) -> list[Path]:
    if not substring:
        return []
    return [m for m in models if substring in m.name]


def scan_anchor_definitions(yaml_text: str) -> list[tuple[str, str]]:
    return [
        (m.group("anchor"), m.group("value").strip())
        for m in ANCHOR_DEF_RE.finditer(yaml_text)
    ]


def iter_entry_substrings(entry: dict[str, Any]):
    pipelines = entry.get("pipelines")
    if isinstance(pipelines, dict):
        for idx, value in pipelines.items():
            sub = None
            if isinstance(value, dict):
                sub = value.get("substring")
            elif isinstance(value, str):
                sub = value
            if sub:
                yield (str(idx), str(sub))
        return
    single = entry.get("substring")
    if single:
        yield (None, str(single))


def iter_all_substrings(algorithm_order: list[dict[str, Any]]):
    for entry in algorithm_order or []:
        for idx, sub in iter_entry_substrings(entry):
            yield (entry, idx, sub)


def detect_ambiguous_substrings(
    yaml_text: str, algorithm_order: list[dict[str, Any]]
) -> list[tuple[str, list[str]]]:
    anchor_defs = scan_anchor_definitions(yaml_text)
    if not anchor_defs:
        return []

    seen: set[str] = set()
    result: list[tuple[str, list[str]]] = []
    for _entry, _idx, sub in iter_all_substrings(algorithm_order):
        if not sub or sub in seen:
            continue
        seen.add(sub)
        matched = [name for name, value in anchor_defs if sub in value]
        if len(matched) > 1:
            result.append((sub, matched))
    return result


def scan_inputs(
    folder: Path, config: dict[str, Any]
) -> tuple[Path | None, list[Path]]:
    suffixes = list(config.get("model_file_suffixes") or [])
    target_name = str(
        config.get("model_descriptor_name") or "model_descriptor.yaml"
    ).lower()
    yaml_path: Path | None = None
    models: list[Path] = []
    try:
        candidates = sorted(folder.rglob("*"))
    except OSError:
        candidates = []
    for item in candidates:
        if not item.is_file():
            continue
        name_lower = item.name.lower()
        if name_lower == target_name and yaml_path is None:
            yaml_path = item
        elif is_model_file(item.name, suffixes):
            models.append(item)
    # === patch-model-descriptor-updater-v2 ===
    # 模型文件不再上传内容；前端把文件名写入 _portal_file_manifest.json。
    # 这里读清单，把每个模型文件名包装为"虚拟 Path"参与替换。
    for manifest in folder.rglob(MANIFEST_NAME):
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            continue
        for entry in files:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name or not is_model_file(name, suffixes):
                continue
            virtual_path = manifest.parent / name
            models.append(virtual_path)
        break  # 只处理第一个清单
    return yaml_path, models


def list_folder_contents(folder: Path, limit: int = 60) -> list[str]:
    try:
        items = sorted(folder.rglob("*"))
    except OSError:
        return []
    out: list[str] = []
    for p in items[:limit]:
        try:
            out.append(str(p.relative_to(folder)))
        except ValueError:
            out.append(str(p))
    return out


# === patch-model-descriptor-updater-v1 ===
import hashlib
import sqlite3
from datetime import datetime, timedelta


def sha256_file(path: Path) -> str:
    """计算文件 SHA-256 十六进制摘要。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_hash_db_path(project_root: Path, config: dict) -> Path:
    """哈希数据库路径：<project_root>/sources/database/<hash_db_name>。"""
    db_name = str(config.get("hash_db_name") or "model_file_hash.db")
    db_dir = project_root / "sources" / "database"
    db_dir.mkdir(parents=True, exist_ok=True)
    return db_dir / db_name


def open_hash_db(db_path: Path):
    """打开（或创建）哈希数据库并建表。"""
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS model_file_hash ("
        "hash TEXT PRIMARY KEY,"
        "file_name TEXT NOT NULL,"
        "first_seen_at TEXT NOT NULL,"
        "last_seen_at TEXT NOT NULL,"
        "hit_count INTEGER NOT NULL DEFAULT 1"
        ")"
    )
    return conn


def prune_hash_db(conn, retention_days: int, log) -> int:
    """删除 last_seen_at 超过保留天数的记录。"""
    if retention_days <= 0:
        return 0
    cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
    cur = conn.execute("DELETE FROM model_file_hash WHERE last_seen_at < ?", (cutoff,))
    deleted = cur.rowcount or 0
    if deleted > 0:
        log(f"[info] 哈希表清理：删除 {deleted} 条超过 {retention_days} 天的记录")
    return deleted


def dedupe_models_with_hash(model_files, hash_conn, suffixes, log):
    """按 SHA-256 去重。

    返回 (models_for_replace, models_to_copy)：
      - models_for_replace：用于 yaml 替换的模型列表
      - models_to_copy   ：需要复制到输出 pack_dir 的模型列表

    规则：
      1. 任务内：同 hash 多文件，保留 mtime 最新的作为代表；其余丢弃（不进列表）。
      2. 跨批次：代表文件的 hash 若在 db 里（历史已出现），加入 models_for_replace，
         但不加入 models_to_copy，只更新 last_seen_at / hit_count。
    """
    if not model_files:
        return [], []
    hashable_suffixes = {s.lower() for s in suffixes if s.lower() in (".pt", ".om")}
    hashable = [f for f in model_files if f.suffix.lower() in hashable_suffixes]
    non_hashable = [f for f in model_files if f.suffix.lower() not in hashable_suffixes]

    file_hashes = {}
    for f in hashable:
        try:
            file_hashes[f] = sha256_file(f)
        except Exception as e:
            log(f"[warn] 无法计算哈希 {f.name}：{e}")
            non_hashable.append(f)

    groups = {}
    for f, h in file_hashes.items():
        groups.setdefault(h, []).append(f)

    representatives = {}
    for h, files in groups.items():
        if len(files) == 1:
            representatives[h] = files[0]
            continue
        files_sorted = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)
        representatives[h] = files_sorted[0]
        for f in files_sorted[1:]:
            log(f"[skip] 任务内重复：{f.name} 与 {files_sorted[0].name} 同哈希，跳过")

    models_for_replace = list(non_hashable)
    models_to_copy = list(non_hashable)
    now = datetime.now().isoformat(timespec="seconds")
    for h, rep in representatives.items():
        models_for_replace.append(rep)
        in_db = False
        if hash_conn is not None:
            row = hash_conn.execute(
                "SELECT file_name FROM model_file_hash WHERE hash = ?", (h,)
            ).fetchone()
            if row is not None:
                in_db = True
                hash_conn.execute(
                    "UPDATE model_file_hash SET last_seen_at = ?, hit_count = hit_count + 1 WHERE hash = ?",
                    (now, h),
                )
                log(f"[skip] 跨批次重复：{rep.name} 与历史 {row[0]} 同哈希，不复制到输出")
        if not in_db:
            models_to_copy.append(rep)
            if hash_conn is not None:
                hash_conn.execute(
                    "INSERT INTO model_file_hash (hash, file_name, first_seen_at, last_seen_at, hit_count) VALUES (?, ?, ?, ?, 1)",
                    (h, rep.name, now, now),
                )
    return models_for_replace, models_to_copy


def find_attach_yaml(input_folder: Path, main_yaml_name: str, log):
    """找附加 yaml：排除主文件名，其余 .yaml/.yml 按字典序取第一个。"""
    candidates = []
    for item in sorted(input_folder.rglob("*")):  # patch: 递归查找
        if not item.is_file():
            continue
        if item.name == main_yaml_name:
            continue
        if item.suffix.lower() not in (".yaml", ".yml"):
            continue
        candidates.append(item)
    if not candidates:
        return None
    if len(candidates) > 1:
        names = ", ".join(c.name for c in candidates)
        log(f"[warn] 发现多个候选附加 yaml，只使用字典序第一个：{candidates[0].name}（候选：{names}）")
    return candidates[0]


def load_attach_yaml(path: Path, log) -> dict:
    """加载附加 yaml。顶层必须是映射，否则返回空 dict。"""
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        log(f"[warn] 附加 yaml {path.name} 顶层不是映射，忽略")
        return {}
    return data


# === patch-model-descriptor-updater-v2 ===
