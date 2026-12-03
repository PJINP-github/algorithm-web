#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-gray-problem-image.py

黑白图片（含「底图黑白、只有平台推理框是红色/绿色」）人工判定纯属浪费：
人眼也看不出目标，只能统一判「问题图片」。

本补丁加一层 CV 分析（config-*.yaml → gray_problem_image.enabled）：

1. 启动时逐张分析底图色度 chroma = max(R,G,B)-min(R,G,B)：
   带 detail_*.zip 用 detail 内的原图，不带则用 image_result_*.zip 的平台图。
   分析前先剔除「红/绿」像素（平台画的推理框 255,0,0 / 0,255,0），
   再统计剩余像素的灰度占比 / 平均色度 / 有彩像素占比。
2. 命中（剔除框线后基本无彩色）的点位：
   - 直接写 auditStatus=3（问题图片，已确认，与 direct_execution 同一套语义）；
   - 整体排到该 algoType 顺序的末尾，先让人判定能看的图；
   - 不参与 ONNX 推理（_run_batch_inference 直接跳过）；
   - 不画识别框（render_overlay 强制 plain，省掉 opencv/PIL 绘框）。

实测（陕西闵村 light_* 384 张，640 边长）：真黑白图 chroma>=60 的像素只占
0%~0.04%（JPEG 色度噪声）；灰白柜体带黄铭牌/红指示灯的彩图占 0.1%~1%+，
以此为界严格区分——宁可漏检真黑白，也不把正常彩色图误判成问题图片。

依赖：patch-annotation-overlay.py / patch-overlay-image-mode.py 已应用。

用法：
    python patch-gray-problem-image.py --dry-run
    python patch-gray-problem-image.py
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

