#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-offline-disable-review-snapshot

关闭 H/M 模式旧审核快照（.review_state/*.json）。
通过 model/authority.yaml 的 Offline_Review.review_snapshot_enabled 控制，
默认 false（关闭）。开启（true）后恢复原有快照读写行为。

运行：
  python tools/upload/patch-offline-disable-review-snapshot.py --dry-run
  python tools/upload/patch-offline-disable-review-snapshot.py
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    cur = start.resolve()
    while cur != cur.parent:
        if (cur / "Cargo.toml").is_file() and (cur / "model").is_dir():
            return cur
        cur = cur.parent
    raise SystemExit(f"未找到项目根（含 Cargo.toml 和 model/）: {start}")


def read_text(path: Path) -> tuple[str, bool, str]:
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    return text, bom, nl


def write_text(path: Path, text: str, bom: bool, nl: str) -> None:
    data = text.replace("\r\n", "\n")
    if nl == "\r\n":
        data = data.replace("\n", "\r\n")
    payload = (b"\xef\xbb\xbf" if bom else b"") + data.encode("utf-8")
    path.write_bytes(payload)


def to_nl(s: str, nl: str) -> str:
    return s.replace("\r\n", "\n").replace("\n", nl)


def apply(
    path: Path,
    label: str,
    old: str,
    new: str,
    dry_run: bool,
    *,
    skip_if: str | None = None,
) -> None:
    text, bom, nl = read_text(path)
    if skip_if and skip_if in text:
        print(f"[SKIP] {path.name}: {label}（已存在 skip_if marker）")
        return
    old_n = to_nl(old, nl)
    new_n = to_nl(new, nl)
    if new_n in text:
        print(f"[SKIP] {path.name}: {label}（new 已存在）")
        return
    cnt = text.count(old_n)
    if cnt != 1:
        raise RuntimeError(
            f"{path.name}: [{label}] old 命中 {cnt} 次（应为 1）\n"
            f"  old = {old!r}"
        )
    text = text.replace(old_n, new_n, 1)
    if not dry_run:
        write_text(path, text, bom, nl)
    print(f"[OK] {path.name}: {label}")


def backup(path: Path, root: Path, tag: str) -> None:
    b = root / "tools" / "upload" / f".backup-{tag}-{datetime.now():%Y%m%d-%H%M%S}"
    t = b / path.relative_to(root)
    t.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, t)
    print(f"[BACKUP] {path.relative_to(root)} -> {t}")


def insert_yaml_line_after(
    path: Path,
    anchor_pattern: str,
    new_line: str,
    marker: str,
    dry_run: bool,
) -> None:
    """在第一个匹配 anchor_pattern 的行后插入 new_line。marker 用于幂等判断。"""
    text, bom, nl = read_text(path)
    if marker in text:
        print(f"[SKIP] {path.name}: 已存在 {marker}")
        return
    pattern = re.compile(anchor_pattern)
    matches = [i for i, line in enumerate(text.split(nl)) if pattern.match(line)]
    if len(matches) != 1:
        raise RuntimeError(
            f"{path.name}: anchor {anchor_pattern!r} 命中 {len(matches)} 次"
        )
    lines = text.split(nl)
    lines.insert(matches[0] + 1, new_line)
    if not dry_run:
        write_text(path, nl.join(lines), bom, nl)
    print(f"[OK] {path.name}: 在 {anchor_pattern} 后插入 {new_line.strip()}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    root = Path(args.root) if args.root else find_root(Path(__file__).resolve().parent)
    model_dir = root / "model" / "Offline_Package_Organization-tag-0.0.12+python"
    authority = root / "model" / "authority.yaml"
    inter = model_dir / "interactive_mode.py"
    for p in (authority, inter):
        if not p.is_file():
            print(f"[ERROR] 缺少文件: {p}", file=sys.stderr)
            return 1

    tag = "offline-disable-review-snapshot"
    if not args.dry_run:
        for p in (authority, inter):
            backup(p, root, tag)

    # ---------- 1) authority.yaml：在 recheck_wrong_and_problem 行后插入 ----------
    insert_yaml_line_after(
        authority,
        anchor_pattern=r"^\s{2}recheck_wrong_and_problem\s*:",
        new_line="  review_snapshot_enabled: false",
        marker="review_snapshot_enabled: false",
        dry_run=args.dry_run,
    )

    # ---------- 2) 新增 load_authority_review_snapshot_enabled ----------
    apply(
        inter,
        "新增 load_authority_review_snapshot_enabled",
        "def _luminance(hex_color: str) -> float:",
        "def load_authority_review_snapshot_enabled(model_root: Path) -> bool:\n"
        '    """从 model/authority.yaml 读取 Offline_Review.review_snapshot_enabled。默认 False（关闭）。"""\n'
        "    project_root = Path(model_root).resolve().parent.parent\n"
        '    authority_path = project_root / "model" / "authority.yaml"\n'
        "    if not authority_path.is_file():\n"
        "        return False\n"
        "    try:\n"
        "        import yaml\n"
        '        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}\n'
        "    except Exception:\n"
        "        return False\n"
        "    if not isinstance(data, dict):\n"
        "        return False\n"
        '    block = data.get("Offline_Review") or {}\n'
        "    if not isinstance(block, dict):\n"
        "        return False\n"
        '    value = block.get("review_snapshot_enabled")\n'
        "    if isinstance(value, bool):\n"
        "        return value\n"
        "    if isinstance(value, str):\n"
        '        return value.strip().lower() in ("y", "yes", "true", "1")\n'
        "    return False\n"
        "\n"
        "\n"
        "def _luminance(hex_color: str) -> float:",
        args.dry_run,
    )

    # ---------- 3) ReviewSessionOptions 增加字段 ----------
    apply(
        inter,
        "ReviewSessionOptions 增加字段",
        "    recheck_wrong_and_problem: bool = False\n"
        "\n"
        "    def session_kwargs(self) -> dict[str, Any]:",
        "    recheck_wrong_and_problem: bool = False\n"
        "    review_snapshot_enabled: bool = False\n"
        "\n"
        "    def session_kwargs(self) -> dict[str, Any]:",
        args.dry_run,
    )

    # ---------- 4) session_kwargs 传字段 ----------
    apply(
        inter,
        "session_kwargs 传字段",
        '            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,\n'
        "        }",
        '            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,\n'
        '            "review_snapshot_enabled": self.review_snapshot_enabled,\n'
        "        }",
        args.dry_run,
    )

    # ---------- 5) ReviewSession.__init__ 签名 ----------
    apply(
        inter,
        "ReviewSession.__init__ 签名",
        "        recheck_wrong_and_problem: bool = False,\n"
        "    ) -> None:",
        "        recheck_wrong_and_problem: bool = False,\n"
        "        review_snapshot_enabled: bool = False,\n"
        "    ) -> None:",
        args.dry_run,
    )

    # ---------- 6) 保存字段 ----------
    apply(
        inter,
        "ReviewSession 保存字段",
        "        self.recheck_wrong_and_problem = bool(recheck_wrong_and_problem)",
        "        self.recheck_wrong_and_problem = bool(recheck_wrong_and_problem)\n"
        "        self.review_snapshot_enabled = bool(review_snapshot_enabled)",
        args.dry_run,
    )

    # ---------- 7) state_dir mkdir 条件化 ----------
    apply(
        inter,
        "state_dir mkdir 条件化",
        "        self.state_path = self._build_state_path()\n"
        "        self.state_dir.mkdir(parents=True, exist_ok=True)",
        "        self.state_path = self._build_state_path()\n"
        "        if self.review_snapshot_enabled:\n"
        "            self.state_dir.mkdir(parents=True, exist_ok=True)",
        args.dry_run,
    )

    # ---------- 8) _persist_state 跳过写快照 ----------
    apply(
        inter,
        "_persist_state 跳过写快照",
        "    def _persist_state(self) -> None:\n"
        "        payload = {",
        "    def _persist_state(self) -> None:\n"
        "        if not self.review_snapshot_enabled:\n"
        "            return\n"
        "        payload = {",
        args.dry_run,
    )

    # ---------- 9) _restore_state 跳过读快照 ----------
    apply(
        inter,
        "_restore_state 跳过读快照",
        "    def _restore_state(self) -> bool:\n"
        "        if not self.state_path.is_file():",
        "    def _restore_state(self) -> bool:\n"
        "        if not self.review_snapshot_enabled or not self.state_path.is_file():",
        args.dry_run,
    )

    # ---------- 10) run_interactive_mode 读取配置 ----------
    apply(
        inter,
        "run_interactive_mode 读取配置",
        "    recheck_wrong_and_problem = load_authority_recheck_wrong_problem(\n"
        "        Path(__file__).resolve().parent\n"
        "    )\n"
        "    raise_process_priority()",
        "    recheck_wrong_and_problem = load_authority_recheck_wrong_problem(\n"
        "        Path(__file__).resolve().parent\n"
        "    )\n"
        "    review_snapshot_enabled = load_authority_review_snapshot_enabled(\n"
        "        Path(__file__).resolve().parent\n"
        "    )\n"
        "    raise_process_priority()",
        args.dry_run,
    )

    # ---------- 11) state_dir 准备条件化 ----------
    apply(
        inter,
        "state_dir 准备条件化",
        "    if state_dir is not None:\n"
        "        try:\n"
        "            state_dir = Path(state_dir)",
        "    if state_dir is not None and review_snapshot_enabled:\n"
        "        try:\n"
        "            state_dir = Path(state_dir)",
        args.dry_run,
    )

    # ---------- 12) ReviewSessionOptions 构造传字段 ----------
    apply(
        inter,
        "ReviewSessionOptions 构造传字段",
        "        recheck_wrong_and_problem=recheck_wrong_and_problem,",
        "        recheck_wrong_and_problem=recheck_wrong_and_problem,\n"
        "        review_snapshot_enabled=review_snapshot_enabled,",
        args.dry_run,
    )

    print(
        "\n完成。开关默认 false（关闭快照）。重启服务后生效；"
        "如需恢复旧快照读写，将 authority.yaml 中 "
        "Offline_Review.review_snapshot_enabled 改为 true。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())