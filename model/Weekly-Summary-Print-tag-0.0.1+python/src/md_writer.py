from __future__ import annotations

from datetime import datetime
from typing import Any


def render_markdown(owner: str, sections: dict[str, list[str]], cfg: dict[str, Any]) -> str:
    titles = cfg.get("section_titles") or {}
    empty = cfg.get("empty_placeholder") or "（暂无）"

    lines = [f"# {owner} 周度汇总（{datetime.now():%Y-%m-%d}）", ""]
    for key in ("done", "found", "solved", "unresolved", "eta"):
        lines.append(f"## {titles.get(key) or key}")
        lines.append("")
        items = sections.get(key) or []
        if items:
            lines.extend(f"- {item}" for item in items)
        else:
            lines.append(empty)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_brief_markdown(owner: str, brief_lines: list[str]) -> str:
    """粗略表述：无标题、无标签，纯段落 + 编号列表。"""
    if not brief_lines:
        return "（暂无）\n"
    return "\n".join(brief_lines).rstrip() + "\n"


def output_filename(template: str, owner: str, when: datetime) -> str:
    return template.format(owner=owner, date=when.strftime("%Y%m%d"))
