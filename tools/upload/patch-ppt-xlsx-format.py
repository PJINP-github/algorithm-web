#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-ppt-xlsx-format.py

结项 PPT（Project_Closing_PPT）两处修正：

1. 数据源不够智能
   原逻辑只按 config.yaml 的 xlsxway 取“修改时间最新”的 xlsx，指向的是
   model/Weekly-Report-Print-*/date_review/portal_data/... 的老副本。
   改为优先取周报模型当前工作目录（Rust 写入 sources/produced/weekly/<user>/work）
   里的 result-2.xlsx，站点匹配优先、其次当前用户、再其次最新；xlsxway 仅作兜底。

2. 数字被 Excel 转成数值后显示成小数
   单元格原为文本 '85%'，用户用“转换为数字”或在 Excel 里另存后变成 0.85（数值 +
   百分比格式），image_generator._fmt 直接 str() 就渲染成 0.85；同理 8.0 → '8.0'。
   新增 data_loader.format_cell()，按列语义（XX率 → 百分比，其余 → 整数/千分位）
   把 '85%' / 0.85 / 85 / '8' / 8.0 / '-' 统一还原成原来的写法。

用法：
    python patch-ppt-xlsx-format.py --dry-run   # 只检查匹配
    python patch-ppt-xlsx-format.py             # 正式写入（自动备份）
"""
from __future__ import annotations

import argparse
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
MODEL = ROOT / "model" / "Project_Closing_PPT-tag0.0.1+python"
DATA_LOADER = MODEL / "src" / "data_loader.py"
IMAGE_GEN = MODEL / "src" / "image_generator.py"
PPT_GEN = MODEL / "src" / "ppt_generator.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"


# ---------------------------------------------------------------------------
# 1. data_loader.py：新增 format_cell()
# ---------------------------------------------------------------------------

DL_IMPORT_OLD = """from __future__ import annotations

from typing import Any, Iterable

import openpyxl
"""

DL_IMPORT_NEW = """from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

import openpyxl
"""

DL_TO_INT_OLD = '''def to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().replace(",", "")
    if not s or s in {"-", "—"}:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None
'''

DL_FORMATTER = '''

_PLACEHOLDER_TEXTS = {"-", "—", "N/A", "na", "NA"}


def is_percent_column(header: Any) -> bool:
    """列名形如 XX率 或含“百分比”时按百分比展示。"""
    name = str(header or "").strip()
    return name.endswith("率") or "百分比" in name


def _pct_text(value: float) -> str:
    v = value * 100.0 if 0.0 < value <= 1.0 else value
    if abs(v - round(v)) < 1e-9:
        return f"{int(round(v))}%"
    return f"{v:.2f}".rstrip("0").rstrip(".") + "%"


def _num_text(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def format_cell(header: Any, value: Any) -> str:
    """把单元格的各种存储形态统一成与原始表格一致的展示文本。

    兼容 Excel 把数字存成文本、以及用户“转换为数字”后的数值形态：
    '85%' / 0.85 / 85 都还原成 85%；'8' / 8.0 / 8 都还原成 8。
    """
    if value is None or isinstance(value, bool):
        return "-"
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")

    percent = is_percent_column(header)
    if isinstance(value, (int, float)):
        return _pct_text(float(value)) if percent else _num_text(float(value))

    text = str(value).strip()
    if not text:
        return "-"
    if text in _PLACEHOLDER_TEXTS or text.endswith("%"):
        return text
    try:
        number = float(text)
    except ValueError:
        return text
    if percent:
        return _pct_text(number)
    return _num_text(number) if number.is_integer() else text


def xlsx_contains_station(xlsx_path: str, keyword: str) -> bool:
    """只读扫描“站点”列判断是否包含关键词；任何异常都按不匹配处理。"""
    kw = str(keyword or "").strip()
    if not kw:
        return False
    try:
        wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
    except Exception:
        return False
    try:
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            return False
        names = [str(h).strip() if h is not None else "" for h in header]
        if "站点" not in names:
            return False
        idx = names.index("站点")
        for row in rows:
            if idx < len(row) and kw in str(row[idx] or ""):
                return True
        return False
    except Exception:
        return False
    finally:
        wb.close()
'''

# ---------------------------------------------------------------------------
# 2. image_generator.py：表格图改用 format_cell()
# ---------------------------------------------------------------------------

IG_IMPORT_OLD = """from pathlib import Path
from typing import Any, Iterable
"""

IG_IMPORT_NEW = """from pathlib import Path
from typing import Any, Iterable

