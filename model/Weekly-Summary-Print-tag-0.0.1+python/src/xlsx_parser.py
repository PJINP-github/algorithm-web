from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd


def list_sheets(xlsx_path: Path) -> list[str]:
    xlsx_path = Path(xlsx_path)
    if not xlsx_path.is_file():
        raise FileNotFoundError(f"xlsx 不存在: {xlsx_path}")
    with pd.ExcelFile(xlsx_path) as book:
        return list(book.sheet_names)


def extract_sheet(src: Path, sheet_name: str, dst: Path) -> Path:
    """从多 sheet xlsx 拆出指定子表，另存为独立 xlsx。"""
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    df = pd.read_excel(src, sheet_name=sheet_name, dtype=object)
    df.to_excel(dst, sheet_name=sheet_name, index=False)
    return dst


def load_sheet(xlsx_path: Path, sheet_name: str) -> pd.DataFrame:
    xlsx_path = Path(xlsx_path)
    if not xlsx_path.is_file():
        raise FileNotFoundError(f"xlsx 不存在: {xlsx_path}")
    try:
        df = pd.read_excel(xlsx_path, sheet_name=sheet_name, dtype=object)
    except ValueError as exc:
        raise ValueError(f"未找到子表 {sheet_name!r}: {exc}") from exc
    return df.where(pd.notna(df), None)


def cell_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in ("nan", "none") else text