MODULE_BLOCK = '''# === patch-gray-problem-image ===
# 黑白底图自动判定默认值；实际开关与阈值见 config-*.yaml 的 gray_problem_image 段。
# 做法：先剔除平台推理框的红/绿像素（255,0,0 / 0,255,0），再统计剩余像素——
#   画面几乎全部无彩（gray_ratio 高）+ 没有成片/明显的彩色（strong_ratio 低）
#   → 黑白图片 → 直接判「问题图片」。
# 严格模式（宁可漏检，不可误判）：只认「真·黑白」。画面里只要有成片的彩色——
#   黄色铭牌、红/橙指示灯排、亮蓝 LCD 屏、彩色按钮——就按正常彩色图走原流程，
#   哪怕这些彩色只占 1%~2% 面积。四条同时满足才判黑白：
#     gray_ratio >= gray_ratio   且  strong_ratio <= max_strong_ratio
#   且  high_chroma_ratio <= max_high_chroma_ratio
#   且  solid_ratio <= max_solid_ratio
# solid_ratio 是「成片彩色」占比：把红/绿像素做 solid_erode 次腐蚀，
#   细线（平台推理框，2~4 像素宽）会被腐蚀干净，实心块（红色按钮、指示灯、
#   黄色铭牌）腐蚀后仍在。用于区分「底图只有红/绿框线」与「画面本身有彩色物体」，
#   否则按钮这类实心红物体会被当成框线剔除，灰白柜体 + 红灯的彩图就被误判成黑白。
# 实测（陕西闵村/高庙山 1523 张，640 边长）：真黑白图 solid_ratio = 0%；
#   灰白柜体 + 红按钮/橙指示灯的彩图为 0.01%~1.4%。
GRAY_PROBLEM_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "chroma_tolerance": 18.0,   # chroma <= 18 视作无彩（黑白）像素
    "gray_ratio": 0.92,         # 无彩像素占（剔除框线后的）比例下限
    "strong_chroma": 40.0,      # 显著彩色门限：chroma >= 40 才算「有彩」
    "max_strong_ratio": 0.01,   # 显著彩色像素占比上限（严格）
    "high_chroma": 60.0,        # 高彩门限：chroma >= 60 才算「明显彩色」
    "max_high_chroma_ratio": 0.0005,  # 高彩像素占比上限（严格：640 边长约 115 像素）
    "solid_erode": 3,           # 成片彩色检测的腐蚀次数（像素），3 可滤掉 7 像素以内的细线
    "max_solid_ratio": 0.00002,  # 成片彩色占比上限（640 边长约 5 像素，等同于「不允许有成片彩色」）
    "max_box_ratio": 0.25,      # 红/绿像素占比上限，超过说明本身就是彩色图
    "analysis_side": 640,       # 分析前缩到的最长边，越小越快
}


def load_gray_problem_config(config_path: Path) -> dict[str, Any]:
    """读取 config-*.yaml 的 gray_problem_image 段；缺省/异常时用内置默认值。"""
    config = dict(GRAY_PROBLEM_DEFAULTS)
    if not config_path.is_file():
        return config
    try:
        import yaml

        data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    except Exception as exc:
        logging.warning("读取 gray_problem_image 配置失败: %s", exc)
        return config
    if not isinstance(data, dict):
        return config
    section = data.get("gray_problem_image")
    if not isinstance(section, dict):
        return config
    for key in (
        "chroma_tolerance",
        "gray_ratio",
        "strong_chroma",
        "max_strong_ratio",
        "high_chroma",
        "max_high_chroma_ratio",
        "solid_erode",
        "max_solid_ratio",
        "max_box_ratio",
        "analysis_side",
    ):
        if key not in section:
            continue
        try:
            config[key] = float(section[key])
        except (TypeError, ValueError):
            logging.warning("gray_problem_image.%s 不是数字，已忽略: %r", key, section[key])
    if "enabled" in section:
        value = section["enabled"]
        if isinstance(value, bool):
            config["enabled"] = value
        else:
            config["enabled"] = str(value).strip().lower() in (
                "1", "true", "yes", "y", "on", "启用", "是",
            )
    config["analysis_side"] = int(config["analysis_side"] or 0)
    return config


def analyze_gray_image(path: Path, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """CV 分析一张底图是不是黑白（无彩）图片。

    返回 gray_ratio / strong_ratio / high_chroma_ratio / solid_ratio / color_ratio
    / mean_chroma / box_ratio / is_gray：
    gray_ratio        剔除红/绿像素后，chroma <= chroma_tolerance 的像素占比；
    strong_ratio      剔除红/绿像素后，chroma >= strong_chroma（有彩）的像素占比；
    high_chroma_ratio 剔除红/绿像素后，chroma >= high_chroma（明显彩色）的像素占比；
    solid_ratio       红/绿像素腐蚀 solid_erode 次后仍剩的占比，即「成片彩色」面积
                      （细框线被腐蚀掉，红按钮/指示灯/铭牌这类实心块留下来）；
    color_ratio       剔除红/绿像素后，chroma >= 8 的像素占比（仅诊断）；
    mean_chroma       剔除红/绿像素后的平均色度（仅诊断）；
    box_ratio         被剔除的红/绿像素占比（平台推理框占画面的大小）。

    判定四条同时满足才算黑白：画面几乎全部无彩 + 高彩像素极少 + 没有成片彩色。
    红/绿像素单独剔除，是为了兼容「底图黑白、只有推理框是红/绿色」的情况；
    solid_ratio 则防止把「红按钮/指示灯」这类实心红物件当成框线一起剔除——
    没有它，灰白柜体 + 三个红按钮的正常彩照会被误判成黑白（实测误判过）。
    严格模式：宁可漏检真黑白，也不把正常彩色图误判成问题图片。
    """
    config = dict(GRAY_PROBLEM_DEFAULTS) if config is None else config
    result: dict[str, Any] = {
        "gray_ratio": 0.0,
        "strong_ratio": 1.0,
        "high_chroma_ratio": 1.0,
        "solid_ratio": 1.0,
        "color_ratio": 1.0,
        "mean_chroma": 255.0,
        "box_ratio": 1.0,
        "is_gray": False,
    }
    try:
        import numpy as np
        from PIL import Image as PILImage

        side = int(config.get("analysis_side") or 0)
        with PILImage.open(path) as source:
            if side:
                # draft 让 JPEG 按 1/2、1/4 直接解码，避免整张 4K 图全量解码
                try:
                    source.draft("RGB", (side, side))
                except (OSError, ValueError):
                    pass
            image = source.convert("RGB")
        width, height = image.size
        if side and max(width, height) > side:
            ratio = side / float(max(width, height))
            image = image.resize(
                (max(1, int(width * ratio)), max(1, int(height * ratio))),
                PILImage.BILINEAR,
            )
        array = np.asarray(image).astype("int16")
    except Exception as exc:
        logging.warning("黑白图片分析失败: %s: %s", path, exc)
        return result
    if array.ndim != 3 or not array.size:
        return result

    red, green, blue = array[..., 0], array[..., 1], array[..., 2]
    others = np.maximum
    redish = (red >= 100) & ((red - others(green, blue)) >= 45)
    greenish = (green >= 100) & ((green - others(red, blue)) >= 45)
    box_mask = redish | greenish
    chroma = array.max(axis=2) - array.min(axis=2)
    total = int(chroma.size)
    rest = ~box_mask
    rest_count = int(rest.sum())
    box_ratio = float(total - rest_count) / total if total else 1.0
    # 红/绿面积过大 → 本身就是彩色图，直接不判黑白
    if not rest_count or box_ratio > float(config.get("max_box_ratio") or 0.25):
        return result
    rest_chroma = chroma[rest]
    gray_ratio = float((rest_chroma <= float(config.get("chroma_tolerance") or 18.0)).sum()) / rest_count
    color_ratio = float((rest_chroma >= 8.0).sum()) / rest_count
    strong_ratio = float((rest_chroma >= float(config.get("strong_chroma") or 40.0)).sum()) / rest_count
    high_chroma_ratio = (
        float((rest_chroma >= float(config.get("high_chroma") or 60.0)).sum()) / rest_count
    )
    mean_chroma = float(rest_chroma.mean())
    # 成片彩色：对红/绿掩膜做若干次腐蚀。平台推理框是细线（2~4 像素宽），
    # 腐蚀 3 次即被抹掉；红色按钮、橙色指示灯、黄色铭牌是实心块，腐蚀后仍在。
    # 这样既能照旧忽略框线，又不会把画面里真实的彩色物体当成框线忽略掉。
    solid = box_mask
    for _ in range(max(0, int(float(config.get("solid_erode") or 3)))):
        solid = (
            solid
            & np.roll(solid, 1, axis=0)
            & np.roll(solid, -1, axis=0)
            & np.roll(solid, 1, axis=1)
            & np.roll(solid, -1, axis=1)
        )
    solid_ratio = float(solid.sum()) / total if total else 1.0
    result.update(
        gray_ratio=gray_ratio,
        strong_ratio=strong_ratio,
        high_chroma_ratio=high_chroma_ratio,
        solid_ratio=solid_ratio,
        color_ratio=color_ratio,
        mean_chroma=mean_chroma,
        box_ratio=box_ratio,
    )
    result["is_gray"] = bool(
        gray_ratio >= float(config.get("gray_ratio") or 0.92)
        and strong_ratio <= float(config.get("max_strong_ratio") or 0.01)
        and high_chroma_ratio <= float(config.get("max_high_chroma_ratio") or 0.0005)
        and solid_ratio <= float(config.get("max_solid_ratio", 0.00002))
    )
    return result
# === /patch-gray-problem-image ===


'''

