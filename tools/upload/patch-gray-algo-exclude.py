#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-gray-algo-exclude.py

把「黑白图片 → 问题图片」的自动判定按算法类别做成可配置。

只有小目标指示灯这类「本该有灯色、黑白即异常」的类别才适合自动判问题图片；
压板、开关等类别黑白与否本身就带业务含义，直接判会漏掉真结论。
因此默认只对 light_pgdzsd_mn / light_pgxzsd_mn 生效，其余类别放行、交人工判定。

本补丁在 config-*.yaml 的 gray_problem_image 段加两个列表：

    include_algo_types:     # 白名单：只有这些类别做黑白判定
      - light_pgdzsd_mn
      - light_pgxzsd_mn
    exclude_algo_types: []  # 额外排除（优先级高于白名单，一般留空）
                            # 支持 * 通配，如 switch_* / *_mn

白名单外的类别完全走原流程：不检测、不落判、不排末尾、正常做 ONNX 推理、
正常画识别框，与从未启用本功能时一致。

实现：
1. GRAY_PROBLEM_DEFAULTS 增加两个列表项；
2. 新增 _gray_problem_pattern_match() / gray_problem_algo_enabled()；
3. load_gray_problem_config() 解析列表（YAML 列表或逗号分隔字符串）；
4. _detect_gray_problem_images() 收集目标时按类别过滤，并打印放行明细。

依赖：patch-gray-problem-image.py 已应用。

用法：
    python patch-gray-algo-exclude.py --dry-run
    python patch-gray-algo-exclude.py
"""
from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    cur = start.resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / "Cargo.toml").is_file() and (candidate / "model").is_dir():
            return candidate
    raise RuntimeError(f"未找到项目根: {start}")


ROOT = find_root(Path(__file__).resolve().parent)
MODEL = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
INTERACTIVE = MODEL / "interactive_mode.py"
CONFIGS = [MODEL / "config-1.yaml", MODEL / "config-2.yaml", MODEL / "config-3.yaml"]
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

PATCHES = [
    {
        "label": "模块级：默认值加类别过滤 + 匹配函数",
        "expect": 1,
        "skip_if": "def gray_problem_algo_enabled(",
        "old": (
            '    "max_box_ratio": 0.25,      # 红/绿像素占比上限，超过说明本身就是彩色图\n'
            '    "analysis_side": 640,       # 分析前缩到的最长边，越小越快\n'
            "}\n"
        ),
        "new": (
            '    "max_box_ratio": 0.25,      # 红/绿像素占比上限，超过说明本身就是彩色图\n'
            '    "analysis_side": 640,       # 分析前缩到的最长边，越小越快\n'
            "    # 不适用本判定的算法类别：这些类别即使是黑白图片也放行，交人工判定\n"
            '    "exclude_algo_types": [],\n'
            "    # 只对这些类别生效（白名单）；为空表示全部类别都适用\n"
            '    "include_algo_types": [],\n'
            "}\n"
            "\n"
            "\n"
            "def _gray_problem_pattern_match(algo_type: str, patterns: Any) -> bool:\n"
            '    """algo_type 是否命中 patterns 中的任一项（支持 * 通配，如 switch_*）。"""\n'
            "    from fnmatch import fnmatchcase\n"
            "\n"
            '    name = str(algo_type or "").strip()\n'
            "    if not name:\n"
            "        return False\n"
            "    if isinstance(patterns, str):\n"
            '        patterns = patterns.replace("，", ",").split(",")\n'
            "    for raw in patterns or ():\n"
            '        pattern = str(raw or "").strip()\n'
            "        if not pattern:\n"
            "            continue\n"
            "        if pattern == name or fnmatchcase(name, pattern):\n"
            "            return True\n"
            "    return False\n"
            "\n"
            "\n"
            "def gray_problem_algo_enabled(algo_type: str, config: dict[str, Any] | None = None) -> bool:\n"
            '    """该算法类别是否参与黑白问题图判定。\n'
            "\n"
            "    include_algo_types 非空时只对其中列出的类别生效；\n"
            "    exclude_algo_types 列出的类别一律放行（黑白也交人工判定）。\n"
            '    """\n'
            "    config = GRAY_PROBLEM_DEFAULTS if config is None else config\n"
            '    if not str(algo_type or "").strip():\n'
            "        return False\n"
            '    include = config.get("include_algo_types") or []\n'
            '    exclude = config.get("exclude_algo_types") or []\n'
            "    if include and not _gray_problem_pattern_match(algo_type, include):\n"
            "        return False\n"
            "    if exclude and _gray_problem_pattern_match(algo_type, exclude):\n"
            "        return False\n"
            "    return True\n"
        ),
    },
    {
        "label": "load_gray_problem_config：解析两个类别列表",
        "expect": 1,
        "skip_if": 'for key in ("include_algo_types", "exclude_algo_types"):',
        "old": (
            '    config["analysis_side"] = int(config["analysis_side"] or 0)\n'
            "    return config\n"
        ),
        "new": (
            '    for key in ("include_algo_types", "exclude_algo_types"):\n'
            "        if key not in section:\n"
            "            continue\n"
            "        value = section[key]\n"
            "        if value is None:\n"
            "            config[key] = []\n"
            "            continue\n"
            "        if isinstance(value, str):\n"
            '            raw_items = value.replace("，", ",").split(",")\n'
            "        elif isinstance(value, (list, tuple, set)):\n"
            "            raw_items = [str(item) for item in value]\n"
            "        else:\n"
            "            logging.warning(\n"
            '                "gray_problem_image.%s 需为列表或逗号分隔字符串，已忽略: %r", key, value\n'
            "            )\n"
            "            continue\n"
            "        config[key] = [item.strip() for item in raw_items if item and item.strip()]\n"
            '    config["analysis_side"] = int(config["analysis_side"] or 0)\n'
            "    return config\n"
        ),
    },
    {
        "label": "_detect_gray_problem_images：按配置跳过类别",
        "expect": 1,
        "skip_if": "skipped_algos: dict[str, int] = {}",
        "old": (
            "        targets: list[tuple[str, str, Path]] = []\n"
            "        seen: set[tuple[str, str]] = set()\n"
            '        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:\n'
            "            if not isinstance(stat, dict):\n"
            "                continue\n"
            '            algo_type = str(stat.get("algoType") or "").strip()\n'
            "            if not algo_type:\n"
            "                continue\n"
        ),
        "new": (
            "        targets: list[tuple[str, str, Path]] = []\n"
            "        seen: set[tuple[str, str]] = set()\n"
            "        skipped_algos: dict[str, int] = {}\n"
            '        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:\n'
            "            if not isinstance(stat, dict):\n"
            "                continue\n"
            '            algo_type = str(stat.get("algoType") or "").strip()\n'
            "            if not algo_type:\n"
            "                continue\n"
            "            if not gray_problem_algo_enabled(algo_type, config):\n"
            "                # 配置里排除的类别：黑白图片也放行，全部交人工判定\n"
            '                skipped_algos[algo_type] = len(stat.get("imagesData") or [])\n'
            "                continue\n"
        ),
    },
    {
        "label": "_detect_gray_problem_images：打印放行类别",
        "expect": 1,
        "skip_if": "按配置放行类别",
        "old": (
            "        if not targets:\n"
            '            logging.info("黑白问题图检测: 没有可分析的底图")\n'
            "            return\n"
        ),
        "new": (
            "        if skipped_algos:\n"
            "            logging.info(\n"
            '                "黑白问题图检测: 按配置放行类别 %s（共 %d 张，黑白也交人工判定）",\n'
            '                "、".join(sorted(skipped_algos)),\n'
            "                sum(skipped_algos.values()),\n"
            "            )\n"
            "        if not targets:\n"
            '            logging.info("黑白问题图检测: 没有可分析的底图")\n'
            "            return\n"
        ),
    },
]

