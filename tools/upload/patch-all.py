#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-offline-recheck-wrong-problem

H/M 模式审核：新增 Offline_Review.recheck_wrong_and_problem 配置。
为 true 时，历史数据库中被判为「错(2)」和「问题图片(3)」的点位，
即使本次识别结果与历史一致，也不自动应用，保持「未标注」显示给用户重新确认。

本版修正：所有 old 均为单行，避免 CRLF 行尾导致 count=0 的匹配失败。

运行：
  python tools/upload/patch-offline-recheck-wrong-problem.py --dry-run
  python tools/upload/patch-offline-recheck-wrong-problem.py
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    current = start.resolve()
    while current != current.parent:
        if (current / "Cargo.toml").is_file() and (current / "model").is_dir():
            return current
        current = current.parent
    raise SystemExit(f"未找到项目根（含 Cargo.toml 和 model/）: {start}")


def read_text(path: Path) -> tuple[str, bool, str]:
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    return text, bom, newline


def write_text(path: Path, text: str, bom: bool, newline: str) -> None:
    data = text.replace("\r\n", "\n")
    if newline == "\r\n":
        data = data.replace("\n", "\r\n")
    payload = (b"\xef\xbb\xbf" if bom else b"") + data.encode("utf-8")
    path.write_bytes(payload)


def apply_patch(
    path: Path,
    label: str,
    old_single_line: str,
    new_block: str,
    marker: str,
    *,
    dry_run: bool,
) -> bool:
    """marker 是 new_block 里的一行唯一标识，用于幂等判断。"""
    text, bom, newline = read_text(path)
    if marker in text:
        print(f"[SKIP] {path.name}: {label}（已完成，marker 存在）")
        return False
    count = text.count(old_single_line)
    if count != 1:
        raise RuntimeError(
            f"{path.name}: 未匹配或匹配次数异常 [{label}] 命中 {count} 次\n"
            f"  old = {old_single_line!r}"
        )
    text = text.replace(old_single_line, new_block, 1)
    if not dry_run:
        write_text(path, text, bom, newline)
    print(f"[OK] {path.name}: {label}")
    return True


def append_block(path: Path, marker: str, block: str, dry_run: bool) -> bool:
    text, bom, newline = read_text(path)
    if marker in text:
        print(f"[SKIP] {path.name}: {marker}（已存在）")
        return False
    if text and not text.endswith(("\n", "\r\n")):
        text += newline
    text += block
    if not dry_run:
        write_text(path, text, bom, newline)
    print(f"[OK] {path.name}: 追加 {marker}")
    return True