CONFIG_BLOCK = '''
# === patch-gray-problem-image ===
# 黑白图片自动判定（CV 分析，与 recognition 无关）。
# 启用后：底图基本无彩色的点位（含「底图黑白、只有平台画的红/绿色推理框」）
# 直接判为「问题图片」并已确认，同时排到该类别需要人工判定的顺序之后，
# 且不做 ONNX 推理、不画识别框，避免人工浪费精力。
# 人工已判定「对/错」的点位不会被覆盖，只把仍未判定的置为「问题图片」。
# 底图来源：带 detail_*.zip 用 detail 内原图，不带则用 image_result_*.zip 平台图。
# 判定：剔除红/绿框线后，画面几乎全部无彩（gray_ratio 高）+ 没有成片/明显的彩色
# （strong_ratio、high_chroma_ratio 都很低）→ 才判为「黑白问题图片」。
# 严格模式（宁可漏检，不可误判）：画面里只要有成片的彩色——黄色铭牌、红/橙指示灯排、
# 亮蓝 LCD 屏、彩色按钮——就按正常彩色图走原流程，哪怕这些彩色只占 1%~2% 面积。
gray_problem_image:
  enabled: true
  # chroma(=max(R,G,B)-min(R,G,B)) <= 该值，视作无彩（黑白）像素
  chroma_tolerance: 18
  # 无彩像素占（剔除红/绿推理框后）的比例下限：画面几乎全部灰白
  gray_ratio: 0.92
  # chroma >= 该值才算「有彩」；低于它的只是轻微偏色，不当彩色看
  strong_chroma: 40
  # 「有彩」像素占比上限：超过 1% 说明画面里已有成片彩色，按正常彩色图处理
  max_strong_ratio: 0.01
  # chroma >= 该值才算「明显彩色」（铭牌黄、指示灯亮、亮屏蓝）
  high_chroma: 60
  # 「明显彩色」像素占比上限：0.03%（640 边长约 69 像素）
  # 真黑白图只剩 JPEG 色度噪声（实测 0%~0.04%）；
  # 灰白柜体上带一块黄色铭牌/一排红灯就到 0.1% 以上，按正常彩色图处理
  max_high_chroma_ratio: 0.0003
  # 成片彩色检测：对红/绿像素先腐蚀 solid_erode 次，滤掉平台推理框的细线（2~4 像素宽），
  # 剩下的就是实心彩色块（红色按钮、指示灯、黄色铭牌）
  solid_erode: 3
  # 成片彩色块占比上限：0.002%（640 边长约 5 像素）——等同于「画面里不允许有成片彩色」。
  # 真黑白图实测 0%；灰白柜体 + 三个红按钮的正常彩照约 0.7%，按正常彩色图处理
  max_solid_ratio: 0.00002
  # 红/绿（推理框）像素占比上限，超过说明本身就是彩色图
  max_box_ratio: 0.25
  # 分析前缩放的最长边（像素），越小越快
  analysis_side: 640
# === /patch-gray-problem-image ===
'''