CONFIG_PATCH = {
    "label": "config: 类别放行列表",
    "expect": 1,
    "skip_if": "exclude_algo_types:",
    "old": (
        "  # 分析前缩放的最长边（像素），越小越快\n"
        "  analysis_side: 640\n"
        "# === /patch-gray-problem-image ===\n"
    ),
    "new": (
        "  # 分析前缩放的最长边（像素），越小越快\n"
        "  analysis_side: 640\n"
        "  # 只对这些算法类别生效（白名单）；留空 [] 表示全部类别都适用。\n"
        "  # 支持 * 通配，例如 light_* 表示全部 light 开头的类别。\n"
        "  # 未列出的类别一律走原有流程：不做黑白分析、不判问题图片、正常推理与画框。\n"
        "  include_algo_types:\n"
        "    - light_pgdzsd_mn\n"
        "    - light_pgxzsd_mn\n"
        "    - meter_digital_dlb\n"
        "    - meter_digital_blqgl\n"
        "    - meter_digital_dyb\n"
        "    - meter_digital_ylb\n"
        "    - meter_kgg_envTemp\n"
        "    - meter_kgg_envHum\n"
        "    - meter_digital_xl_lastA\n"
        "    - meter_digital_xl_times\n"
        "  # 额外排除的类别（优先级高于白名单，一般留空）。\n"
        "  exclude_algo_types: []\n"
        "# === /patch-gray-problem-image ===\n"
    ),
}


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
    for index, char in enumerate(text):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def find_matches(text: str, old: str) -> list[tuple[int, int]]:
    text_lines = text.split("\n")
    old_lines = old.rstrip("\n").split("\n")
    count = len(old_lines)
    if count == 0:
        return []
    norm_old = [line.rstrip() for line in old_lines]
    offsets = _line_offsets(text)
    results: list[tuple[int, int]] = []
    for index in range(len(text_lines) - count + 1):
        if [text_lines[index + k].rstrip() for k in range(count)] == norm_old:
            start = offsets[index]
            end = offsets[index + count] if index + count < len(offsets) else len(text)
            results.append((start, end))
    return results


def apply_patches(path: Path, patches: list[dict], dry_run: bool, pending: list) -> int:
    text, has_bom, has_crlf = read_raw(path)
    errors = 0
    changed = False
    for patch in patches:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        changed = True
    if changed:
        if dry_run and path.suffix == ".py":
            compile(text, str(path), "exec")
        pending.append((path, text, has_bom, has_crlf))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="黑白问题图判定：按算法类别放行")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, _, _ = read_raw(INTERACTIVE)
    if "GRAY_PROBLEM_DEFAULTS" not in text or "def _detect_gray_problem_images" not in text:
        print("[ERROR] 请先应用 patch-gray-problem-image.py")
        return 1

    errors = 0
    pending: list[tuple[Path, str, bool, bool]] = []
    errors += apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)
    for config_path in CONFIGS:
        errors += apply_patches(config_path, [CONFIG_PATCH], args.dry_run, pending)

    if errors:
        print(f"\n[ERROR] {errors} 个补丁锚点不匹配，未写入任何文件")
        return 1
    if not pending:
        print("\n[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("\n[DRY] 全部匹配通过，未写入")
        return 0

    for path, text, has_bom, has_crlf in pending:
        backup(path)
    for path, text, has_bom, has_crlf in pending:
        write_raw(path, text, has_bom, has_crlf)
        print(f"[WRITE] {path.relative_to(ROOT)}")
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