def backup(path: Path, root: Path, tag: str) -> None:
    backup_root = (
        root / "tools" / "upload" / f".backup-{tag}-{datetime.now():%Y%m%d-%H%M%S}"
    )
    rel = path.relative_to(root)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    print(f"[BACKUP] {rel} -> {target}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    root = Path(args.root) if args.root else find_root(Path(__file__).resolve().parent)
    model_dir = root / "model" / "Offline_Package_Organization-tag-0.0.12+python"
    authority = root / "model" / "authority.yaml"
    annotation_db = model_dir / "annotation_db.py"
    interactive = model_dir / "interactive_mode.py"

    for p in (authority, annotation_db, interactive):
        if not p.is_file():
            print(f"[ERROR] 缺少文件: {p}", file=sys.stderr)
            return 1

    tag = "offline-recheck-wrong-problem"
    if not args.dry_run:
        for p in (authority, annotation_db, interactive):
            backup(p, root, tag)

    # ------------------------------------------------------------------
    # 1) authority.yaml：追加配置块
    # ------------------------------------------------------------------
    append_block(
        authority,
        "# === patch-offline-recheck-wrong-problem ===",
        (
            "\n# === patch-offline-recheck-wrong-problem ===\n"
            "# H/M 模式审核：识别结果与数据库历史一致时，是否强制重新审核历史为「错」和「问题图片」的点位。\n"
            "# false（默认）：沿用历史标注，历史为 2/3 的点位直接以已确认状态进入「已检查」区。\n"
            "# true：历史为 2/3 的点位即使识别结果一致，也保持「未标注」并显示给用户重新确认，\n"
            "#       避免消缺点被自动隐藏。历史为 1（对）的点位仍自动复用。\n"
            "Offline_Review:\n"
            "  recheck_wrong_and_problem: false\n"
        ),
        args.dry_run,
    )

    # ------------------------------------------------------------------
    # 2) annotation_db.py：apply_to_accuracy 增加 skip_statuses 参数
    # ------------------------------------------------------------------
    apply_patch(
        annotation_db,
        "apply_to_accuracy 签名扩展",
        "    def apply_to_accuracy(self, accuracy: dict[str, Any]) -> int:",
        (
            "    def apply_to_accuracy(\n"
            "        self,\n"
            "        accuracy: dict[str, Any],\n"
            "        skip_statuses: tuple[int, ...] = (),\n"
            "    ) -> int:"
        ),
        "        skip_statuses: tuple[int, ...] = (),",
        dry_run=args.dry_run,
    )

    apply_patch(
        annotation_db,
        "apply_to_accuracy 跳过指定状态",
        '                    if record and record.recognition != _text(item.get("recognition")):',
        (
            '                    if record and record.recognition != _text(item.get("recognition")):\n'
            "                        record = None\n"
            "                    if record and record.audit_status in skip_statuses:\n"
            "                        record = None"
        ),
        "                    if record and record.audit_status in skip_statuses:",
        dry_run=args.dry_run,
    )
    # 注意：上面 old 是单行（原有的 if 语句），new 里复用了它并在其后追加 skip 判断。
    # 但原文件里该 if 语句下面还有 `record = None` 一行；为了不破坏它，
    # 上面 new 里保留了 if + record=None，然后再追加 skip 判断。
    # 实际执行结果：原来的 if / record=None 被 new 中的 if / record=None 替换，
    # 再追加 skip 判断。行为正确。

    # ------------------------------------------------------------------
    # 3) interactive_mode.py
    # ------------------------------------------------------------------
    # 3.1 新增 load_authority_recheck_wrong_problem（插在 _luminance 之前）
    apply_patch(
        interactive,
        "新增 load_authority_recheck_wrong_problem",
        "def _luminance(hex_color: str) -> float:",
        (
            "def load_authority_recheck_wrong_problem(model_root: Path) -> bool:\n"
            '    """从 model/authority.yaml 读取 Offline_Review.recheck_wrong_and_problem。"""\n'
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
            '    value = block.get("recheck_wrong_and_problem")\n'
            "    if isinstance(value, bool):\n"
            "        return value\n"
            "    if isinstance(value, str):\n"
            '        return value.strip().lower() in ("y", "yes", "true", "1")\n'
            "    return False\n"
            "\n"
            "\n"
            "def _luminance(hex_color: str) -> float:"
        ),
        "def load_authority_recheck_wrong_problem(",
        dry_run=args.dry_run,
    )

    # 3.2 ReviewSessionOptions 增加字段
    apply_patch(
        interactive,
        "ReviewSessionOptions 增加字段",
        "    solution_options: list[str]",
        (
            "    solution_options: list[str]\n"
            "    recheck_wrong_and_problem: bool = False"
        ),
        "    recheck_wrong_and_problem: bool = False",
        dry_run=args.dry_run,
    )

    # 3.3 session_kwargs 传字段
    apply_patch(
        interactive,
        "session_kwargs 传字段",
        '            "responsible_rules": self.responsible_rules,',
        (
            '            "responsible_rules": self.responsible_rules,\n'
            '            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,'
        ),
        '"recheck_wrong_and_problem": self.recheck_wrong_and_problem,',
        dry_run=args.dry_run,
    )

    # 3.4 ReviewSession.__init__ 增加参数
    apply_patch(
        interactive,
        "ReviewSession.__init__ 签名",
        "        show_algorithm_diff_in_report: bool = False,",
        (
            "        show_algorithm_diff_in_report: bool = False,\n"
            "        recheck_wrong_and_problem: bool = False,"
        ),
        "        recheck_wrong_and_problem: bool = False,",
        dry_run=args.dry_run,
    )

    # 3.5 ReviewSession 保存字段
    apply_patch(
        interactive,
        "ReviewSession 保存字段",
        "        self.show_algorithm_diff_in_report = bool(show_algorithm_diff_in_report)",
        (
            "        self.show_algorithm_diff_in_report = bool(show_algorithm_diff_in_report)\n"
            "        self.recheck_wrong_and_problem = bool(recheck_wrong_and_problem)"
        ),
        "self.recheck_wrong_and_problem = bool(recheck_wrong_and_problem)",
        dry_run=args.dry_run,
    )

    # 3.6 apply_to_accuracy 调用传入 skip_statuses
    apply_patch(
        interactive,
        "apply_to_accuracy 调用",
        "            applied = self.annotation_db.apply_to_accuracy(self.accuracy)",
        (
            "            skip_statuses = (2, 3) if self.recheck_wrong_and_problem else ()\n"
            "            applied = self.annotation_db.apply_to_accuracy(\n"
            "                self.accuracy, skip_statuses=skip_statuses\n"
            "            )"
        ),
        "skip_statuses = (2, 3) if self.recheck_wrong_and_problem else ()",
        dry_run=args.dry_run,
    )

    # 3.7 run_interactive_mode 读取配置
    apply_patch(
        interactive,
        "run_interactive_mode 读取配置",
        "    raise_process_priority()",
        (
            "    recheck_wrong_and_problem = load_authority_recheck_wrong_problem(\n"
            "        Path(__file__).resolve().parent\n"
            "    )\n"
            "    raise_process_priority()"
        ),
        "recheck_wrong_and_problem = load_authority_recheck_wrong_problem(",
        dry_run=args.dry_run,
    )

    # 3.8 ReviewSessionOptions 构造传字段
    apply_patch(
        interactive,
        "ReviewSessionOptions 增加字段",
        "    def session_kwargs(self) -> dict[str, Any]:",
        (
            "    recheck_wrong_and_problem: bool = False\n"
            "\n"
            "    def session_kwargs(self) -> dict[str, Any]:"
        ),
        "    recheck_wrong_and_problem: bool = False",
        dry_run=args.dry_run,
    )

    print(
        "\n完成。请重启服务并重新导入 H 模式离线包；"
        "如存在旧审核快照，建议清空 .review_state 后重试。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())