INIT_HOOK = '''        # === /patch-overlay-image-mode ===
        # === patch-gray-problem-image ===
        # 黑白底图检测放在识别框预渲染之前：命中的点位既不画框、也不做 ONNX 推理，
        # 直接判为「问题图片」并排到需要人工判定的点位之后。
        self.gray_problem_keys: set[tuple[str, str]] = set()
        self.gray_problem_stats: dict[tuple[str, str], dict[str, Any]] = {}
        # 本轮是否真的跑过黑白检测（没跑就不能按「本轮没命中」去撤销旧判定）
        self.gray_problem_scanned = False
        try:
            self._detect_gray_problem_images()
        except Exception as exc:  # 检测失败按原流程继续，不影响标注
            logging.warning("黑白问题图检测失败，按原流程继续: %s", exc)
        # === /patch-gray-problem-image ===
        if self.detail_zip is not None:
'''

METHODS_BLOCK = '''    # === patch-gray-problem-image ===
    def _gray_problem_base_path(self, algo_type: str, image_name: str) -> Path | None:
        """黑白检测用哪张底图：带 detail_*.zip 用 detail 内原图，否则用 image_result 平台图。"""
        if self.detail_root is not None:
            candidate = self.detail_root / "orig_images" / algo_type / image_name
            if candidate.is_file():
                return candidate
        candidate = self.image_tree / algo_type / image_name
        return candidate if candidate.is_file() else None

    def _detect_gray_problem_images(self) -> None:
        """CV 分析所有点位底图，把黑白图片点位记进 gray_problem_keys。"""
        import time

        config = load_gray_problem_config(self.config_path)
        if not config.get("enabled"):
            logging.info("黑白问题图检测: 未启用（gray_problem_image.enabled=false）")
            return
        targets: list[tuple[str, str, Path]] = []
        seen: set[tuple[str, str]] = set()
        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            if not algo_type:
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                image_name = str(item.get("imageName") or "").strip()
                if not image_name or (algo_type, image_name) in seen:
                    continue
                path = self._gray_problem_base_path(algo_type, image_name)
                if path is None:
                    continue
                seen.add((algo_type, image_name))
                targets.append((algo_type, image_name, path))
        if not targets:
            logging.info("黑白问题图检测: 没有可分析的底图")
            return
        started = time.monotonic()
        logging.info("黑白问题图检测开始: %d 张", len(targets))

        def _analyze_one(target: tuple[str, str, Path]) -> None:
            algo_type, image_name, path = target
            stats = analyze_gray_image(path, config)
            if not stats.get("is_gray"):
                return
            with self.overlay_lock:
                self.gray_problem_keys.add((algo_type, image_name))
                self.gray_problem_stats[(algo_type, image_name)] = stats
            logging.info(
                "黑白问题图命中: %s/%s（灰度 %.1f%%，有彩 %.2f%%，明显彩色 %.3f%%，"
                "成片彩色 %.4f%%，平均色度 %.2f，框占比 %.2f%%）",
                algo_type,
                image_name,
                stats["gray_ratio"] * 100.0,
                stats.get("strong_ratio", 0.0) * 100.0,
                stats.get("high_chroma_ratio", 0.0) * 100.0,
                stats.get("solid_ratio", 0.0) * 100.0,
                stats["mean_chroma"],
                stats["box_ratio"] * 100.0,
            )

        workers = min(4, max(1, (os.cpu_count() or 1)))
        if workers <= 1 or len(targets) <= 1:
            for target in targets:
                _analyze_one(target)
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(_analyze_one, targets))
        logging.info(
            "黑白问题图检测完成: %d/%d 张命中，耗时 %.2fs",
            len(self.gray_problem_keys),
            len(targets),
            time.monotonic() - started,
        )

    def _apply_gray_problem_images(self) -> None:
        """黑白问题图：直接判为「问题图片」(auditStatus=3)，并整体排到该类别末尾。"""
        keys = getattr(self, "gray_problem_keys", None)
        if not keys:
            return
        marked = 0
        kept = 0
        moved = 0
        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            images = stat.get("imagesData") or []
            head: list[Any] = []
            tail: list[Any] = []
            for item in images:
                if not isinstance(item, dict):
                    head.append(item)
                    continue
                key = (algo_type, str(item.get("imageName") or "").strip())
                if key not in keys:
                    head.append(item)
                    continue
                current = status_value(item.get("auditStatus"))
                if current in (1, 2):
                    # 人工已判定「对/错」的不覆盖，只保留人工结论
                    kept += 1
                elif current != 3:
                    marked += 1
                    item["auditStatus"] = 3
                tail.append(item)
            if tail and len(tail) != len(images):
                moved += len(tail)
                stat["imagesData"] = head + tail
        logging.info(
            "黑白问题图: %d 张命中（新判定 %d 张，保留人工结论 %d 张），%d 张已排到类别末尾",
            len(keys),
            marked,
            kept,
            moved,
        )
        self._clamp_position()

    # === /patch-gray-problem-image ===

'''

