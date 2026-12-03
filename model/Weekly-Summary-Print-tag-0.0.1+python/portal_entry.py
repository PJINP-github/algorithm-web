#!/usr/bin/env python3
"""周报汇总入口：从工作计划 xlsx 生成 Markdown。"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.md_writer import output_filename, render_brief_markdown, render_markdown
from src.summary import (
    build_brief_lines,
    build_sections,
    filter_by_owner,
    filter_by_window,
)
from src.xlsx_parser import extract_sheet, list_sheets, load_sheet


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request-file", required=True)
    return parser.parse_args()


def load_config(model_root: Path) -> dict:
    import yaml
    path = model_root / "config.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"缺少 config.yaml: {path}")
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("summary") or {}


def resolve_source_xlsx(
    xlsx_path: Path, output_dir: Path, sheet_name: str, config: dict
) -> tuple[Path, list[str]]:
    """定位实际要读的 xlsx：多 sheet 且开启 auto_split 时先拆出工作计划.xlsx。"""
    sheets = list_sheets(xlsx_path)
    print(f"[summary] 输入 sheets={sheets}")

    if sheet_name not in sheets:
        raise ValueError(
            f"xlsx 中找不到子表 {sheet_name!r}，可用: {sheets}"
        )

    auto_split = bool(config.get("auto_split", True))
    if not auto_split:
        return xlsx_path, sheets

    split_name = str(config.get("split_filename") or f"{sheet_name}.xlsx")
    split_path = output_dir / split_name

    extract_sheet(xlsx_path, sheet_name, split_path)
    print(f"[summary] 已拆出子表 {sheet_name!r} -> {split_path}")
    return split_path, sheets


def run(request_path: Path) -> int:
    request = json.loads(request_path.read_text(encoding="utf-8"))
    model_root = Path(request["model_root"])
    output_dir = Path(request["output_dir"])
    result_path = Path(request["result_path"])
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path.parent.mkdir(parents=True, exist_ok=True)

    # 前端/authority.yaml 可能传 meeting / brief，
    # 也兼容旧的 generate / generate_brief。
    action_raw = str(request.get("action") or "meeting").strip().lower()
    if action_raw in ("meeting", "detailed", "generate", "generate_meeting"):
        action = "generate"
    elif action_raw in ("brief", "generate_brief", "summary"):
        action = "generate_brief"
    else:
        action = "generate"

    params = request.get("parameters") or {}
    user_info = request.get("user") or {}
    owner = str(user_info.get("owner") or params.get("owner") or "").strip()

    uploads = request.get("uploads") or {}
    xlsx_value = str(uploads.get("input_file") or request.get("input_path") or "").strip()

    config = load_config(model_root)
    allowed = list(config.get("allowed_owners") or [])
    if not owner:
        if not allowed:
            raise ValueError("未选择审核负责人")
        owner = allowed[0]
    if allowed and owner not in allowed:
        # yaml 映射的 owner 可能不在 Excel 白名单里，这里放宽：
        # 只警告，不阻断；仍按传入的 owner 过滤。
        print(f"[summary] 警告：owner={owner!r} 不在 allowed_owners={allowed}，继续执行")

    if not xlsx_value:
        raise ValueError("请先导入工作计划 xlsx")
    raw_xlsx = Path(xlsx_value)
    if not raw_xlsx.is_file():
        raise FileNotFoundError(f"xlsx 不存在: {raw_xlsx}")

    sheet_name = str(config.get("sheet_name") or "工作计划")
    filter_column = str(config.get("filter_column") or "审核负责人")

    effective_xlsx, _sheets = resolve_source_xlsx(
        raw_xlsx, output_dir, sheet_name, config
    )

    df = load_sheet(effective_xlsx, sheet_name)
    df = filter_by_owner(df, filter_column, owner)
    df = filter_by_window(
        df,
        list(config.get("date_columns") or []),
        int(config.get("week_window_days") or 0),
    )
    print(f"[summary] owner={owner} action={action} rows={len(df)}")

    extra_files: list[str] = []
    if effective_xlsx != raw_xlsx and effective_xlsx.parent == output_dir:
        extra_files.append(effective_xlsx.name)

    if action == "generate_brief":
        lines = build_brief_lines(df, config)
        markdown = render_brief_markdown(owner, lines)
        template = str(config.get("brief_output_template") or "粗略表述_{owner}_{date}.md")
        points = len(lines)
    else:
        sections = build_sections(df, config)
        markdown = render_markdown(owner, sections, config)
        template = str(config.get("output_template") or "会议表述_{owner}_{date}.md")
        points = sum(len(v) for v in sections.values())

    filename = output_filename(template, owner, datetime.now())
    output_file = output_dir / filename
    output_file.write_text(markdown, encoding="utf-8")
    print(f"[summary] wrote {output_file}")

    result_path.write_text(
        json.dumps(
            {
                "status": "completed",
                "summary": f"已生成 {filename}（{len(df)} 行，{points} 段）",
                "files": extra_files + [filename],
                "folders": [],
                "action": action,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0


def main() -> int:
    args = parse_args()
    request_path = Path(args.request_file)
    try:
        return run(request_path)
    except Exception as exc:
        traceback.print_exc()
        try:
            if request_path.is_file():
                request = json.loads(request_path.read_text(encoding="utf-8"))
                result_path = Path(request.get("result_path") or "")
                if str(result_path):
                    result_path.parent.mkdir(parents=True, exist_ok=True)
                    result_path.write_text(
                        json.dumps({"status": "failed", "summary": str(exc)},
                                   ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
