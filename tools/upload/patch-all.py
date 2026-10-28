#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Patch (v4): catch TestCodePackageRejected by class name.

Root cause: `python rebuild_sources.py` loads the file as `__main__`, while
`interactive_mode.py`'s `from rebuild_sources import TestCodePackageRejected`
re-imports the file as module `rebuild_sources`. The two classes have the same
name but are different objects, so `except TestCodePackageRejected:` fails to
match; the exception falls through to `except Exception:` and prints a
traceback. Catch by `type(exc).__name__` instead.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path


def find_project_root(start: Path) -> Path:
    current = start.resolve()
    for parent in [current, *current.parents]:
        if (parent / "Cargo.toml").is_file() and (parent / "model").is_dir():
            return parent
    raise SystemExit(f"cannot locate project root: {start}")


ROOT = find_project_root(Path(__file__).resolve().parent)
TARGET = (
    ROOT
    / "model"
    / "Offline_Package_Organization-tag-0.0.12+python"
    / "rebuild_sources.py"
)


def backup(path: Path) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    root = ROOT / "tools" / "upload" / f".backup-testcode-block-v4-{stamp}"
    target = root / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(path.read_bytes())
    print(f"[BACKUP] {path.relative_to(ROOT)}")


def read_text(path: Path) -> tuple[str, str, bytes]:
    raw = path.read_bytes()
    bom = b""
    if raw.startswith(b"\xef\xbb\xbf"):
        bom = b"\xef\xbb\xbf"
        raw = raw[3:]
    newline = "\r\n" if b"\r\n" in raw else "\n"
    return raw.replace(b"\r\n", b"\n").decode("utf-8"), newline, bom


def write_text(path: Path, text: str, newline: str, bom: bytes) -> None:
    data = (
        text.replace("\n", newline).encode("utf-8")
        if newline != "\n"
        else text.encode("utf-8")
    )
    if bom:
        data = bom + data
    path.write_bytes(data)


NEW = '''        return 0
    except Exception as exc:
        # 注意：python rebuild_sources.py 时本文件以 __main__ 加载，
        # 而 interactive_mode 以 rebuild_sources 名字重复导入本模块，
        # 导致 TestCodePackageRejected 是不同 class 对象。
        # 因此用类名判断，不用 class 身份判断。
        if type(exc).__name__ == "TestCodePackageRejected":
            return 1
        logging.exception("处理失败")
        return 1'''

OLD_V3 = '''        return 0
    except TestCodePackageRejected:
        return 1
    except Exception:
        logging.exception("处理失败")
        return 1'''

OLD_V0 = '''        return 0
    except Exception:
        logging.exception("处理失败")
        return 1'''


def main() -> int:
    if not TARGET.is_file():
        print(f"[ERROR] target not found: {TARGET}", file=sys.stderr)
        return 1
    print(f"[ROOT] {ROOT}")
    print(f"[TARGET] {TARGET.relative_to(ROOT)}")
    text, newline, bom = read_text(TARGET)

    if NEW in text:
        print("[SKIP] already fixed (class-name check present)")
        return 0

    backup(TARGET)

    if OLD_V3 in text:
        print("[OK] v3-applied -> class-name check")
        text = text.replace(OLD_V3, NEW, 1)
        write_text(TARGET, text, newline, bom)
        return 0

    count = text.count(OLD_V0)
    if count == 1:
        print("[OK] v0/v1/v2 -> class-name check")
        text = text.replace(OLD_V0, NEW, 1)
        write_text(TARGET, text, newline, bom)
        return 0
    if count > 1:
        print(f"[ERROR] OLD_V0 matched {count} times, ambiguous", file=sys.stderr)
        return 1

    print("[ERROR] cannot locate the except block in main()", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())