PATCHES = [
    {
        "label": "模块级：配置加载 + CV 黑白判定",
        "expect": 1,
        "skip_if": "def analyze_gray_image(",
        "old": (
            "OVERLAY_ZOOM_DEFAULT = 1.5\n"
            "OVERLAY_MAX_WIDTH_DEFAULT = 2880\n"
            "\n"
            "\n"
            "def _overlay_normalize_mode(value: Any) -> str:\n"
        ),
        "new": (
            "OVERLAY_ZOOM_DEFAULT = 1.5\n"
            "OVERLAY_MAX_WIDTH_DEFAULT = 2880\n"
            "\n"
            "\n" + MODULE_BLOCK + "def _overlay_normalize_mode(value: Any) -> str:\n"
        ),
    },
    {
        "label": "__init__：预渲染前做黑白检测",
        "expect": 1,
        "skip_if": "self._detect_gray_problem_images()",
        "old": (
            "        # === /patch-overlay-image-mode ===\n"
            "        if self.detail_zip is not None:\n"
            "            try:\n"
            "                self._warm_overlay_cache()\n"
        ),
        "new": INIT_HOOK + (
            "            try:\n"
            "                self._warm_overlay_cache()\n"
        ),
    },
    {
        "label": "render_overlay：黑白问题图强制 plain（不画框）",
        "expect": 1,
        "skip_if": "gray_problem_keys\", ()):\n            active = \"plain\"",
        "old": (
            "        if plain:\n"
            '            active = "plain"\n'
            '        zoom = float(getattr(self, "image_zoom", OVERLAY_ZOOM_DEFAULT) or 1.0)\n'
        ),
        "new": (
            "        if plain:\n"
            '            active = "plain"\n'
            "        # === patch-gray-problem-image ===\n"
            "        # 黑白问题图不画任何识别框（省掉 opencv/PIL 绘框）\n"
            "        if (algo_type, image_name) in getattr(self, \"gray_problem_keys\", ()):\n"
            '            active = "plain"\n'
            "        # === /patch-gray-problem-image ===\n"
            '        zoom = float(getattr(self, "image_zoom", OVERLAY_ZOOM_DEFAULT) or 1.0)\n'
        ),
    },
    {
        "label": "_run_batch_inference：计数器加黑白跳过",
        "expect": 1,
        "skip_if": "skipped_gray = 0",
        "old": (
            "        skipped_confirmed = 0\n"
            "        skipped_algo = 0\n"
        ),
        "new": (
            "        skipped_confirmed = 0\n"
            "        skipped_algo = 0\n"
            "        skipped_gray = 0  # patch-gray-problem-image\n"
        ),
    },
    {
        "label": "_run_batch_inference：黑白问题图不做 ONNX 推理",
        "expect": 1,
        "skip_if": "skipped_gray += 1",
        "old": (
            "                src = self.image_tree / algo_type / image_name\n"
            "                if not src.is_file():\n"
            "                    continue\n"
            '                recognition = str(item.get("recognition") or "")\n'
        ),
        "new": (
            "                src = self.image_tree / algo_type / image_name\n"
            "                if not src.is_file():\n"
            "                    continue\n"
            "                # === patch-gray-problem-image ===\n"
            "                # 黑白问题图已直接判为「问题图片」，不做 ONNX 推理\n"
            "                if (algo_type, image_name) in getattr(self, \"gray_problem_keys\", ()):\n"
            "                    skipped_gray += 1\n"
            "                    continue\n"
            "                # === /patch-gray-problem-image ===\n"
            '                recognition = str(item.get("recognition") or "")\n'
        ),
    },
    {
        "label": "_run_batch_inference：日志带上黑白跳过数",
        "expect": 1,
        "skip_if": "跳过黑白问题图 %d 张",
        "old": (
            "        if not pending:\n"
            "            logging.info(\n"
            '                "推理聚焦：无未确认待推理图片，跳过加载 ONNX（跳过已确认 %d 张，跳过非目标算法 %d 张）",\n'
            "                skipped_confirmed,\n"
            "                skipped_algo,\n"
            "            )\n"
            "            return\n"
            "        logging.info(\n"
            '            "推理聚焦：待推理 %d 张，跳过已确认 %d 张，跳过非目标算法 %d 张",\n'
            "            len(pending),\n"
            "            skipped_confirmed,\n"
            "            skipped_algo,\n"
            "        )\n"
        ),
        "new": (
            "        if not pending:\n"
            "            logging.info(\n"
            '                "推理聚焦：无未确认待推理图片，跳过加载 ONNX"\n'
            '                "（跳过已确认 %d 张，跳过非目标算法 %d 张，跳过黑白问题图 %d 张）",\n'
            "                skipped_confirmed,\n"
            "                skipped_algo,\n"
            "                skipped_gray,\n"
            "            )\n"
            "            return\n"
            "        logging.info(\n"
            '            "推理聚焦：待推理 %d 张，跳过已确认 %d 张，跳过非目标算法 %d 张，跳过黑白问题图 %d 张",\n'
            "            len(pending),\n"
            "            skipped_confirmed,\n"
            "            skipped_algo,\n"
            "            skipped_gray,\n"
            "        )\n"
        ),
    },
    {
        "label": "ReviewSession：新增检测/落判方法",
        "expect": 1,
        "skip_if": "def _apply_gray_problem_images(",
        "old": (
            "    # === /patch-annotation-overlay ===\n"
            "\n"
            "    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:\n"
        ),
        "new": (
            "    # === /patch-annotation-overlay ===\n"
            "\n" + METHODS_BLOCK +
            "    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:\n"
        ),
    },
    {
        "label": "__init__ 末尾：落判 + 排到末尾",
        "expect": 1,
        "skip_if": "self._apply_gray_problem_images()",
        "old": (
            "        validate_reviewed_package(self.accuracy, self.image_tree)\n"
            "        self._log_detail_recognition_coverage()\n"
        ),
        "new": (
            "        # === patch-gray-problem-image ===\n"
            "        # 放在历史标注回填之后：黑白问题图的判定不被历史结果覆盖。\n"
            "        try:\n"
            "            self._apply_gray_problem_images()\n"
            "        except Exception as exc:\n"
            "            logging.warning(\"黑白问题图落判失败: %s\", exc)\n"
            "        # === /patch-gray-problem-image ===\n"
            "        validate_reviewed_package(self.accuracy, self.image_tree)\n"
            "        self._log_detail_recognition_coverage()\n"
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


def upgrade_gray_config(pending: list) -> int:
    """已有配置升级：补上「成片彩色」两个阈值键（幂等，缺什么补什么）。

    老版本写进 config 的 gray_problem_image 段没有 solid_erode / max_solid_ratio，
    缺了它们只能靠代码默认值，规格不自证；这里就地补齐，顺带修正高彩阈值的注释。
    """
    solid_keys = (
        "  # 成片彩色检测：对红/绿像素先腐蚀 solid_erode 次，滤掉平台推理框的细线（2~4 像素宽），\n"
        "  # 剩下的就是实心彩色块（红色按钮、指示灯、黄色铭牌）\n"
        "  solid_erode: 3\n"
        "  # 成片彩色块占比上限：0.002%（640 边长约 5 像素）——等同于「画面里不允许有成片彩色」。\n"
        "  # 真黑白图实测 0%；灰白柜体 + 三个红按钮的正常彩照约 0.7%，按正常彩色图处理\n"
        "  max_solid_ratio: 0.00002\n"
    )
    stale_comment = "  # 「明显彩色」像素占比上限：0.05%（640 边长约 115 像素）\n"
    fixed_comment = "  # 「明显彩色」像素占比上限：0.03%（640 边长约 69 像素）\n"
    changed = 0
    queued = {item[0]: index for index, item in enumerate(pending)}
    for config_path in CONFIGS:
        if not config_path.is_file():
            continue
        index = queued.get(config_path)
        if index is None:
            text, has_bom, has_crlf = read_raw(config_path)
        else:
            _, text, has_bom, has_crlf = pending[index]
        if "gray_problem_image:" not in text:
            continue
        updated = text.replace(stale_comment, fixed_comment) if "0.0003" in text else text
        if "max_solid_ratio" not in updated:
            lines = updated.split("\n")
            for position, line in enumerate(lines):
                if line.strip().startswith("max_high_chroma_ratio:"):
                    lines[position + 1:position + 1] = solid_keys.rstrip("\n").split("\n")
                    updated = "\n".join(lines)
                    break
        if updated == text:
            continue
        if index is None:
            pending.append((config_path, updated, has_bom, has_crlf))
            queued[config_path] = len(pending) - 1
        else:
            pending[index] = (config_path, updated, has_bom, has_crlf)
        print(f"[OK]   config 升级: {config_path.name}（成片彩色阈值）")
        changed += 1
    if changed:
        print(f"[INFO] 共升级 {changed} 份配置")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="黑白问题图自动判定（CV 分析）")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, _, _ = read_raw(INTERACTIVE)
    if "def _warm_overlay_cache" not in text or "OVERLAY_MAX_WIDTH_DEFAULT" not in text:
        print("[ERROR] 请先应用 patch-annotation-overlay.py / patch-overlay-image-mode.py")
        return 1

    errors = 0
    pending: list[tuple[Path, str, bool, bool]] = []
    errors += apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)

    config_patch = [
        {
            "label": "config: gray_problem_image 段",
            "expect": 1,
            "skip_if": "gray_problem_image:",
            "old": "# === /patch-calib-box-color ===\n",
            "new": "# === /patch-calib-box-color ===\n" + CONFIG_BLOCK,
        }
    ]
    for config_path in CONFIGS:
        errors += apply_patches(config_path, config_patch, args.dry_run, pending)

    errors += upgrade_gray_config(pending)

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
