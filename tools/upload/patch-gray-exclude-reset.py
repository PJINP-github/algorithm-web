#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-gray-exclude-reset.py

patch-gray-algo-exclude.py 之后的收尾补丁，解决「配了 exclude 但看着还是不放行」：

1. 容错：exclude_algo_types / include_algo_types 误写到顶层（漏缩进）也认。
   原来只读 gray_problem_image 段，写成
       exclude_algo_types:
       - switch_pgbhyb_mn
   顶格时整段被忽略，配置等于没写。
2. 自证：启动时无条件打印生效的放行类别 / 白名单，以及各类别命中数。
3. 撤销：给自动判定的点位打 gray_problem_auto 标记；某类别被放行后，
   撤掉这些「自动判定的问题图片」，恢复未标注。
   历史库回填、人工判定的问题图片不带该标记，一律不动。
4. 导出包时清掉 gray_problem_auto，不污染平台数据。

依赖：patch-gray-algo-exclude.py 已应用。

用法：
    python patch-gray-exclude-reset.py --dry-run
    python patch-gray-exclude-reset.py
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
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

RELEASE_METHOD = '''    # === patch-gray-exclude-reset ===
    def _looks_gray_problem(self, algo_type: str, image_name: str, config: dict[str, Any]) -> bool:
        """旧数据迁移用：重新 CV 复核该点位底图是否黑白。"""
        if not image_name or not config.get("enabled"):
            return False
        path = self._gray_problem_base_path(algo_type, image_name)
        if path is None:
            return False
        try:
            return bool(analyze_gray_image(path, config).get("is_gray"))
        except Exception as exc:
            logging.warning("黑白复核失败: %s/%s: %s", algo_type, image_name, exc)
            return False

    def _release_gray_problem_images(self, keep_keys: set | None = None) -> None:
        """撤销上一次由黑白判定写入的「问题图片」。

        两类点位会撤销：
        1. 配置放行的类别（不在白名单里的）：判定一律撤销，交人工；
        2. 白名单类别里、上一轮被自动判过、本轮按最新阈值不再命中的
           （keep_keys 为本轮命中集合；None 表示本轮没跑检测，不动白名单类别）——
           阈值收紧后，旧的误判不能一直挂着。

        带 gray_problem_auto 标记的直接撤销；旧版本留下的判定没有标记，
        用 CV 复核确认底图确实黑白后才撤销（并打 gray_problem_released，
        人工之后重新判定的问题图片不再被撤销）。
        后门关键字（算法异常/超时）判定的、以及历史库/人工判定的，一律不动。
        """
        config = load_gray_problem_config(self.config_path)
        released = 0
        migrated = 0
        kept = 0
        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            if not algo_type:
                continue
            if gray_problem_algo_enabled(algo_type, config):
                # 白名单类别：本轮检测没跑，或本轮仍然命中 → 保持不动
                if keep_keys is None:
                    continue
                for item in stat.get("imagesData") or []:
                    if not isinstance(item, dict) or not item.get("gray_problem_auto"):
                        continue
                    key = (algo_type, str(item.get("imageName") or "").strip())
                    if key in keep_keys:
                        continue
                    if status_value(item.get("auditStatus")) == 3 and not item.get("abnormal_type"):
                        item["auditStatus"] = 0
                        released += 1
                    item.pop("gray_problem_auto", None)
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                recognition = str(item.get("recognition") or "")
                direct_hit = any(
                    kw in recognition
                    for kw in getattr(self, "direct_problem_images", ()) or ()
                )
                if not item.get("gray_problem_auto"):
                    if status_value(item.get("auditStatus")) != 3 or item.get("gray_problem_released"):
                        continue
                    if direct_hit:
                        kept += 1
                        continue
                    # 带异常类型（人工/系统标注的问题类型）的同样不动
                    if item.get("abnormal_type"):
                        kept += 1
                        continue
                    # 旧版本判定没有标记：CV 复核确为黑白才撤销
                    if self._looks_gray_problem(algo_type, str(item.get("imageName") or ""), config):
                        item["auditStatus"] = 0
                        item["gray_problem_released"] = True
                        released += 1
                        migrated += 1
                    else:
                        kept += 1
                    continue
                # 后门关键字（算法异常/超时）判定的问题图片优先，不能被撤销
                if direct_hit:
                    kept += 1
                    continue
                item.pop("gray_problem_auto", None)
                if status_value(item.get("auditStatus")) == 3 and not item.get("abnormal_type"):
                    item["auditStatus"] = 0
                    released += 1
        if released or kept:
            logging.info(
                "黑白问题图放行: 撤销 %d 张问题图片（其中旧数据复核迁移 %d 张），历史库/人工判定的 %d 张未动",
                released,
                migrated,
                kept,
            )
    # === /patch-gray-exclude-reset ===

'''