from .data_loader import format_cell
"""

IG_ROW_OLD = """        line = [_fmt(row.get(c)) for c in _TABLE_COLUMNS]
"""

IG_ROW_NEW = """        line = [format_cell(c, row.get(c)) for c in _TABLE_COLUMNS]
"""

IG_FMT_OLD = '''    plt.close(fig)
    return output_path


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    return str(value)
'''

IG_FMT_NEW = '''    plt.close(fig)
    return output_path


# 单元格展示文本统一由 data_loader.format_cell 生成，这里不再保留本地 _fmt
'''

# ---------------------------------------------------------------------------
# 3. ppt_generator.py：数据源优先级
# ---------------------------------------------------------------------------

PG_IMPORT_OLD = """from .data_loader import (
    filter_by_station,
    load_rows,
    normalize_percent,
    to_int,
)
"""

PG_IMPORT_NEW = """from .data_loader import (
    filter_by_station,
    load_rows,
    normalize_percent,
    to_int,
    xlsx_contains_station,
)
"""

PG_ROOT_OLD = """# 本地模式下的默认项目根目录（模型目录的上级的上级，即 .../model/<X>/ -> 项目根）
_DEFAULT_PROJECT_ROOT = _MODEL_ROOT.parent.parent
"""

PG_ROOT_NEW = '''# 本地模式下的默认项目根目录（模型目录的上级的上级，即 .../model/<X>/ -> 项目根）
_DEFAULT_PROJECT_ROOT = _MODEL_ROOT.parent.parent

# 周报模型（Weekly-Report-Print）的实时数据目录，Rust 写入 sources/produced/weekly/<user>/work
_WEEKLY_WORK_GLOBS = (
    "sources/produced/weekly/{user}/work/result-2.xlsx",
    "sources/produced/weekly/*/work/result-2.xlsx",
)
'''

PG_RESOLVE_OLD = '''def _resolve_config_xlsx(
    config: dict[str, Any], project_root: Path | None = None
) -> Path | None:
    """从 config.yaml 的 xlsxway 中选出存在且修改时间最新的 xlsx。"""
    items = config.get("xlsxway") or []
    if isinstance(items, str):
        items = [items]

    base = project_root if project_root else _DEFAULT_PROJECT_ROOT

    candidates: list[tuple[float, Path]] = []
    for raw in items:
        p = _normalize_path(raw, base)
        if p is None:
            continue
        try:
            if p.exists() and p.is_file():
                candidates.append((p.stat().st_mtime, p))
        except OSError:
            continue

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]
'''

PG_RESOLVE_NEW = '''def _glob_files(base: Path, pattern: str) -> list[Path]:
    """按相对 project_root 的模式展开文件；绝对模式直接展开。"""
    p = Path(pattern)
    try:
        if p.is_absolute():
            return [q for q in p.parent.glob(p.name) if q.is_file()]
        return [q for q in base.glob(pattern) if q.is_file()]
    except (OSError, ValueError):
        return []


def _pick(candidates: list[Path], username: str = "") -> Path | None:
    """优先当前登录用户的工作目录，其次修改时间最新。"""
    if not candidates:
        return None
    own_marker = f"/{username}/work/" if username else ""

    def sort_key(p: Path):
        own = 0 if own_marker and own_marker in p.as_posix() else 1
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (own, -mtime)

    return sorted(candidates, key=sort_key)[0]


def _station_matched(paths: list[Path], station_name: str) -> list[Path]:
    if not station_name:
        return []
    return [p for p in paths if xlsx_contains_station(str(p), station_name)]


def _resolve_config_xlsx(
    config: dict[str, Any],
    project_root: Path | None = None,
    station_name: str = "",
) -> Path | None:
    """从 config.yaml 的 xlsxway 中选出可用 xlsx：站点匹配优先，其次修改时间最新。"""
    items = config.get("xlsxway") or []
    if isinstance(items, str):
        items = [items]

    base = project_root if project_root else _DEFAULT_PROJECT_ROOT

    candidates: list[Path] = []
    for raw in items:
        p = _normalize_path(raw, base)
        if p is None:
            continue
        try:
            if p.exists() and p.is_file():
                candidates.append(p)
        except OSError:
            continue

    if not candidates:
        return None
    return _pick(_station_matched(candidates, station_name) or candidates)


def _resolve_source_xlsx(
    config: dict[str, Any],
    project_root: Path | None,
    station_name: str = "",
    username: str = "",
) -> tuple[Path | None, str]:
    """选出数据源：周报工作目录优先，config.xlsxway 兜底。"""
    base = project_root if project_root else _DEFAULT_PROJECT_ROOT

    work_files: list[Path] = []
    for pattern in _WEEKLY_WORK_GLOBS:
        for p in _glob_files(base, pattern.replace("{user}", username or "*")):
            if p not in work_files:
                work_files.append(p)

    if work_files:
        matched = _station_matched(work_files, station_name)
        chosen = _pick(matched, username) or _pick(work_files, username)
        if chosen is not None:
            label = "站点匹配" if matched else "最新"
            return chosen, f"周报工作目录（{label}）：{chosen}"

    legacy = _resolve_config_xlsx(config, project_root, station_name)
    if legacy is not None:
        return legacy, f"config.xlsxway：{legacy}"
    return None, ""
'''

PG_REQUEST_OLD = '''    else:
        cfg_xlsx = _resolve_config_xlsx(config, project_root)
        if cfg_xlsx is None:
            # 日志友好：列出配置里实际尝试过的候选路径
            tried = []
            for raw in config.get("xlsxway") or []:
                p = _normalize_path(raw, project_root)
                if p is not None:
                    tried.append(str(p))
            raise FileNotFoundError(
                "未上传 xlsx，且 config.yaml 的 xlsxway 中没有可用的 xlsx 文件；"
                f"已尝试：{tried}；project_root={project_root}"
            )
        xlsx_path = cfg_xlsx
        source_label = f"config.xlsxway：{xlsx_path}"
'''

PG_REQUEST_NEW = '''    else:
        username = str((request.get("user") or {}).get("username") or "").strip()
        cfg_xlsx, source_label = _resolve_source_xlsx(
            config, project_root, station_name, username
        )
        if cfg_xlsx is None:
            # 日志友好：列出配置里实际尝试过的候选路径
            tried = []
            for raw in config.get("xlsxway") or []:
                p = _normalize_path(raw, project_root)
                if p is not None:
                    tried.append(str(p))
            raise FileNotFoundError(
                "未上传 xlsx，且未在 sources/produced/weekly/*/work 与 "
                "config.yaml 的 xlsxway 中找到可用的 result-2.xlsx；"
                f"已尝试：{tried}；project_root={project_root}"
            )
        xlsx_path = cfg_xlsx
'''

PG_PRINT_OLD = '''    output_dir = Path(request["output_dir"])

    return _generate_core(
'''

PG_PRINT_NEW = '''    print(f"[数据源] {source_label}")

    output_dir = Path(request["output_dir"])

    return _generate_core(
'''

PG_LOCAL_OLD = '''    cfg_xlsx = _resolve_config_xlsx(config, project_root)
    if cfg_xlsx is not None:
        print(f"[config.xlsxway] 使用最新修改的文件：{cfg_xlsx}")
    else:
        print("[config.xlsxway] 未找到可用 xlsx；请手动输入路径。")

    raw = input(
        "请输入 xlsx 文件路径（可拖拽；留空则使用 config.yaml 中 xlsxway 的最新文件）："
    ).strip().strip('"').strip("'")
'''

PG_LOCAL_NEW = '''    cfg_xlsx, auto_label = _resolve_source_xlsx(config, project_root)
    if cfg_xlsx is not None:
        print(f"[自动选择] {auto_label}")
    else:
        print("[自动选择] 未找到可用 xlsx；请手动输入路径。")

    raw = input(
        "请输入 xlsx 文件路径（可拖拽；留空则使用自动选择的最新 result-2.xlsx）："
    ).strip().strip('"').strip("'")
'''

PG_LOCAL_FALLBACK_OLD = '''        if cfg_xlsx is None:
            print("未提供路径，且 config.xlsxway 中没有可用文件，退出。")
            return 1
        xlsx_path = cfg_xlsx
        source_label = f"config.xlsxway：{xlsx_path}"
'''

PG_LOCAL_FALLBACK_NEW = '''        if cfg_xlsx is None:
            print("未提供路径，且自动选择没有可用文件，退出。")
            return 1
        xlsx_path = cfg_xlsx
        source_label = auto_label
'''


PATCHES = [
    {"file": DATA_LOADER, "label": "data_loader 导入 datetime", "old": DL_IMPORT_OLD, "new": DL_IMPORT_NEW},
    {"file": DATA_LOADER, "label": "data_loader 新增 format_cell", "old": DL_TO_INT_OLD, "new": DL_TO_INT_OLD + DL_FORMATTER},
    {"file": IMAGE_GEN, "label": "image_generator 导入 format_cell", "old": IG_IMPORT_OLD, "new": IG_IMPORT_NEW},
    {"file": IMAGE_GEN, "label": "image_generator 表格行改用 format_cell", "old": IG_ROW_OLD, "new": IG_ROW_NEW},
    {"file": IMAGE_GEN, "label": "image_generator 删除废弃 _fmt", "old": IG_FMT_OLD, "new": IG_FMT_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 导入 xlsx_contains_station", "old": PG_IMPORT_OLD, "new": PG_IMPORT_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 新增周报工作目录常量", "old": PG_ROOT_OLD, "new": PG_ROOT_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 数据源解析改为工作目录优先", "old": PG_RESOLVE_OLD, "new": PG_RESOLVE_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 网页模式接入新解析", "old": PG_REQUEST_OLD, "new": PG_REQUEST_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 输出来源日志", "old": PG_PRINT_OLD, "new": PG_PRINT_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 本地模式接入新解析", "old": PG_LOCAL_OLD, "new": PG_LOCAL_NEW},
    {"file": PPT_GEN, "label": "ppt_generator 本地模式兜底提示", "old": PG_LOCAL_FALLBACK_OLD, "new": PG_LOCAL_FALLBACK_NEW},
]


# ---------------------------------------------------------------------------
# 工具函数（与 patch.py 一致：保留 BOM / 行尾，行级 rstrip 宽松匹配）
# ---------------------------------------------------------------------------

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


def replace_once(text: str, old: str, new: str) -> tuple[str, str]:
    if find_matches(text, new):
        return text, "already"
    matches = find_matches(text, old)
    if not matches:
        return text, "not_found"
    if len(matches) != 1:
        return text, f"count={len(matches)} (expect 1)"
    s, e = matches[0]
    return text[:s] + new + text[e:], "ok"


def main() -> int:
    ap = argparse.ArgumentParser(description="修正结项 PPT 数据源与数字格式")
    ap.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = ap.parse_args()

    print(f"[ROOT] {ROOT}")

    texts: dict[Path, tuple[str, bool, bool]] = {}
    for path in {p["file"] for p in PATCHES}:
        if not path.is_file():
            print(f"[ERROR] 文件不存在：{path}")
            return 1
        texts[path] = read_raw(path)

    applied = skipped = errors = 0
    changed: set[Path] = set()

    for p in PATCHES:
        path = p["file"]
        text, has_bom, has_crlf = texts[path]
        new_text, status = replace_once(text, p["old"], p["new"])
        if status == "ok":
            texts[path] = (new_text, has_bom, has_crlf)
            changed.add(path)
            print(f"[OK]   {path.name}: {p['label']}")
            applied += 1
        elif status == "already":
            print(f"[SKIP] {path.name}: {p['label']}（已应用）")
            skipped += 1
        else:
            print(f"[ERROR] {path.name}: {p['label']}（{status}）")
            errors += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁失败，未写入任何文件")
        return 1
    if applied == 0:
        print("[NOOP] 无变更")
        return 0
    if args.dry_run:
        print(f"[DRY] 全部匹配通过（{applied} 项待写入，{skipped} 项已应用），未写入")
        return 0

    for path in sorted(changed):
        backup(path)
        text, has_bom, has_crlf = texts[path]
        write_raw(path, text, has_bom, has_crlf)
        print(f"[WRITE] {path}")
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