PATCHES = [
    {
        "label": "load_gray_problem_config：类别列表走统一解析 + 顶层兜底",
        "expect": 1,
        "skip_if": "def _gray_problem_algo_list(",
        "old": (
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
            '        config[key] = [item.strip() for item in raw_items if item and item.strip()]\n'
            '    config["analysis_side"] = int(config["analysis_side"] or 0)\n'
            "    return config\n"
        ),
        "new": (
            '    for key in ("include_algo_types", "exclude_algo_types"):\n'
            "        if key in section:\n"
            "            config[key] = _gray_problem_algo_list(section[key])\n"
            "    # 容错：这两个列表误写到顶层（漏缩进）时同样生效\n"
            '    for key in ("include_algo_types", "exclude_algo_types"):\n'
            "        extra = _gray_problem_algo_list(data.get(key))\n"
            "        if extra:\n"
            "            merged = list(config.get(key) or [])\n"
            "            merged.extend(extra)\n"
            "            config[key] = list(dict.fromkeys(merged))\n"
            '    config["analysis_side"] = int(config["analysis_side"] or 0)\n'
            "    return config\n"
            "\n"
            "\n"
            "def _gray_problem_algo_list(value: Any) -> list[str]:\n"
            '    """把类别配置规整成列表：支持 YAML 列表、逗号分隔字符串、None。"""\n'
            "    if value is None:\n"
            "        return []\n"
            "    if isinstance(value, str):\n"
            '        raw_items = value.replace("，", ",").split(",")\n'
            "    elif isinstance(value, (list, tuple, set)):\n"
            "        raw_items = [str(item) for item in value]\n"
            "    else:\n"
            '        logging.warning("gray_problem_image 类别列表需为列表或逗号分隔字符串，已忽略: %r", value)\n'
            "        return []\n"
            "    return [item.strip() for item in raw_items if item and item.strip()]\n"
        ),
    },
    {
        "label": "检测：无条件打印生效的放行/白名单",
        "expect": 1,
        "skip_if": "黑白问题图检测: 已启用（白名单 %s；其他类别全部放行",
        "old": (
            '            logging.info("黑白问题图检测: 未启用（gray_problem_image.enabled=false）")\n'
            "            return\n"
        ),
        "new": (
            '            logging.info("黑白问题图检测: 未启用（gray_problem_image.enabled=false）")\n'
            "            return\n"
            '        include_list = _gray_problem_algo_list(config.get("include_algo_types"))\n'
            '        exclude_list = _gray_problem_algo_list(config.get("exclude_algo_types"))\n'
            "        if include_list:\n"
            "            logging.info(\n"
            '                "黑白问题图检测: 已启用（白名单 %s；其他类别全部放行，走原流程）",\n'
            '                "、".join(include_list),\n'
            "            )\n"
            "            if exclude_list:\n"
            '                logging.info("黑白问题图检测: 白名单内再排除 %s", "、".join(exclude_list))\n'
            "        else:\n"
            "            logging.info(\n"
            '                "黑白问题图检测: 已启用（判定全部类别；放行 %s）",\n'
            '                "、".join(exclude_list) or "无",\n'
            "            )\n"
            "        logging.info(\n"
            '            "黑白问题图判定阈值: 灰度占比>=%.2f，有彩占比(chroma>=%.0f)<=%.3f，"\n'
            '            "明显彩色占比(chroma>=%.0f)<=%.4f，成片彩色占比<=%.5f"\n'
            '            "（严格模式：有成片彩色即按正常图处理）",\n'
            '            float(config.get("gray_ratio") or 0.92),\n'
            '            float(config.get("strong_chroma") or 40.0),\n'
            '            float(config.get("max_strong_ratio") or 0.01),\n'
            '            float(config.get("high_chroma") or 60.0),\n'
            '            float(config.get("max_high_chroma_ratio") or 0.0005),\n'
            '            float(config.get("max_solid_ratio", 0.00002)),\n'
            "        )\n"
        ),
    },
    {
        "label": "检测：打印各类别命中数（自证哪类被判定）",
        "expect": 1,
        "skip_if": "黑白问题图命中分布",
        "old": (
            "        logging.info(\n"
            '            "黑白问题图检测完成: %d/%d 张命中，耗时 %.2fs",\n'
            "            len(self.gray_problem_keys),\n"
            "            len(targets),\n"
            "            time.monotonic() - started,\n"
            "        )\n"
        ),
        "new": (
            "        logging.info(\n"
            '            "黑白问题图检测完成: %d/%d 张命中，耗时 %.2fs",\n'
            "            len(self.gray_problem_keys),\n"
            "            len(targets),\n"
            "            time.monotonic() - started,\n"
            "        )\n"
            "        if self.gray_problem_keys:\n"
            "            by_algo: dict[str, int] = {}\n"
            "            for algo_name, _ in self.gray_problem_keys:\n"
            "                by_algo[algo_name] = by_algo.get(algo_name, 0) + 1\n"
            "            logging.info(\n"
            '                "黑白问题图命中分布: %s",\n'
            '                "、".join(f"{name}={count}" for name, count in sorted(by_algo.items())),\n'
            "            )\n"
            "        self.gray_problem_scanned = True\n"
        ),
    },
    {
        "label": "落判：先撤销放行/不再命中的旧自动判定",
        "expect": 1,
        "skip_if": "_release_gray_problem_images(keys if",
        "old": (
            '        """黑白问题图：直接判为「问题图片」(auditStatus=3)，并整体排到该类别末尾。"""\n'
            '        keys = getattr(self, "gray_problem_keys", None)\n'
        ),
        "new": (
            '        """黑白问题图：直接判为「问题图片」(auditStatus=3)，并整体排到该类别末尾。"""\n'
            '        keys = getattr(self, "gray_problem_keys", None)\n'
            "        # 放行类别先撤掉上一次自动判定的残留（快照恢复 / 之前未放行时跑的包）；\n"
            "        # 白名单类别只要本轮检测跑过，也按最新阈值复核一遍，不命中的同样撤销。\n"
            '        self._release_gray_problem_images(keys if getattr(self, "gray_problem_scanned", False) else None)\n'
        ),
    },
    {
        "label": "落判：新判定点位打自动标记",
        "expect": 1,
        "skip_if": "gray_problem_auto\"] = True",
        "old": (
            "                elif current != 3:\n"
            "                    marked += 1\n"
            '                    item["auditStatus"] = 3\n'
        ),
        "new": (
            "                elif current != 3:\n"
            "                    marked += 1\n"
            '                    item["auditStatus"] = 3\n'
            '                    item["gray_problem_auto"] = True\n'
        ),
    },
    {
        "label": "新增 _release_gray_problem_images 方法",
        "expect": 1,
        "skip_if": "def _release_gray_problem_images(",
        "old": (
            "    # === /patch-gray-problem-image ===\n"
        ),
        "new": (
            RELEASE_METHOD +
            "    # === /patch-gray-problem-image ===\n"
        ),
    },
    {
        "label": "导出：清掉 gray_problem_auto 内部标记",
        "expect": 1,
        "skip_if": 'item.pop("gray_problem_released", None)',
        "old": (
            '        for item in stat.get("imagesData", []):\n'
            "            if isinstance(item, dict):\n"
            '                item.pop("abnormal_type", None)\n'
        ),
        "new": (
            '        for item in stat.get("imagesData", []):\n'
            "            if isinstance(item, dict):\n"
            '                item.pop("abnormal_type", None)\n'
            '                item.pop("gray_problem_auto", None)\n'
            '                item.pop("gray_problem_released", None)\n'
        ),
    },
]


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
    parser = argparse.ArgumentParser(description="黑白问题图放行：容错 / 自证 / 撤销")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, _, _ = read_raw(INTERACTIVE)
    for token in ("def gray_problem_algo_enabled(", "def _apply_gray_problem_images(", "def prepare_accuracy_for_export("):
        if token not in text:
            print(f"[ERROR] 缺少前置改动: {token}，请先应用 patch-gray-algo-exclude.py")
            return 1

    pending: list[tuple[Path, str, bool, bool]] = []
    errors = apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)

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
