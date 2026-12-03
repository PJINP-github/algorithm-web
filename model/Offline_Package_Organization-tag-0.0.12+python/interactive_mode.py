from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass
import errno
import glob
import html
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import sys
import threading
import subprocess
import zipfile
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlparse

from annotation_db import (
    AnnotationDatabase,
    find_metadata_value,
    normalize_recognition_for_store,
)
from rebuild_sources import TestCodePackageRejected
from ai_review_mcp import ai_events, handle_mcp_request


_MISSING_IMAGE_CACHE: bytes | None = None


def load_missing_image_bytes() -> bytes:
    """优先读项目根 sources/images/Image_missing.jpg，否则生成 1x1 JPEG。"""
    global _MISSING_IMAGE_CACHE
    if _MISSING_IMAGE_CACHE is not None:
        return _MISSING_IMAGE_CACHE
    model_root = Path(__file__).resolve().parent
    project_root = model_root.parent.parent
    fallback = project_root / "sources" / "images" / "Image_missing.jpg"
    if fallback.is_file():
        try:
            _MISSING_IMAGE_CACHE = fallback.read_bytes()
            return _MISSING_IMAGE_CACHE
        except OSError:
            pass
    try:
        from PIL import Image
        import io as _io
        img = Image.new("RGB", (640, 480), (192, 192, 192))
        buf = _io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        data = buf.getvalue()
        try:
            fallback.parent.mkdir(parents=True, exist_ok=True)
            fallback.write_bytes(data)
        except OSError:
            pass
        _MISSING_IMAGE_CACHE = data
        return data
    except ImportError:
        _MISSING_IMAGE_CACHE = bytes([0xFF, 0xD8, 0xFF, 0xD9])
        return _MISSING_IMAGE_CACHE


def _load_authority_theme_palette(model_root: Path) -> dict:
    """从 model/authority.yaml 读取 Theme.active 对应色板。"""
    project_root = model_root.parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return {}
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    theme_cfg = data.get("Theme") or {}
    active = str(theme_cfg.get("active") or "").strip() or "gray"
    palettes = theme_cfg.get("themes") or {}
    if not isinstance(palettes, dict):
        return {}
    palette = palettes.get(active)
    return palette if isinstance(palette, dict) else {}


def load_authority_recheck_wrong_problem(model_root: Path) -> bool:
    """从 model/authority.yaml 读取 Offline_Review.recheck_wrong_and_problem。"""
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return False
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return False
    value = block.get("recheck_wrong_and_problem")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("y", "yes", "true", "1")
    return False


def load_authority_review_snapshot_enabled(model_root: Path) -> bool:
    """从 model/authority.yaml 读取 Offline_Review.review_snapshot_enabled。默认 False（关闭）。"""
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return False
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return False
    value = block.get("review_snapshot_enabled")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("y", "yes", "true", "1")
    return False


def load_authority_abnormal_hotkey(model_root: Path) -> str:
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return "."
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return "."
    if not isinstance(data, dict):
        return "."
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return "."
    return str(block.get("abnormal_hotkey", ".")).strip() or "."


# === patch-abnormal-type-hotkeys ===
# 偏移 / 模糊 / 遮掩 / 失误 四个按钮的快捷键（authority.yaml -> Offline_Review.abnormal_hotkeys）
ABNORMAL_TYPE_KEYS: tuple[tuple[str, str], ...] = (
    ("offset", "偏移"),
    ("blur", "模糊"),
    ("occlusion", "遮掩"),
    ("mistake", "失误"),
)
DEFAULT_ABNORMAL_TYPE_HOTKEYS = {"offset": "z", "blur": "x", "occlusion": "c", "mistake": "v"}
DEFAULT_CLEAR_STATUS_HOTKEY = " "


def _normalize_hotkey_text(value: Any) -> str:
    """把配置里的键位写法统一：space/空格 → 单个空格；其余原样返回。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    text = str(value)
    if text.strip().lower() in ("space", "spacebar", "空格"):
        return " "
    return text


def load_authority_abnormal_type_hotkeys(model_root: Path) -> dict[str, str]:
    """读取 Offline_Review.abnormal_hotkeys（偏移/模糊/遮掩/失误）与 clear_status_hotkey。

    返回 {"offset": ..., "blur": ..., "occlusion": ..., "mistake": ..., "clear": ...}。
    - abnormal_hotkeys 缺省或某键留空 → 用默认 z / x / c / v；
    - clear_status_hotkey 缺省 → 空格；显式写成空串表示禁用；
    - 键名也接受中文（偏移/模糊/遮掩/失误）。
    """
    result = dict(DEFAULT_ABNORMAL_TYPE_HOTKEYS)
    result["clear"] = DEFAULT_CLEAR_STATUS_HOTKEY

    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return result
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return result
    if not isinstance(data, dict):
        return result
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return result

    configured = block.get("abnormal_hotkeys")
    if isinstance(configured, dict):
        for key, alias in ABNORMAL_TYPE_KEYS:
            raw = configured.get(key, configured.get(alias))
            text = _normalize_hotkey_text(raw)
            if text.strip():
                result[key] = text

    if "clear_status_hotkey" in block:
        result["clear"] = _normalize_hotkey_text(block.get("clear_status_hotkey"))
    return result

# === /patch-abnormal-type-hotkeys ===


def load_authority_auto_offset_threshold(model_root: Path) -> float:
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return 0.0
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return 0.0
    if not isinstance(data, dict):
        return 0.0
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return 0.0
    auto_block = block.get("auto_abnormal") or {}
    if not isinstance(auto_block, dict):
        return 0.0
    value = auto_block.get("auto_offset_iou_threshold", 0.0)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def load_authority_auto_offset_threshold(model_root: Path) -> float:
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return 0.0
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return 0.0
    if not isinstance(data, dict):
        return 0.0
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return 0.0
    auto_block = block.get("auto_abnormal") or {}
    if not isinstance(auto_block, dict):
        return 0.0
    
    # 必须是 true 才开启
    if not auto_block.get("enabled", False):
        return 0.0
        
    value = auto_block.get("auto_offset_threshold", 0.0)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def load_authority_ref_panel_width(model_root: Path) -> int:
    """从 model/authority.yaml 读取 Offline_Review.ref_panel_width。默认 120。"""
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return 120
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return 120
    if not isinstance(data, dict):
        return 120
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return 120
    try:
        return max(80, int(block.get("ref_panel_width", 120)))
    except (ValueError, TypeError):
        return 120


# === patch-detail-iou ===
def load_authority_detail_iou_threshold(model_root: Path) -> float:
    """从 model/authority.yaml 读取 Offline_Review.detail_iou_threshold。默认 0.5。"""
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return 0.5
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return 0.5
    if not isinstance(data, dict):
        return 0.5
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return 0.5
    value = block.get("detail_iou_threshold", 0.5)
    try:
        threshold = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, threshold))


def _detail_area_rect(area: Any) -> tuple[float, float, float, float] | None:
    """把区域规范化为外接矩形 (x1,y1,x2,y2)。
    支持：[x1,y1,x2,y2,...] 扁平坐标、[[x,y],...] 顶点、[{'x':..,'y':..},...]、
    {'areas': [...]} / {'points': [...]} 包装。
    """
    if area is None:
        return None
    if isinstance(area, dict):
        for key in ("areas", "points", "bbox", "roi"):
            if key in area:
                return _detail_area_rect(area[key])
        return None
    if isinstance(area, (list, tuple)):
        if not area:
            return None
        first = area[0]
        if isinstance(first, (list, tuple)) and len(first) >= 2:
            xs: list[float] = []
            ys: list[float] = []
            for point in area:
                if isinstance(point, (list, tuple)) and len(point) >= 2:
                    try:
                        xs.append(float(point[0]))
                        ys.append(float(point[1]))
                    except (TypeError, ValueError):
                        return None
            if not xs:
                return None
            return (min(xs), min(ys), max(xs), max(ys))
        if isinstance(first, dict):
            xs = []
            ys = []
            for point in area:
                if isinstance(point, dict):
                    try:
                        xs.append(float(point.get("x")))
                        ys.append(float(point.get("y")))
                    except (TypeError, ValueError):
                        return None
            if not xs:
                return None
            return (min(xs), min(ys), max(xs), max(ys))
        flat: list[float] = []
        for value in area:
            try:
                flat.append(float(value))
            except (TypeError, ValueError):
                return None
        if len(flat) >= 4:
            return (
                min(flat[0::2]),
                min(flat[1::2]),
                max(flat[0::2]),
                max(flat[1::2]),
            )
    return None


def _detail_first_rect(candidates: list[Any]) -> tuple[float, float, float, float] | None:
    for candidate in candidates:
        rect = _detail_area_rect(candidate)
        if rect is not None and rect[2] > rect[0] and rect[3] > rect[1]:
            return rect
    return None


def _detail_mark_polygons(record: dict[str, Any], algo_type: str) -> list[Any]:
    """标定框候选（按优先级）：
    1) record.req.parameter[algo_type].on_intersection_output[*].points
    2) record.areas（规范化副本）
    明确排除 record.marks / req.parameter[algo_type].marks（刻度点，不是框）。
    """
    candidates: list[Any] = []
    req = record.get("req") if isinstance(record.get("req"), dict) else {}
    parameter = req.get("parameter") if isinstance(req.get("parameter"), dict) else {}
    block: Any = parameter.get(algo_type) if isinstance(parameter, dict) else None
    if not isinstance(block, dict):
        block = parameter if isinstance(parameter, dict) else None
    if isinstance(block, dict):
        for entry in block.get("on_intersection_output") or []:
            if isinstance(entry, dict) and entry.get("points") is not None:
                candidates.append(entry.get("points"))
    areas = record.get("areas")
    if isinstance(areas, list):
        for area in areas:
            candidates.append(area)
    return candidates


# === patch-annotation-overlay ===
# 标注页三框：小识别框(黄) / 推理结果大框(青) / 标定框(蓝虚线)。
# 仅在包内含 detail_*.zip 时启用；无 detail 的包不走到这里。
OVERLAY_SMALL_COLOR = (255, 214, 10)
OVERLAY_OUTER_COLOR = (0, 232, 255)
OVERLAY_CALIB_COLOR = (36, 148, 255)
OVERLAY_SMALL_WIDTH = 2
OVERLAY_OUTER_WIDTH = 3
OVERLAY_CALIB_WIDTH = 3
# Linux 上没有 Windows 字体。DejaVu 能加载但不含汉字，中文会画成方框。
_OVERLAY_SIMHEI = str(
    Path(__file__).resolve().parent.parent / "trueno3_src-master-0.0.10" / "src" / "SimHei.ttf"
)
OVERLAY_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    _OVERLAY_SIMHEI,
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)


# === patch-overlay-image-mode ===
# config-*.yaml 的 Annotation_Image_Mode：标注页主图怎么出图。
#   default —— 底图取 image_result_*.zip 的平台渲染图（OpenCV 已画好推理框），
#              先适当放大，再叠加黄色小目标框（序号+状态+置信度）
#   overlay —— 底图取 detail 包内原图，叠加小目标框/推理大框/标定框三层
#   plain   —— 同 default 底图，但不画任何识别框
OVERLAY_MODES = ("default", "overlay", "plain")
OVERLAY_MODE_DEFAULT = "overlay"
OVERLAY_MODE_ALIASES = {
    "platform": "default",
    "result": "default",
    "orig": "overlay",
    "raw": "plain",
}
OVERLAY_ZOOM_DEFAULT = 1.5
OVERLAY_MAX_WIDTH_DEFAULT = 2880


# === patch-gray-problem-image ===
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
    # 不适用本判定的算法类别：这些类别即使是黑白图片也放行，交人工判定
    "exclude_algo_types": [],
    # 只对这些类别生效（白名单）；为空表示全部类别都适用
    "include_algo_types": [],
}


def _gray_problem_pattern_match(algo_type: str, patterns: Any) -> bool:
    """algo_type 是否命中 patterns 中的任一项（支持 * 通配，如 switch_*）。"""
    from fnmatch import fnmatchcase

    name = str(algo_type or "").strip()
    if not name:
        return False
    if isinstance(patterns, str):
        patterns = patterns.replace("，", ",").split(",")
    for raw in patterns or ():
        pattern = str(raw or "").strip()
        if not pattern:
            continue
        if pattern == name or fnmatchcase(name, pattern):
            return True
    return False


def gray_problem_algo_enabled(algo_type: str, config: dict[str, Any] | None = None) -> bool:
    """该算法类别是否参与黑白问题图判定。

    include_algo_types 非空时只对其中列出的类别生效；
    exclude_algo_types 列出的类别一律放行（黑白也交人工判定）。
    """
    config = GRAY_PROBLEM_DEFAULTS if config is None else config
    if not str(algo_type or "").strip():
        return False
    include = config.get("include_algo_types") or []
    exclude = config.get("exclude_algo_types") or []
    if include and not _gray_problem_pattern_match(algo_type, include):
        return False
    if exclude and _gray_problem_pattern_match(algo_type, exclude):
        return False
    return True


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
    for key in ("include_algo_types", "exclude_algo_types"):
        if key in section:
            config[key] = _gray_problem_algo_list(section[key])
    # 容错：这两个列表误写到顶层（漏缩进）时同样生效
    for key in ("include_algo_types", "exclude_algo_types"):
        extra = _gray_problem_algo_list(data.get(key))
        if extra:
            merged = list(config.get(key) or [])
            merged.extend(extra)
            config[key] = list(dict.fromkeys(merged))
    config["analysis_side"] = int(config["analysis_side"] or 0)
    return config


def _gray_problem_algo_list(value: Any) -> list[str]:
    """把类别配置规整成列表：支持 YAML 列表、逗号分隔字符串、None。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = value.replace("，", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        logging.warning("gray_problem_image 类别列表需为列表或逗号分隔字符串，已忽略: %r", value)
        return []
    return [item.strip() for item in raw_items if item and item.strip()]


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


# === patch-overlay-label-font ===
# 小目标黄框文字字号默认值；config-*.yaml 的 Annotation_Label_Font_* 可覆盖。
# 字号 = 图宽 × (框宽 / 图宽) × SCALE，再夹到 [MIN, MAX]，小框只配小字号。
OVERLAY_LABEL_FONT_SCALE = 0.7
OVERLAY_LABEL_FONT_MIN = 12
OVERLAY_LABEL_FONT_MAX = 36
# === /patch-overlay-label-font ===


def _overlay_normalize_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = OVERLAY_MODE_ALIASES.get(text, text)
    return text if text in OVERLAY_MODES else OVERLAY_MODE_DEFAULT


def _overlay_image_size(path: Path) -> tuple[int, int]:
    """只读文件头取尺寸，避免为算缩放把整张图完整解码两遍。"""
    try:
        from PIL import Image as PILImage

        with PILImage.open(path) as source:
            return source.size
    except Exception:
        return (0, 0)


# === /patch-overlay-image-mode ===
def _detail_instance_boxes(record: dict[str, Any]) -> list[dict[str, Any]]:
    """模型推理的逐个小目标框。

    优先用 detail.json 的 targets：每个目标一条，自带 idx / name / conf / box，
    是这批点位唯一可靠的逐目标来源。
    只有并集外接框（outer_rect）时才回退解析 algo_log 的 `result: {...}` 行，
    并且要求解析结果与自身大框对得上——导出日志里会混进其它点位的日志块，
    不做校验就会把别人的框画到本图上（真实踩过的坑）。
    """
    if not isinstance(record, dict):
        return []
    boxes = _detail_target_boxes(record)
    if boxes:
        return boxes
    return _overlay_assign_idx(record, _detail_log_boxes(record))


def _detail_box_rect(box: Any) -> list[int] | None:
    """把 box（4 点多边形 / [x1,y1,x2,y2]）统一成 [x1,y1,x2,y2]；解析不了返回 None。"""
    if not isinstance(box, (list, tuple)) or len(box) < 2:
        return None
    try:
        if all(isinstance(point, (list, tuple)) and len(point) >= 2 for point in box):
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
        elif len(box) == 4 and all(isinstance(value, (int, float)) for value in box):
            xs = [float(box[0]), float(box[2])]
            ys = [float(box[1]), float(box[3])]
        else:
            return None
    except (TypeError, ValueError):
        return None
    return [
        int(round(min(xs))),
        int(round(min(ys))),
        int(round(max(xs))),
        int(round(max(ys))),
    ]


def _detail_target_boxes(record: dict[str, Any]) -> list[dict[str, Any]]:
    """detail.json 的 targets 逐目标框（自带 idx/name/conf/box，最可靠）。

    单个 targets 可能是「正常」这类整图结论（外观类），覆盖整幅画面的黄框
    会在绘制阶段被跳过，这里照原样返回即可。
    """
    targets = record.get("targets")
    if not isinstance(targets, list):
        return []
    boxes: list[dict[str, Any]] = []
    for item in targets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name or name == "outer_rect":
            continue
        rect = _detail_box_rect(item.get("box"))
        if rect is None:
            continue
        try:
            conf = float(item.get("conf") or 0.0)
        except (TypeError, ValueError):
            conf = 0.0
        box: dict[str, Any] = {"name": name, "conf": conf, "box": rect}
        idx = item.get("idx")
        if idx not in (None, ""):
            box["idx"] = str(idx)
        boxes.append(box)
    return boxes


def _detail_log_boxes(record: dict[str, Any]) -> list[dict[str, Any]]:
    """从 algo_log 的 `result: {...}` 行还原逐目标框（老包没有 targets 时的兜底）。

    日志可能混入其它点位的日志块，所以只有当某条 result 的框与自身「推理结果
    大框」对得上时才采用；对不上就一条都不画，宁缺毋滥。
    """
    log = record.get("algo_log")
    if not isinstance(log, str) or "result: {" not in log:
        return []
    import ast

    outer = _detail_outer_rect(record)
    fallback: list[dict[str, Any]] = []
    for line in log.splitlines():
        text = line.strip()
        if not text.startswith("result: ") or "{" not in text:
            continue
        try:
            raw = ast.literal_eval(text[len("result: "):])
        except (ValueError, SyntaxError):
            continue
        if not isinstance(raw, dict):
            continue
        boxes: list[dict[str, Any]] = []
        for item in raw.values():
            if not isinstance(item, dict) or "box" not in item:
                continue
            rect = _detail_box_rect(item.get("box"))
            if rect is None:
                continue
            try:
                boxes.append({
                    "name": str(item.get("cls_name") or ""),
                    "conf": float(item.get("conf") or 0.0),
                    "box": rect,
                })
            except (TypeError, ValueError):
                continue
        if not boxes:
            continue
        if outer is None:
            # 没有并集框可校验：沿用旧行为，取第一条能解析的 result
            if not fallback:
                fallback = boxes
            continue
        if _detail_boxes_match_outer(boxes, outer):
            return boxes
    return fallback if outer is None else []


def _detail_boxes_match_outer(
    boxes: list[dict[str, Any]],
    outer: tuple[float, float, float, float],
) -> bool:
    """逐目标框是否大体落在自身推理大框内（一半以上的框有交集即算对上）。"""
    ox1, oy1, ox2, oy2 = outer
    hit = 0
    for item in boxes:
        x1, y1, x2, y2 = item["box"]
        ix = max(0.0, min(float(x2), ox2) - max(float(x1), ox1))
        iy = max(0.0, min(float(y2), oy2) - max(float(y1), oy1))
        area = max(1.0, float((x2 - x1) * (y2 - y1)))
        if (ix * iy) / area >= 0.2:
            hit += 1
    return hit >= max(1, int(len(boxes) * 0.5 + 0.5))


def _overlay_assign_idx(record: dict[str, Any], boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给每个小框配上 detail.json 自带的 result_items[].idx。

    序号取自 detail.json，不是渲染时的自增计数：同一张图里 `result:` 的键是
    检测槽位（类别被过滤后可能 0/1/5/6 跳号），而 result_items[].idx 才是
    平台展示的目标序号（1/2/3/4）。result_items 可能含「识别为空」占位项
    （无 box），所以优先按 conf 精确匹配，匹配不到再按非空项顺序兜底。
    """
    items = record.get("result_items") if isinstance(record, dict) else None
    candidates: list[Any] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict) or item.get("empty") is True:
                continue
            candidates.append(item)

    used: set[int] = set()
    for order, box in enumerate(boxes, 1):
        slot_hit = -1
        for slot, item in enumerate(candidates):
            if slot in used:
                continue
            try:
                if abs(float(item.get("conf")) - float(box.get("conf"))) < 1e-9:
                    slot_hit = slot
                    break
            except (TypeError, ValueError):
                continue
        if slot_hit < 0:
            for slot in range(len(candidates)):
                if slot not in used:
                    slot_hit = slot
                    break
        if slot_hit < 0:
            box["idx"] = str(order)
            continue
        used.add(slot_hit)
        idx = candidates[slot_hit].get("idx")
        box["idx"] = str(idx) if idx not in (None, "") else str(order)
    return boxes


def _detail_outer_rect(record: dict[str, Any]) -> tuple[float, float, float, float] | None:
    """推理结果大框：results[*].pos[*].areas 的并集外接矩形。"""
    if not isinstance(record, dict):
        return None
    return _detail_first_rect(_detail_result_polygons(record))


def _overlay_dashed_line(draw: Any, start: tuple[int, int], end: tuple[int, int],
                         color: tuple[int, int, int], width: int,
                         dash: int = 14, gap: int = 9) -> None:
    import math

    x1, y1 = start
    x2, y2 = end
    length = math.hypot(x2 - x1, y2 - y1)
    if length < 1:
        return
    dx, dy = (x2 - x1) / length, (y2 - y1) / length
    offset = 0.0
    while offset < length:
        stop = min(offset + dash, length)
        draw.line(
            [(x1 + dx * offset, y1 + dy * offset), (x1 + dx * stop, y1 + dy * stop)],
            fill=color,
            width=width,
        )
        offset = stop + gap


def render_overlay_image(
    base_path: Path,
    record: dict[str, Any] | None,
    algo_type: str,
    mode: str = "overlay",
    scale: float = 1.0,
    max_width: int = 0,
    label_font_scale: float = 0.0,
    label_font_min: int = 0,
    label_font_max: int = 0,
) -> bytes:
    """按模式把识别框画到底图上，返回 JPEG 字节。

    mode=default：底图是 image_result 平台渲染图，先放大 scale 倍，只画黄色小框；
    mode=overlay：底图是 detail 原图，画小框/大框/标定框三层；
    record 为空时只返回（可能已放大的）底图。
    """
    import io as _io

    from PIL import Image as PILImage, ImageDraw, ImageFont

    mode = _overlay_normalize_mode(mode)
    with PILImage.open(base_path) as source:
        image = source.convert("RGB")
    source_width, source_height = image.size
    factor = float(scale) if mode == "default" else 1.0
    if factor <= 0:
        factor = 1.0
    if max_width and source_width and source_width * factor > max_width:
        factor = max_width / source_width
    if abs(factor - 1.0) > 1e-6 and source_width and source_height:
        image = image.resize(
            (
                max(1, int(round(source_width * factor))),
                max(1, int(round(source_height * factor))),
            ),
            PILImage.LANCZOS,
        )
    width, height = image.size
    factor = width / source_width if source_width else 1.0
    draw = ImageDraw.Draw(image, "RGBA")

    if isinstance(record, dict):
        polygon = _detail_raw_points(record, algo_type)
        if polygon and mode == "overlay":
            points = [
                (int(round(point[0] * factor)), int(round(point[1] * factor)))
                for point in polygon
                if len(point) >= 2
            ]
            for index in range(len(points)):
                _overlay_dashed_line(
                    draw, points[index], points[(index + 1) % len(points)],
                    OVERLAY_CALIB_COLOR, OVERLAY_CALIB_WIDTH,
                )

        outer = _detail_outer_rect(record)
        if outer and mode == "overlay":
            x1 = max(1, int(round(outer[0] * factor)))
            y1 = max(1, int(round(outer[1] * factor)))
            x2 = min(width - 2, int(round(outer[2] * factor)))
            y2 = min(height - 2, int(round(outer[3] * factor)))
            if x2 > x1 and y2 > y1:
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_OUTER_COLOR,
                               width=OVERLAY_OUTER_WIDTH)

        boxes = _detail_instance_boxes(record)
        if boxes:
            # === patch-overlay-label-font ===
            # 字号 = 图宽 × (框宽/图宽) × 系数，再夹到 [min, max]：小框只配小字号。
            label_scale = float(label_font_scale or OVERLAY_LABEL_FONT_SCALE)
            label_min = int(label_font_min or OVERLAY_LABEL_FONT_MIN)
            label_max = int(label_font_max or OVERLAY_LABEL_FONT_MAX)
            font_pool: dict[int, tuple[Any, bool]] = {}

            def _label_font(box_width: float) -> tuple[Any, int, bool]:
                ratio = (box_width / width) if width else 0.0
                size = int(round(width * ratio * label_scale))
                size = max(label_min, min(label_max, size))
                cached = font_pool.get(size)
                if cached is not None:
                    return cached[0], size, cached[1]
                loaded = None
                for candidate in OVERLAY_FONT_CANDIDATES:
                    try:
                        loaded = ImageFont.truetype(candidate, size)
                        break
                    except (OSError, ValueError):
                        continue
                has_cjk = loaded is not None
                if loaded is None:
                    loaded = ImageFont.load_default()
                font_pool[size] = (loaded, has_cjk)
                return loaded, size, has_cjk
            # === /patch-overlay-label-font ===
            for index, item in enumerate(boxes, 1):
                bx1, by1, bx2, by2 = item["box"]
                x1 = max(0, int(round(bx1 * factor)))
                y1 = max(0, int(round(by1 * factor)))
                x2 = min(width - 1, int(round(bx2 * factor)))
                y2 = min(height - 1, int(round(by2 * factor)))
                if x2 <= x1 or y2 <= y1:
                    continue
                # 「正常」这类整图结论框不画：黄框盖满整幅画面反而挡住标注
                if (x2 - x1) * (y2 - y1) >= 0.9 * width * height:
                    continue
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_SMALL_COLOR,
                               width=OVERLAY_SMALL_WIDTH)
                # === patch-overlay-label-font ===
                font, font_size, cjk_ready = _label_font(float(x2 - x1))
                tag = f'{item["name"]} {item["conf"]:.3f}' if cjk_ready else f'{item["conf"]:.3f}'
                number = item.get("idx") or str(index)
                text = f"{number}:{tag}"
                text_width = draw.textlength(text, font=font)
                # 锚在框体右上角向右展开；右边不够时改为右对齐（向左展开）
                text_x = x2 + 4
                text_y = y1 - 2
                anchor = "lb"
                if text_x + text_width > width - 2:
                    text_x = x2 - 2
                    anchor = "rb"
                if text_y - font_size < 1:
                    # 上方空间不足 → 贴框内上沿
                    text_y = y1 + 2
                    anchor = "lt" if anchor == "lb" else "rt"
                draw.text(
                    (text_x, max(0, text_y)),
                    text,
                    font=font,
                    fill=OVERLAY_SMALL_COLOR,
                    anchor=anchor,
                    stroke_width=max(1, min(3, font_size // 12)),
                    stroke_fill=(0, 0, 0),
                )
                # === /patch-overlay-label-font ===

    buffer = _io.BytesIO()
    image.save(buffer, format="JPEG", quality=92, subsampling=0)
    return buffer.getvalue()


def _detail_result_polygons(record: dict[str, Any]) -> list[Any]:
    """推理框候选（按优先级）：
    1) record.results[*].pos[*].areas
    2) record.res_raw.results[*].pos[*].areas
    """
    candidates: list[Any] = []
    for key in ("results", "res_raw"):
        block = record.get(key)
        if not isinstance(block, dict):
            continue
        for result in block.get("results") or []:
            if not isinstance(result, dict):
                continue
            for pos in result.get("pos") or []:
                if isinstance(pos, dict) and pos.get("areas") is not None:
                    candidates.append(pos.get("areas"))
    return candidates


def _detail_coverage(
    mark: tuple[float, float, float, float],
    result: tuple[float, float, float, float],
) -> tuple[float, bool]:
    ax1, ay1, ax2, ay2 = mark
    bx1, by1, bx2, by2 = result
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1) # mark
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1) # result
    
    if area_b <= 0:
        return 0.0, False
        
    coverage = inter / area_b
    # 如果交集的面积等于推理框面积（完全在内部），强制 1.0 避免浮点误差
    if inter > 0 and abs(inter - area_b) < 1e-3:
        coverage = 1.0
        
    warn_bad = False
    # 如果推理框面积远大于标定框(>1.2倍)，且未完全包裹标定框(交集<标定框的90%)
    if area_b > area_a * 1.2 and inter < area_a * 0.9:
        warn_bad = True
        
    return coverage, warn_bad


def _detail_raw_points(record: dict[str, Any], algo_type: str) -> list[list[int]] | None:
    polys = _detail_mark_polygons(record, algo_type)
    if not polys:
        return None
    p = polys[0]
    if isinstance(p, dict):
        p = p.get("points", [])
    if isinstance(p, list) and len(p) > 0 and isinstance(p[0], dict):
        return [[int(pt["x"]), int(pt["y"])] for pt in p]
    if isinstance(p, list) and len(p) >= 4 and not isinstance(p[0], (list, tuple)):
        return [[int(p[i]), int(p[i+1])] for i in range(0, len(p)-1, 2)]
    if isinstance(p, list) and len(p) >= 4 and isinstance(p[0], (list, tuple)):
        return [[int(pt[0]), int(pt[1])] for pt in p]
    return None


def _detail_iou_for_record(record: dict[str, Any], algo_type: str) -> tuple[float, bool, bool]:
    mark = _detail_first_rect(_detail_mark_polygons(record, algo_type))
    result = _detail_first_rect(_detail_result_polygons(record))
    if mark is None:
        return 0.0, False, False
    if result is None:
        return 0.0, False, True
    cov, warn_bad = _detail_coverage(mark, result)
    return cov, warn_bad, False
# === /patch-detail-iou ===


def _luminance(hex_color: str) -> float:
    s = str(hex_color or "").lstrip("#")
    if len(s) != 6:
        return 0.0
    try:
        r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return 0.0
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def _theme_css_override(theme: dict) -> str:
    if not theme:
        return ""
    bg = theme.get("bg") or "#10151b"
    bg_alt = theme.get("bg_alt") or bg
    bg_soft = theme.get("bg_soft") or bg_alt
    text = theme.get("text") or "#eef3f8"
    text_dim = theme.get("text_dim") or "#9eacba"
    line = theme.get("line") or "#334150"
    focus = theme.get("focus") or "#6366f1"
    scheme = "light" if _luminance(bg) > 0.5 else "dark"
    return (
        f"<style>:root{{color-scheme:{scheme};"
        f"--bg:{bg};--panel:{bg_alt};--panel-strong:{bg_soft};"
        f"--text:{text};--muted:{text_dim};--line:{line};--blue:{focus};"
        "}</style>"
    )


def _apply_authority_theme(html: str, theme: dict) -> str:
    css = _theme_css_override(theme)
    if not css or "</head>" not in html:
        return html
    return html.replace("</head>", f"{css}</head>", 1)


STATUS_NAMES = {
    0: "未标注",
    1: "对",
    2: "错",
    3: "问题图片",
}
SAVE_PROBLEM_KEYS = ("save_problem_images", "save_blur_images", "keep_problem_images")
RECOGNITION_RED_KEY = "recognition_red_keywords"
POINT_NAME_RED_KEY = "point_name_red_keywords"
POINT_NAME_END_OPEN_KEY = "End_open"
POINT_NAME_END_CHARACTERS_KEY = "End_characters"
POINT_NAME_END_CHARACTER_COLOR_KEY = "End_character_color"
DEFAULT_ZOOM_KEY = "default_zoom"
AUTO_CLICK_TIMES_KEY = "auto_click_times_ms"
SHOW_AUTO_CLICK_KEY = "show_auto_click"
SHOW_MARK_ALL_CORRECT_KEY = "show_mark_all_correct"
SHOW_MARK_SAME_RECOGNITION_KEY = "show_mark_same_recognition"
# 导出前是否校验“存在异常点位”：yes=首次点击只提示（3s 倒计时）、15s 内二次点击才导出；
# no=不做任何提示与冷却，点击「导出压缩」直接导出。
EXPORT_CONFIRM_ABNORMAL_KEY = "export_confirm_abnormal"
# 导出包（模式 1/M、2/H）是否保留 detail_*.zip：
# 默认 no（不保留）；只有显式写 yes 才把录入用的 detail 包一起带出。
EXPORT_KEEP_DETAIL_ZIP_KEY = "export_keep_detail_zip"
# 辅助原图包 orig_images-*.zip 的导出范围：
# 0=只导出判定为「错」的点位（默认）  1=只导出判定为「问题图片」的点位（含偏移/模糊/遮掩三对象）
# 2=两者都导出
ORIG_IMAGES_EXPORT_MODE_KEY = "orig_images_export_mode"
ORIG_IMAGES_EXPORT_MODE_DEFAULT = 0
ORIG_IMAGES_EXPORT_MODE_STATUSES: dict[int, tuple[int, ...]] = {
    0: (2,),
    1: (3,),
    2: (2, 3),
}
WEB_HOTKEYS_KEY = "web_hotkeys"
NEW_KEYWORDS_KEY = "newkeywords"
DEFAULT_WRONG_KEY = "default_wrong_keywords"
DEFAULT_PROBLEM_KEY = "default_problem_keywords"
EXTRA_XLSX_RECOGNITION_ENABLED_KEY = "extra_xlsx_recognition_enabled"
SHOW_ALGORITHM_DIFF_IN_REPORT_KEY = "show_algorithm_diff_in_report"
EXTRA_XLSX_RECOGNITION_KEY = "extra_xlsx_recognition_keywords"
SHOW_ALGORITHM_NORMAL_KEY = "show_algorithm_normal"
CHECKLIST_IMAGE_WIDTH_ENABLED_KEY = "checklist_image_width_enabled"
ALGO_MAPPING_RULES_KEY = "mapping_rules"
RESULT2_XLSX_PATH_KEY = "result2_xlsx_path"
RESULT2_SEARCH_PATHS_KEY = "result2_xlsx_search_paths"
RESULT2_ALGORITHM_MAPPING_RULES_KEY = "result2_algorithm_mapping_rules"
RESULT2_ALGORITHM_COLUMN_INDEX = 8
# 「算法小类」列里的占位/统计值，不是算法名：'-'、'10个' 之类不参与比对
RESULT2_PLACEHOLDER_NAMES = {"-", "--", "—", "/", "无", "暂无", "未知", "空", "0"}
CHECKLIST_TABLE_REPORT_TITLE = "清单表格："
CHECKLIST_IMAGE_DPI = 96
CHECKLIST_IMAGE_MIN_WIDTH_PX = 8 / 2.54 * CHECKLIST_IMAGE_DPI
CHECKLIST_IMAGE_TARGET_WIDTH_PX = 8.41 / 2.54 * CHECKLIST_IMAGE_DPI
SOLUTION_RULES_KEY = "Assess_the_situation"
SOLUTION_OPTIONAL_KEY = "solution_optional"
SOLUTION_OPTIONAL_SHEET_NAME = "solution_optional"
RESPONSIBLE_RULES_KEY = "responsible_rules"
RESPONSIBLE_VALUES = ("算法调试", "现场调试", "误报无需调试")
SESSION_STATE_DIRNAME = ".review_state"
STATE_TTL_SECONDS = 24 * 60 * 60
SESSION_BACKUP_DIRNAME = "images"
OUTER_INNER_PATTERN = re.compile(r"^(accuracy|image_result)_.+\.zip$", re.IGNORECASE)
DEFAULT_WEB_HOTKEYS = {
    "previous": "ArrowLeft",
    "next": "ArrowRight",
    "correct": "0",
    "problem": "ArrowUp",
    "wrong": "ArrowDown",
    "auto_click_toggle": "2",
}
POINT_NAME_END_COLORS = {
    "green": "#57d38c",
    "red": "#f06d73",
    "amber": "#f2bf67",
    "yellow": "#f7d774",
    "blue": "#65a9e9",
    "cyan": "#62d6e8",
    "purple": "#c59bff",
    "pink": "#ff9dca",
    "orange": "#ffb56b",
    "white": "#eef3f8",
}


def _load_portal_page(name: str) -> str:
    """模式 1/2 的导入页和标注页。门户 Leptos 路由读取同一份文件。"""
    path = Path(__file__).resolve().parents[2] / "src" / "views" / "offline_review" / name
    return path.read_text(encoding="utf-8")


HTML_PAGE = _load_portal_page("review.html")
IMPORT_HTML_PAGE = _load_portal_page("import.html")


def render_export_page(files: ExportedFiles) -> str:
    package_name = html.escape(files.package.name)
    checklist_name = html.escape(files.checklist.name)
    package_size = html.escape(format_file_size(files.package))
    checklist_size = html.escape(format_file_size(files.checklist))
    
    orig_html = ""
    if files.orig_images_zip and files.orig_images_zip.is_file():
        o_name = html.escape(files.orig_images_zip.name)
        o_size = html.escape(format_file_size(files.orig_images_zip))
        orig_html = f'''
        <div class="file-row">
          <div>
            <div class="file-name">{o_name}</div>
            <div class="file-size">{o_size}</div>
          </div>
          <a class="download" href="/download/orig_images">下载辅助原图包</a>
        </div>
        '''

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>导出文件</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #10151b;
      --panel: #19222c;
      --panel-strong: #202c38;
      --line: #334150;
      --text: #eef3f8;
      --muted: #9eacba;
      --green: #57d38c;
      --blue: #65a9e9;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font: 14px/1.5 "Microsoft YaHei", "Segoe UI", sans-serif;
    }}
    button, a {{ font: inherit; }}
    .flow {{
      display: grid;
      grid-template-rows: 54px minmax(0, 1fr);
      min-height: 100vh;
      padding: 10px;
      gap: 10px;
    }}
    .topbar, .export-panel {{
      border: 1px solid var(--line);
      background: var(--panel);
    }}
    .topbar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 8px 12px;
    }}
    .brand {{ font-size: 16px; font-weight: 700; }}
    .export-panel {{
      display: grid;
      align-content: center;
      justify-items: center;
      min-height: 0;
      padding: 28px;
    }}
    .export-box {{
      width: min(760px, 100%);
      display: grid;
      gap: 14px;
    }}
    h1 {{ margin: 0; font-size: 24px; letter-spacing: 0; }}
    .file-row {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      align-items: center;
      gap: 12px;
      padding: 12px;
      border: 1px solid var(--line);
      background: #141c24;
    }}
    .file-name {{ font-weight: 700; word-break: break-all; }}
    .file-size {{ color: var(--muted); }}
    .download, .reset {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 38px;
      border: 1px solid var(--green);
      border-radius: 6px;
      background: #173c2a;
      color: var(--green);
      cursor: pointer;
      padding: 8px 14px;
      font-weight: 700;
      text-decoration: none;
      white-space: nowrap;
    }}
    .download:hover, .reset:hover {{ border-color: var(--blue); }}
    .reset {{
      position: fixed;
      right: 18px;
      bottom: 18px;
    }}
  </style>
</head>
<body>
  <main class="flow">
    <header class="topbar">
      <div class="brand">巡视点位确认</div>
      <div>导出文件</div>
    </header>
    <section class="export-panel">
      <div class="export-box">
        <h1>导出文件</h1>
        <div class="file-row">
          <div>
            <div class="file-name">{package_name}</div>
            <div class="file-size">{package_size}</div>
          </div>
          <a class="download" href="/download/package">下载完整压缩包</a>
        </div>
        <div class="file-row">
          <div>
            <div class="file-name">{checklist_name}</div>
            <div class="file-size">{checklist_size}</div>
          </div>
          <a class="download" href="/download/checklist">下载清单</a>
        </div>
        {orig_html}
      </div>
    </section>
  </main>
  <button id="resetButton" class="reset" type="button">重新导入</button>
  <script>
    document.getElementById("resetButton").addEventListener("click", async () => {{
      await fetch("/api/reset", {{method: "POST"}});
      window.location.href = "/";
    }});
  </script>
</body>
</html>
"""


def safe_extract(zip_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    destination_resolved = destination.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or raw_name == "/":
                continue
            pure = PurePosixPath(raw_name)
            if pure.is_absolute() or any(part == ".." for part in pure.parts):
                raise ValueError(f"ZIP 条目路径不安全: {zip_path} -> {info.filename}")
            target = (destination / Path(*pure.parts)).resolve()
            if not target.is_relative_to(destination_resolved):
                raise ValueError(f"ZIP 条目越界: {zip_path} -> {info.filename}")
            if info.is_dir() or raw_name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as file:
        return json.load(file)


def write_json(path: Path, value: Any) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")


def strip_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1].strip()
    return value


def load_save_problem_images(config_path: Path) -> bool:
    if not config_path.exists():
        logging.warning("未找到 config.yaml，m 模式默认保留问题图片: %s", config_path)
        return True

    keys = "|".join(re.escape(key) for key in SAVE_PROBLEM_KEYS)
    key_pattern = re.compile(rf"^\s*({keys})\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0]
        match = key_pattern.match(line)
        if not match:
            continue
        value = strip_yaml_scalar(match.group(2)).lower()
        if value in ("y", "yes", "true", "1"):
            logging.info("m 模式配置：保留问题图片到 accuracy imagesData")
            return True
        if value in ("n", "no", "false", "0"):
            logging.info("m 模式配置：不保留问题图片到 accuracy imagesData")
            return False
        raise ValueError(f"config.yaml 的 {match.group(1)} 只能是 y/n: {value}")

    logging.info("config.yaml 未配置 save_problem_images，m 模式默认保留问题图片")
    return True


def load_yaml_bool(config_path: Path, key: str, default: bool) -> bool:
    if not config_path.exists():
        return default

    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0]
        match = key_pattern.match(line)
        if not match:
            continue
        value = strip_yaml_scalar(match.group(1)).lower()
        if value in ("y", "yes", "true", "1"):
            return True
        if value in ("n", "no", "false", "0"):
            return False
        raise ValueError(f"config.yaml 的 {key} 只能是 y/n: {value}")
    return default


def load_yaml_yes(config_path: Path, key: str) -> bool:
    if not config_path.exists():
        return False

    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0]
        match = key_pattern.match(line)
        if not match:
            continue
        return strip_yaml_scalar(match.group(1)).lower() == "yes"
    return False


def load_yaml_scalar(config_path: Path, key: str, default: str = "") -> str:
    if not config_path.exists():
        return default

    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0]
        match = key_pattern.match(line)
        if match:
            return strip_yaml_scalar(match.group(1))
    return default


def load_checklist_image_compress(config_path: Path) -> dict[str, object]:
    """读取 checklist_image_compress 嵌套配置块（清单图片压缩设置）。

    返回 dict，包含 enabled / format / compress_level / algorithm / quality / max_side，
    以及 mode2 子块（mode2 清单专用的缩略图极限压缩策略）；
    配置缺失或解析失败时返回内置默认值，保证向后兼容。
    新写法用 format + compress_level 控制无损 PNG；旧的 algorithm/quality 仍然生效。
    """
    defaults: dict[str, object] = {
        "enabled": True,
        # 嵌入格式：png=无损（compress_level 控制压缩程度）/ jpeg、webp=有损（quality 控制）
        "format": "png",
        # PNG 无损压缩级别 0-9：越大体积越小、写入越慢，画质始终无损
        "compress_level": 6,
        "algorithm": "jpeg",
        "quality": 82,
        "max_side": 1600,
        # mode2 清单只把图片当缩略图看，默认走 JPEG 极致压缩，优先压体积
        "mode2": {
            "enabled": True,
            "format": "jpeg",
            "quality": 45,
            "max_side": 480,
        },
    }
    if not config_path.exists():
        return defaults
    section = "checklist_image_compress"
    section_pattern = re.compile(rf"^\s*{re.escape(section)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    item_pattern = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")
    inside = False
    sub_section = ""
    parsed: dict[str, str] = {}
    nested: dict[str, dict[str, str]] = {}
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if section_pattern.match(line):
            inside = True
            sub_section = ""
            continue
        if not inside:
            continue
        # 本块的所有子键都带缩进；遇到顶格的新键说明本块结束
        if not line[:1].isspace():
            inside = False
            sub_section = ""
            continue
        item_match = item_pattern.match(line)
        if not item_match:
            continue
        key = item_match.group(1).lower()
        value = strip_yaml_scalar(item_match.group(2))
        if not value and key == "mode2":
            sub_section = key
            nested.setdefault(key, {})
            continue
        if sub_section:
            nested[sub_section][key] = value
        else:
            parsed[key] = value
    result = dict(defaults)
    if "enabled" in parsed:
        result["enabled"] = str(parsed["enabled"]).strip().lower() in ("1", "true", "yes", "on")
    if parsed.get("format"):
        fmt = str(parsed["format"]).strip().lower()
        result["format"] = "jpeg" if fmt in ("jpeg", "jpg") else ("webp" if fmt == "webp" else "png")
    if parsed.get("algorithm"):
        algorithm = str(parsed["algorithm"]).strip().lower()
        result["algorithm"] = algorithm
        # 兼容旧配置：只写 algorithm 没写 format 时，沿用 algorithm 的编码方式
        if "format" not in parsed:
            result["format"] = (
                "webp" if algorithm == "webp" else ("jpeg" if algorithm in ("jpeg", "jpg") else "png")
            )
    try:
        result["compress_level"] = max(0, min(9, int(float(parsed["compress_level"]))))
    except (KeyError, TypeError, ValueError):
        pass
    try:
        result["quality"] = max(1, min(100, int(float(parsed["quality"]))))
    except (KeyError, TypeError, ValueError):
        pass
    try:
        result["max_side"] = max(200, int(float(parsed["max_side"])))
    except (KeyError, TypeError, ValueError):
        pass

    # mode2 子块：缩略图级 JPEG 参数，允许单独把压缩压到极限
    mode2 = dict(defaults["mode2"])  # type: ignore[arg-type]
    raw_mode2 = nested.get("mode2", {})
    if "enabled" in raw_mode2:
        mode2["enabled"] = str(raw_mode2["enabled"]).strip().lower() in ("1", "true", "yes", "on")
    if raw_mode2.get("format"):
        fmt = str(raw_mode2["format"]).strip().lower()
        mode2["format"] = "jpeg" if fmt in ("jpeg", "jpg") else ("webp" if fmt == "webp" else "png")
    try:
        mode2["quality"] = max(1, min(100, int(float(raw_mode2["quality"]))))
    except (KeyError, TypeError, ValueError):
        pass
    try:
        # 缩略图场景允许压到很小，下限放宽到 64px
        mode2["max_side"] = max(64, int(float(raw_mode2["max_side"])))
    except (KeyError, TypeError, ValueError):
        pass
    result["mode2"] = mode2
    return result


def checklist_compress_for_style(config: dict[str, object], style: str) -> dict[str, object]:
    """按清单样式返回生效的压缩参数。

    mode2 清单里的图片只作缩略图查看，用配置中 mode2 子块（默认 JPEG 极限压缩）
    覆盖 format/quality/max_side；其它样式（classic）沿用通用设置，行为不变。
    """
    if str(style or "").strip().lower() != "mode2":
        return config
    mode2 = config.get("mode2")
    if not isinstance(mode2, dict):
        return config
    merged = dict(config)
    merged["format"] = mode2.get("format", "jpeg")
    merged["quality"] = mode2.get("quality", 45)
    merged["max_side"] = mode2.get("max_side", 480)
    if "enabled" in mode2:
        merged["enabled"] = bool(mode2["enabled"])
    return merged


def checklist_embed_image_path(
    source: Path, stem: str, config: dict[str, object], temp_dir: Path
) -> Path:
    """按 checklist_image_compress 配置生成一张用于嵌入 xlsx 的图片副本。

    format=png 时为无损压缩，compress_level 只影响体积与写入耗时、不影响画质；
    format=jpeg/webp 时按 quality 有损压缩。任何异常都退回原图，保证清单仍能生成。
    """
    if not config.get("enabled", True):
        return source
    try:
        from PIL import Image as PILImage

        fmt = str(config.get("format") or "png").lower()
        max_side = int(config.get("max_side", 1600) or 0)
        quality = int(config.get("quality", 82) or 82)
        compress_level = int(config.get("compress_level", 6) or 0)
        temp_dir.mkdir(parents=True, exist_ok=True)
        with PILImage.open(source) as handle:
            image = handle.convert("RGB")
            if max_side > 0 and max(image.size) > max_side:
                image.thumbnail((max_side, max_side), PILImage.LANCZOS)
            if fmt == "jpeg":
                target = temp_dir / f"{stem}.jpg"
                image.save(
                    target,
                    format="JPEG",
                    quality=quality,
                    optimize=True,
                    # 4:2:0 色度抽样：缩略图观感几乎无差别，体积比 4:4:4 再小 20%~35%
                    subsampling=2,
                )
            elif fmt == "webp":
                target = temp_dir / f"{stem}.webp"
                image.save(target, format="WEBP", quality=quality, optimize=True)
            else:
                target = temp_dir / f"{stem}.png"
                image.save(target, format="PNG", compress_level=max(0, min(9, compress_level)))
        return target
    except Exception:
        return source


def load_checklist_chart(config_path: Path) -> dict[str, object]:
    """读取 checklist_chart 嵌套配置块（算法统计图表显示参数）。

    返回 dict，含 show_labels / show_title / legend_position / sort_x_by /
    color_gradient / legend_sort_by_count / bar_3d / pie_3d /
    bar_figsize / pie_figsize / pie_labels_fontsize / pie_labels_colored /
    bar_width / bar_gap / bar_edge_width / bar_edge_color / bar_inner_edge /
    bar_xtick_fontsize / bar_cjk_xtick_fontsize /
    bar_background / bar_background_color / bar_grid_color / status_colors /
    pie_edge_color / pie_edge_width；
    配置缺失或解析失败时返回内置默认值。
    """
    defaults: dict[str, object] = {
        "show_labels": False,
        "show_title": False,
        "legend_position": "inside_top_right",
        "sort_x_by": "count",
        "color_gradient": True,
        "legend_sort_by_count": True,
        "bar_3d": True,
        "pie_3d": True,
        "bar_figsize": (11.0, 6.5),
        "pie_figsize": (8.5, 6.5),
        "pie_labels_fontsize": 13,
        "pie_labels_colored": True,
        "bar_width": 0.6,
        "bar_gap": 0.0,
        "bar_edge_width": 0.8,
        "bar_edge_color": "black",
        "bar_inner_edge": True,
        # X 轴类别字号：英文/数字类别用 bar_xtick_fontsize，中文类别用更小的 bar_cjk_xtick_fontsize
        "bar_xtick_fontsize": 9.0,
        "bar_cjk_xtick_fontsize": 8.0,
        "bar_background": "panel",
        "bar_background_color": "#EAEAF2",
        "bar_grid_color": "#FFFFFF",
        "status_colors": (),
        "pie_edge_color": "black",
        "pie_edge_width": 1.0,
    }
    if not config_path.exists():
        return defaults
    section = "checklist_chart"
    section_pattern = re.compile(rf"^\s*{re.escape(section)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    item_pattern = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")
    inside = False
    parsed: dict[str, str] = {}

    def _strip_comment(raw: str) -> str:
        """去掉行内注释；引号内的 “#”（如十六进制颜色）保留。"""
        quote = ""
        for idx, ch in enumerate(raw):
            if ch in ("'", '"'):
                if not quote:
                    quote = ch
                elif quote == ch:
                    quote = ""
            elif ch == "#" and not quote:
                return raw[:idx]
        return raw

    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = _strip_comment(raw_line).rstrip()
        if not line.strip():
            continue
        if section_pattern.match(line):
            inside = True
            continue
        if inside:
            item_match = item_pattern.match(line)
            if item_match:
                parsed[item_match.group(1).lower()] = strip_yaml_scalar(item_match.group(2))
            else:
                inside = False
    result = dict(defaults)
    for key in (
        "show_labels", "show_title", "color_gradient", "legend_sort_by_count",
        "bar_3d", "pie_3d", "bar_inner_edge",
    ):
        if key in parsed:
            result[key] = str(parsed[key]).strip().lower() in ("1", "true", "yes", "on")
    if parsed.get("legend_position"):
        result["legend_position"] = str(parsed["legend_position"]).strip().lower()
    if parsed.get("sort_x_by"):
        result["sort_x_by"] = str(parsed["sort_x_by"]).strip().lower()
    for key in ("bar_figsize", "pie_figsize"):
        if key in parsed:
            try:
                nums = str(parsed[key]).strip().strip("[]()").split(",")
                result[key] = tuple(float(v.strip()) for v in nums if v.strip())
            except (TypeError, ValueError):
                pass
    if "pie_labels_fontsize" in parsed:
        try:
            result["pie_labels_fontsize"] = max(6, int(float(parsed["pie_labels_fontsize"])))
        except (TypeError, ValueError):
            pass
    if "pie_labels_colored" in parsed:
        result["pie_labels_colored"] = str(parsed["pie_labels_colored"]).strip().lower() in ("1", "true", "yes", "on")
    for key in ("bar_width", "bar_gap", "bar_edge_width", "pie_edge_width"):
        if key in parsed:
            try:
                result[key] = max(0.0, float(parsed[key]))
            except (TypeError, ValueError):
                pass
    for key in ("bar_xtick_fontsize", "bar_cjk_xtick_fontsize"):
        if key in parsed:
            try:
                result[key] = max(6.0, float(parsed[key]))
            except (TypeError, ValueError):
                pass
    # 边界色：6 位十六进制（333333）与带引号的 "#333333" 都支持；颜色名（含 none）原样保留
    for key in ("bar_edge_color", "pie_edge_color"):
        if parsed.get(key):
            color = str(parsed[key]).strip().strip('"').strip("'")
            if re.fullmatch(r"[0-9A-Fa-f]{6}", color):
                color = "#" + color
            result[key] = color
    if parsed.get("bar_background"):
        value = str(parsed["bar_background"]).strip().lower()
        result["bar_background"] = value if value in ("none", "panel") else "panel"
    for key in ("bar_background_color", "bar_grid_color"):
        if parsed.get(key):
            value = str(parsed[key]).strip().strip('"').strip("'")
            if re.fullmatch(r"[0-9A-Fa-f]{6}", value):
                value = "#" + value
            result[key] = value
    if parsed.get("status_colors"):
        # 支持 ["#111111", "#222222"] / 111111,222222 / 颜色名混写
        raw = str(parsed["status_colors"]).strip().strip("[]")
        colors: list[str] = []
        for item in re.split(r"[,;]", raw):
            text = strip_yaml_scalar(item)
            if not text:
                continue
            colors.append("#" + text if re.fullmatch(r"[0-9A-Fa-f]{6}", text) else text)
        if colors:
            result["status_colors"] = tuple(colors)
    return result


def load_yaml_list(config_path: Path, key: str, keep_empty: bool = False) -> list[str]:
    if not config_path.exists():
        return []

    values: list[str] = []
    in_list = False
    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        match = key_pattern.match(line)
        if match:
            in_list = True
            inline_raw = match.group(1).strip()
            inline_value = strip_yaml_scalar(inline_raw)
            if inline_value or (keep_empty and inline_raw):
                values.append(inline_value)
            continue
        if in_list:
            item_match = re.match(r"^\s*-\s*(.*?)\s*$", line)
            if item_match:
                item_raw = item_match.group(1).strip()
                value = strip_yaml_scalar(item_raw)
                if value or (keep_empty and item_raw):
                    values.append(value)
                continue
            if re.match(r"^\S[^:]*\s*:", line):
                break
    return values


def load_point_name_end_config(config_path: Path) -> tuple[bool, int, str]:
    end_open = load_yaml_bool(config_path, POINT_NAME_END_OPEN_KEY, False)
    raw_characters = load_yaml_scalar(config_path, POINT_NAME_END_CHARACTERS_KEY, "0")
    try:
        end_characters = max(0, int(raw_characters or 0))
    except ValueError as exc:
        raise ValueError(f"config.yaml 的 {POINT_NAME_END_CHARACTERS_KEY} 必须是整数: {raw_characters}") from exc
    end_color = load_yaml_scalar(config_path, POINT_NAME_END_CHARACTER_COLOR_KEY, "").strip()
    if end_open and end_characters <= 0:
        logging.info("config.yaml 的 %s 已启用但字符数为 0", POINT_NAME_END_OPEN_KEY)
    if end_color and end_color.lower() not in POINT_NAME_END_COLORS and not end_color.startswith("#"):
        logging.info("config.yaml 的 %s 使用自定义颜色: %s", POINT_NAME_END_CHARACTER_COLOR_KEY, end_color)
    return end_open, end_characters, end_color


# === patch-draw-calib-default ===
def load_draw_calib_by_default(config_path: Path) -> bool:
    return load_yaml_bool(config_path, "Draw_a_calibration_box_in_OpenCV", False)
# === /patch-draw-calib-default ===


def load_default_zoom(config_path: Path) -> float:
    if not config_path.exists():
        return 1.0

    key_pattern = re.compile(rf"^\s*{re.escape(DEFAULT_ZOOM_KEY)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0]
        match = key_pattern.match(line)
        if not match:
            continue
        value = strip_yaml_scalar(match.group(1))
        try:
            zoom = float(value)
        except ValueError as exc:
            raise ValueError(f"config.yaml 的 {DEFAULT_ZOOM_KEY} 必须是数字: {value}") from exc
        if zoom <= 0:
            raise ValueError(f"config.yaml 的 {DEFAULT_ZOOM_KEY} 必须大于 0: {value}")
        return max(0.25, min(4.0, zoom))
    return 1.0


def load_yaml_int_list(config_path: Path, key: str, defaults: list[int]) -> list[int]:
    values: list[int] = []
    for item in load_yaml_list(config_path, key):
        try:
            value = int(item)
        except ValueError as exc:
            raise ValueError(f"config.yaml 的 {key} 必须是整数毫秒: {item}") from exc
        if value <= 0:
            raise ValueError(f"config.yaml 的 {key} 必须大于 0: {item}")
        values.append(value)
    return values or defaults


def load_orig_images_export_mode(config_path: Path) -> int:
    """读取辅助原图包导出范围：0=只错误（默认）/ 1=只问题图片 / 2=都导出。"""
    raw = load_yaml_scalar(config_path, ORIG_IMAGES_EXPORT_MODE_KEY, "").strip()
    if not raw:
        return ORIG_IMAGES_EXPORT_MODE_DEFAULT
    normalized = raw.lower()
    if normalized in ("both", "all", "yes", "y", "true"):
        return 2
    if normalized in ("no", "n", "false", "none"):
        return 0
    try:
        mode = int(normalized, 10)
    except ValueError as exc:
        raise ValueError(
            f"config.yaml 的 {ORIG_IMAGES_EXPORT_MODE_KEY} 只能是 0/1/2"
            f"（0=只导出错误图片 1=只导出问题图片 2=都导出）: {raw}"
        ) from exc
    if mode not in ORIG_IMAGES_EXPORT_MODE_STATUSES:
        raise ValueError(
            f"config.yaml 的 {ORIG_IMAGES_EXPORT_MODE_KEY} 只能是 0/1/2"
            f"（0=只导出错误图片 1=只导出问题图片 2=都导出）: {raw}"
        )
    return mode


def load_yaml_mapping(config_path: Path, key: str) -> dict[str, str]:
    if not config_path.exists():
        return {}
    values: dict[str, str] = {}
    in_block = False
    base_indent = 0
    key_pattern = re.compile(rf"^(\s*){re.escape(key)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    item_pattern = re.compile(r"^(\s*)([^:#]+?)\s*:\s*(.*?)\s*$")
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        match = key_pattern.match(line)
        if match:
            in_block = True
            base_indent = len(match.group(1))
            continue
        if not in_block:
            continue
        item_match = item_pattern.match(line)
        if not item_match:
            continue
        indent = len(item_match.group(1))
        if indent <= base_indent:
            break
        name = item_match.group(2).strip()
        value = strip_yaml_scalar(item_match.group(3))
        if name and value:
            values[name] = value
    return values


def _normalized_config_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def load_solution_rules(config_path: Path) -> list[tuple[str, str, str]]:
    if not config_path.exists():
        logging.info("未找到解决方案配置，清单解决方案留空: %s", config_path)
        return []

    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取解决方案配置需要 PyYAML") from exc

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")

    rules_root = next(
        (value for key, value in data.items() if _normalized_config_key(key) == _normalized_config_key(SOLUTION_RULES_KEY)),
        None,
    )
    if rules_root is None:
        logging.info("config.yaml 未配置 %s，清单解决方案留空", SOLUTION_RULES_KEY)
        return []

    rules: list[tuple[str, str, str]] = []
    situation_keys = {"situation", "assesssituation", "judgment", "judgement"}
    recognition_keys = {
        "recognitionresult",
        "recognitioresult",
        "result",
        "recognition",
    }
    resolve_keys = {"resolve", "solution", "resolution"}

    def walk(node: Any, situation: str = "", recognition: str = "") -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, situation, recognition)
            return
        if not isinstance(node, dict):
            return

        current_situation = situation
        current_recognition = recognition
        resolved = ""
        for key, value in node.items():
            normalized_key = _normalized_config_key(key)
            if normalized_key in situation_keys and not isinstance(value, (dict, list)):
                current_situation = str(value or "").strip()
            elif normalized_key in recognition_keys:
                if isinstance(value, (dict, list)):
                    walk(value, current_situation, current_recognition)
                else:
                    current_recognition = str(value or "").strip()
            elif normalized_key in resolve_keys and not isinstance(value, (dict, list)):
                resolved = str(value or "").strip()

        if current_situation and current_recognition and resolved:
            rules.append((current_situation, current_recognition, resolved))

        for key, value in node.items():
            normalized_key = _normalized_config_key(key)
            if normalized_key in situation_keys or normalized_key in recognition_keys or normalized_key in resolve_keys:
                continue
            if isinstance(value, (dict, list)):
                walk(value, current_situation, current_recognition)

    walk(rules_root)
    logging.info("读取解决方案配置 %s 条: %s", len(rules), config_path)
    return rules


def load_solution_options(config_path: Path) -> list[str]:
    options = load_yaml_list(config_path, SOLUTION_OPTIONAL_KEY)
    if not config_path.exists():
        logging.info("未找到解决方案下拉配置，清单解决方案不启用下拉: %s", config_path)
    elif options:
        logging.info("读取解决方案下拉配置 %s 条: %s", len(options), config_path)
    else:
        logging.info("config.yaml 未配置 %s，清单解决方案不启用下拉", SOLUTION_OPTIONAL_KEY)
    return options


def resolve_solution(
    rules: list[tuple[str, str, str]],
    situation: str,
    recognition: str,
    fuzzy: bool = False,
) -> str:
    """匹配 Assess_the_situation（solution_rules）规则。

    fuzzy=True 时 Result 改为模糊匹配：识别结果中存在规则字符串段即可命中；
    否则保持精确相等匹配。
    """
    situation = situation.strip()
    recognition = recognition.strip()
    for rule_situation, rule_recognition, solution in rules:
        rule_situation = rule_situation.strip()
        rule_recognition = rule_recognition.strip()
        if rule_situation != situation:
            continue
        if fuzzy:
            if rule_recognition and rule_recognition in recognition:
                return solution
        else:
            if rule_recognition == recognition:
                return solution
    if situation == "算法不准" and recognition == "未识别":
        return "算法涉入"
    return ""


def load_responsible_rules(config_path: Path) -> list[tuple[str, str]]:
    if not config_path.exists():
        logging.info("未找到负责人配置，清单负责人留空: %s", config_path)
        return []

    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取负责人配置需要 PyYAML") from exc

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")
    rules_root = next(
        (
            value
            for key, value in data.items()
            if _normalized_config_key(key) in {
                _normalized_config_key(RESPONSIBLE_RULES_KEY),
                "responsible",
                "owner_rules",
            }
        ),
        None,
    )
    if rules_root is None:
        logging.info("config.yaml 未配置 %s，清单负责人留空", RESPONSIBLE_RULES_KEY)
        return []

    rules: list[tuple[str, str]] = []

    def add_rule(keyword: Any, owner: Any) -> None:
        keyword_text = str(keyword or "").strip()
        owner_text = str(owner or "").strip()
        if not keyword_text or not owner_text:
            return
        if owner_text not in RESPONSIBLE_VALUES:
            raise ValueError(
                f"负责人只能是 {sorted(RESPONSIBLE_VALUES)}，收到: {owner_text}"
            )
        rules.append((keyword_text, owner_text))

    if isinstance(rules_root, dict):
        for keyword, owner in rules_root.items():
            if isinstance(owner, dict):
                add_rule(keyword, owner.get("responsible") or owner.get("owner"))
            else:
                add_rule(keyword, owner)
    elif isinstance(rules_root, list):
        for item in rules_root:
            if not isinstance(item, dict):
                continue
            keyword = item.get("keyword") or item.get("recognition") or item.get("match")
            owner = item.get("responsible") or item.get("owner")
            add_rule(keyword, owner)
    else:
        raise ValueError(f"config.yaml 的 {RESPONSIBLE_RULES_KEY} 必须是对象或数组")

    logging.info("读取负责人配置 %s 条: %s", len(rules), config_path)
    return rules


def resolve_responsible(
    rules: list[tuple[str, str]],
    recognition: str,
) -> str:
    for keyword, owner in rules:
        if keyword in recognition:
            return owner
    return ""


# === calib-box-color ===
BOX_COLOR_PRESETS: dict[str, tuple[int, int, int]] = {
    "blue": (255, 0, 0),      # BGR：纯蓝（默认）
    "green": (0, 255, 0),
    "red": (0, 0, 255),
    "yellow": (0, 255, 255),
    "purple": (255, 150, 200),  # 旧版默认（粉紫）
}
DEFAULT_BOX_COLOR = "blue"


def parse_box_bgr(
    color: Any,
    default: tuple[int, int, int] = BOX_COLOR_PRESETS["blue"],
) -> tuple[int, int, int]:
    """把配置里的颜色名 / #RRGGBB 解析为 OpenCV 的 BGR 三元组（默认蓝色）。"""
    text = str(color or "").strip().lower()
    if text in BOX_COLOR_PRESETS:
        return BOX_COLOR_PRESETS[text]
    if text.startswith("#") and len(text) == 7:
        try:
            return (int(text[5:7], 16), int(text[3:5], 16), int(text[1:3], 16))
        except ValueError:
            return default
    return default
# === /calib-box-color ===


# === device-point-name-xlsx ===
# 设备配置清单（电力设备配置*.xlsx）：把「设备点位ID」映射为「设备点位名称」。
# 仅在离线包内含 detail_*.zip 时启用；不含 detail 的包行为保持不变。
DEVICE_CONFIG_STATION_COL = "变电站名称"
DEVICE_CONFIG_POINT_ID_COL = "设备点位ID"
DEVICE_CONFIG_POINT_NAME_COL = "设备点位名称"
DEVICE_CONFIG_SUFFIXES = (".xlsx", ".xlsm")
# 随包附带的设备配置清单常见文件名（按优先级从窄到宽）
DEVICE_CONFIG_GLOBS = (
    "电力设备配置*.xlsx",
    "电力设备配置*.xlsm",
    "*设备配置清单*.xlsx",
    "*设备配置*.xlsx",
)
_STATION_NAME_SUFFIXES = (
    "变电站", "升压站", "开关站", "风电场", "光伏电站", "光伏站", "电站", "光伏", "风电",
)


def discover_device_config_candidates(
    package_path: Path | None, extra_dirs: list[Path] | None = None, max_depth: int = 2
) -> list[Path]:
    """按优先级列出可能的随包设备配置清单（压缩包同目录 → 上级目录 → 额外目录）。"""
    if package_path is None:
        return []
    roots: list[Path] = []
    try:
        current = Path(package_path).resolve().parent
    except OSError:
        return []
    for _ in range(max_depth + 1):
        roots.append(current)
        if current.parent == current:
            break
        current = current.parent
    for item in extra_dirs or []:
        try:
            if item and Path(item).is_dir():
                roots.append(Path(item))
        except OSError:
            continue
    found: list[Path] = []
    seen_file: set[str] = set()
    for pattern in DEVICE_CONFIG_GLOBS:
        for root in roots:
            if not root.is_dir():
                continue
            try:
                candidates = sorted(root.glob(pattern))
            except OSError:
                continue
            for candidate in candidates:
                if not candidate.is_file():
                    continue
                if candidate.suffix.lower() not in DEVICE_CONFIG_SUFFIXES:
                    continue
                try:
                    file_key = str(candidate.resolve()).lower()
                except OSError:
                    file_key = str(candidate).lower()
                if file_key in seen_file:
                    continue
                seen_file.add(file_key)
                found.append(candidate)
    return found


def discover_device_config_near(
    package_path: Path | None, extra_dirs: list[Path] | None = None, max_depth: int = 2
) -> Path | None:
    """找到第一个随包附带的「电力设备配置*.xlsx」；找不到返回 None 由上层降级。

    门户上传是首选路径；但现场常把配置清单直接放在压缩包同目录一起拷过来，
    这里做一次有界的自动发现，找到就等同“随包上传”。
    """
    candidates = discover_device_config_candidates(package_path, extra_dirs, max_depth)
    return candidates[0] if candidates else None


def _header_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _match_header(value: Any, target: str) -> bool:
    text = _header_text(value)
    return bool(text) and text.startswith(target)


def normalize_point_key(value: Any) -> str:
    """点位 ID 归一化（去空白、小写），用于 xlsx 与离线包的匹配键。"""
    return re.sub(r"\s+", "", str(value or "")).lower()


def normalize_station_key(value: Any) -> str:
    """站点名归一化：去符号/空白并削去常见后缀（风电场/光伏站/升压站…），用于粗匹配。"""
    key = re.sub(r"[\s_\-—–·、,，.。()（）/\\]+", "", str(value or ""))
    for suffix in sorted(_STATION_NAME_SUFFIXES, key=len, reverse=True):
        if key.endswith(suffix) and len(key) > len(suffix):
            key = key[: -len(suffix)]
            break
    return key.lower()


def _find_device_config_header(sheet: Any) -> tuple[int | None, dict[str, int | None]]:
    """按列名（而非列号）定位表头：样例第 1 行为“必填/非必填”说明，第 2 行才是列名。"""
    empty: dict[str, int | None] = {"station": None, "point_id": None, "point_name": None}
    max_row = min(int(getattr(sheet, "max_row", 0) or 0), 20)
    max_col = min(int(getattr(sheet, "max_column", 0) or 0), 120)
    for row in range(1, max_row + 1):
        found: dict[str, int | None] = dict(empty)
        for col in range(1, max_col + 1):
            value = sheet.cell(row, col).value
            if found["point_id"] is None and _match_header(value, DEVICE_CONFIG_POINT_ID_COL):
                found["point_id"] = col
            elif found["point_name"] is None and _match_header(value, DEVICE_CONFIG_POINT_NAME_COL):
                found["point_name"] = col
            elif found["station"] is None and _match_header(value, DEVICE_CONFIG_STATION_COL):
                found["station"] = col
        if found["point_id"] and found["point_name"]:
            return row, found
    return None, empty


def load_device_config_xlsx(path: Path) -> dict[str, Any]:
    """解析「电力设备配置*.xlsx」，返回：点位映射 + 变电站名称列表。

    返回结构：
        {"file", "sheet", "headerRow", "pointNames": {归一化ID: 名称},
         "stations": [...], "stationText": "a、b", "rows": N}
    """
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - 依赖缺失时明确报错
        raise ValueError("缺少 openpyxl，无法解析设备配置清单") from exc
    if path.suffix.lower() not in DEVICE_CONFIG_SUFFIXES:
        raise ValueError(
            f"设备配置清单仅支持 .xlsx / .xlsm，当前为 {path.suffix or '无扩展名'}"
        )
    from openpyxl.utils import get_column_letter
    try:
        workbook = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:
        raise ValueError(f"无法打开设备配置清单：{exc}") from exc
    try:
        for sheet in workbook.worksheets:
            header_row, columns = _find_device_config_header(sheet)
            if header_row is None:
                continue
            id_col = int(columns["point_id"] or 0)
            name_col = int(columns["point_name"] or 0)
            station_col = columns["station"]
            point_names: dict[str, str] = {}
            stations: list[str] = []
            seen: set[str] = set()
            for row in range(header_row + 1, int(sheet.max_row or 0) + 1):
                if station_col:
                    station = str(sheet.cell(row, int(station_col)).value or "").strip()
                    if station and station not in seen:
                        seen.add(station)
                        stations.append(station)
                code = str(sheet.cell(row, id_col).value or "").strip()
                name = str(sheet.cell(row, name_col).value or "").strip()
                if not code or not name:
                    continue
                point_names.setdefault(normalize_point_key(code), name)
            if not point_names:
                continue
            return {
                "file": path.name,
                "sheet": sheet.title,
                "headerRow": header_row,
                "columns": {
                    "station": get_column_letter(int(station_col)) if station_col else None,
                    "point_id": get_column_letter(id_col),
                    "point_name": get_column_letter(name_col),
                },
                "pointNames": point_names,
                "stations": stations,
                "stationText": "、".join(stations),
                "rows": len(point_names),
            }
    finally:
        workbook.close()
    raise ValueError("未找到「设备点位ID / 设备点位名称」表头，请确认文件是电力设备配置清单")


def evaluate_device_config(
    parsed: dict[str, Any],
    package_name: str,
    package_station: str,
    point_codes: list[str],
) -> dict[str, Any]:
    """核对 xlsx 与离线包是否同源：站点名粗匹配 + 点位 ID 命中率。"""
    mapping: dict[str, str] = parsed.get("pointNames") or {}
    normalized_codes = {
        normalize_point_key(code) for code in point_codes if str(code or "").strip()
    }
    matched = len(normalized_codes & set(mapping))
    total = len(normalized_codes)
    ratio = (matched / total) if total else 0.0

    stations = [str(item) for item in (parsed.get("stations") or []) if str(item).strip()]
    target = normalize_station_key(package_station)
    station_match: bool | None = None
    if target and stations:
        keys = [normalize_station_key(item) for item in stations]
        station_match = any(key and (key in target or target in key) for key in keys)

    if station_match is True:
        consistent = True
    elif station_match is False:
        # 站点名不同，但点位 ID 大量命中时仍可能是同一站的不同写法
        consistent = ratio >= 0.5
    else:
        consistent = ratio > 0

    xlsx_station = parsed.get("stationText") or "（空）"
    ratio_text = f"{ratio * 100:.1f}%"
    if consistent:
        message = (
            f"变电站名称一致：设备配置「{xlsx_station}」 ↔ 离线包「{package_name}」"
            f"（{package_station or '站点未知'}），点位ID命中 {matched}/{total}（{ratio_text}）"
        )
    else:
        reason = "变电站名称不同" if station_match is False else "点位ID无命中"
        message = (
            f"设备配置与离线包疑似不是同一个（{reason}）："
            f"设备配置「{xlsx_station}」 ↔ 离线包「{package_name}」"
            f"（{package_station or '站点未知'}），点位ID命中 {matched}/{total}（{ratio_text}）"
        )
    return {
        "file": parsed.get("file"),
        "sheet": parsed.get("sheet"),
        "stations": stations,
        "stationText": xlsx_station,
        "rows": int(parsed.get("rows") or 0),
        "packageName": package_name,
        "packageStation": package_station,
        "stationMatch": station_match,
        "pointTotal": total,
        "pointMatched": matched,
        "pointRatio": round(ratio, 4),
        "consistent": bool(consistent),
        "message": message,
    }
# === /device-point-name-xlsx ===


def summarize_algorithm_counts(rows: list[dict[str, Any]], label: str) -> str:
    counts = Counter(
        str(record.get("algoType") or "").strip() or "未命名算法"
        for record in rows
    )
    if not counts:
        return f"{label}:{{无}}"
    parts = [
        f"{algo_name}:{count}"
        for algo_name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return f"{label}:{{" + ";".join(parts) + "}"


def _format_archive_time(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        try:
            timestamp = float(value)
            if timestamp > 10_000_000_000:
                timestamp /= 1000
            return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{14}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]} {text[8:10]}:{text[10:12]}:{text[12:]}"
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def load_archive_audit_time(roots: list[Path], fallback: str) -> str:
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取压缩包 YAML 需要 PyYAML") from exc

    exact_keys = {
        "audit_time",
        "audittime",
        "review_time",
        "reviewtime",
        "assessment_time",
        "assessmenttime",
        "审算时间",
        "审核时间",
    }
    candidate_keys = ("audit", "review", "assessment", "审算", "审核", "审查")

    def find_value(node: Any) -> str:
        if isinstance(node, dict):
            for key, value in node.items():
                normalized = _normalized_config_key(key)
                key_text = str(key).lower()
                if normalized in exact_keys or (
                    any(token in normalized or token in key_text for token in candidate_keys)
                    and ("time" in normalized or "时间" in key_text or "date" in normalized)
                ):
                    result = _format_archive_time(value)
                    if result:
                        return result
            for value in node.values():
                result = find_value(value)
                if result:
                    return result
        elif isinstance(node, list):
            for value in node:
                result = find_value(value)
                if result:
                    return result
        return ""

    for root in roots:
        for path in sorted(root.rglob("*"), key=lambda item: str(item)):
            if not path.is_file() or path.suffix.lower() not in (".yaml", ".yml"):
                continue
            try:
                value = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                logging.warning("读取压缩包 YAML 失败: %s (%s)", path, exc)
                continue
            result = find_value(value)
            if result:
                logging.info("从压缩包 YAML 读取审算时间: %s -> %s", path, result)
                return result

    logging.warning("压缩包内未找到审算时间 YAML，使用回退值: %s", fallback)
    return fallback


def load_inference_config(config_path: Path) -> dict[str, Any]:
    """读取 config.yaml 中的 inference 段。未配置时返回空 dict。"""
    if not config_path.is_file():
        return {}
    try:
        import yaml
        data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    except Exception as exc:
        logging.warning("读取 inference 配置失败: %s", exc)
        return {}
    if not isinstance(data, dict):
        return {}
    cfg = data.get("inference")
    if not isinstance(cfg, dict):
        return {}
    return cfg


def load_web_hotkeys(config_path: Path) -> dict[str, str]:
    hotkeys = DEFAULT_WEB_HOTKEYS.copy()
    configured = load_yaml_mapping(config_path, WEB_HOTKEYS_KEY)
    for action, key in configured.items():
        if action in hotkeys:
            hotkeys[action] = key
    return hotkeys


def load_algo_type_labels(path: Path) -> dict[str, str]:
    if not path.is_file():
        logging.info("未找到算法映射配置，清单使用原始 algoType: %s", path)
        return {}
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取算法映射配置需要 PyYAML") from exc

    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")

    rules = next(
        (
            value
            for key, value in data.items()
            if _normalized_config_key(key) == _normalized_config_key(ALGO_MAPPING_RULES_KEY)
        ),
        None,
    )
    if rules is None:
        logging.info("config.yaml 未配置 %s，清单使用原始 algoType", ALGO_MAPPING_RULES_KEY)
        return {}
    if not isinstance(rules, list):
        raise ValueError(f"config.yaml 的 {ALGO_MAPPING_RULES_KEY} 必须是数组")

    labels: dict[str, str] = {}
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError(f"config.yaml 的 {ALGO_MAPPING_RULES_KEY} 项必须是对象")
        target = str(rule.get("target") or "").strip()
        matches = rule.get("matches") or []
        if isinstance(matches, str):
            matches = [matches]
        if not isinstance(matches, list):
            raise ValueError("config.yaml 的 mapping_rules.matches 必须是数组")
        if not target:
            continue
        for match in matches:
            algo_id = str(match or "").strip()
            if algo_id:
                labels[algo_id] = target

    logging.info("读取算法映射 %s 条: %s", len(labels), path)
    return labels


def load_result2_xlsx_path(config_path: Path) -> Path | None:
    if not config_path.is_file():
        return None
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 result-2.xlsx 配置需要 PyYAML") from exc

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")
    configured = next(
        (
            value
            for key, value in data.items()
            if _normalized_config_key(key) in {
                _normalized_config_key(RESULT2_XLSX_PATH_KEY),
                "result2xlsx",
                "result2xlsxpath",
                "resultxlsxpath",
            }
        ),
        None,
    )
    if configured is None:
        return None
    path = Path(str(configured).strip()).expanduser()
    if not path.is_absolute():
        path = config_path.parent / path
    return path


def load_result2_algorithm_aliases(config_path: Path) -> dict[str, set[str]]:
    if not config_path.is_file():
        return {}
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 result-2.xlsx 算法映射需要 PyYAML") from exc

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")
    rules = next(
        (
            value
            for key, value in data.items()
            if _normalized_config_key(key) in {
                _normalized_config_key(RESULT2_ALGORITHM_MAPPING_RULES_KEY),
                "result2algorithmmapping",
                "result2algorithmaliases",
                "algorithmcompatibility",
            }
        ),
        None,
    )
    if rules is None:
        return {}
    if not isinstance(rules, list):
        raise ValueError(f"config.yaml 的 {RESULT2_ALGORITHM_MAPPING_RULES_KEY} 必须是数组")

    aliases: dict[str, set[str]] = {}
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError(f"config.yaml 的 {RESULT2_ALGORITHM_MAPPING_RULES_KEY} 项必须是对象")
        target = str(rule.get("target") or "").strip()
        matches = rule.get("matches") or []
        if isinstance(matches, str):
            matches = [matches]
        if not target or not isinstance(matches, list):
            continue
        aliases.setdefault(normalize_algorithm_name(target), set()).update(
            str(match).strip() for match in matches if str(match).strip()
        )
    return aliases


def normalize_algorithm_name(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip()


def is_meaningful_result2_algorithm(value: Any) -> bool:
    """「算法小类」里的值是不是算法名（过滤 '-'、'10个' 这类占位/统计值）。"""
    text = normalize_algorithm_name(value)
    if not text or text in RESULT2_PLACEHOLDER_NAMES:
        return False
    # 汇总行会把算法数量写成「10个/18个」，不能当算法名参与比对
    if re.fullmatch(r"\d+\s*个", text):
        return False
    return True


def _repo_root_from_config(config_path: Path) -> Path:
    """config 位于 <repo>/model/<模型目录>/，向上三级即仓库根。"""
    return config_path.resolve().parent.parent.parent


def default_result2_inventory_glob(config_path: Path) -> Path:
    """持续保存的周报表：<repo>/sources/Inventory_folder/weekly/*/result-2.xlsx。"""
    return _repo_root_from_config(config_path) / "sources" / "Inventory_folder" / "weekly" / "*" / "result-2.xlsx"


def default_result2_produced_glob(config_path: Path) -> Path:
    """旧的门户周报产出目录：<repo>/sources/produced/weekly/*/work/result-2.xlsx。

    层级不符时该路径不存在，glob 结果为空，不影响其他候选。
    """
    return _repo_root_from_config(config_path) / "sources" / "produced" / "weekly" / "*" / "work" / "result-2.xlsx"


def load_result2_search_paths(config_path: Path) -> list[str]:
    """result-2.xlsx 的搜索位置（config: result2_xlsx_search_paths，支持 * 通配）。

    未配置时按现有周报目录约定推导：
      1) 配置路径同目录/0Work（..\\0Work\\result-2.xlsx）
      2) date_review/portal_data/<user>/result-2.xlsx（门户上传副本）
      3) sources/Inventory_folder/weekly/<user>/result-2.xlsx（持续保存）
      4) sources/produced/weekly/<user>/work/result-2.xlsx（迁移前的旧产出）
    """
    configured = load_result2_xlsx_path(config_path)
    defaults: list[str] = []
    if configured is not None:
        date_review = configured.parent.parent
        defaults.append(str(date_review / "0Work" / "result-2.xlsx"))
        defaults.append(str(date_review / "portal_data" / "*" / "result-2.xlsx"))
    defaults.append(str(default_result2_inventory_glob(config_path)))
    defaults.append(str(default_result2_produced_glob(config_path)))

    if not config_path.is_file():
        return defaults
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 result-2.xlsx 搜索路径需要 PyYAML") from exc

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 根节点必须是对象")
    configured_paths = next(
        (
            value
            for key, value in data.items()
            if _normalized_config_key(key) == _normalized_config_key(RESULT2_SEARCH_PATHS_KEY)
        ),
        None,
    )
    if configured_paths is None:
        return defaults
    if isinstance(configured_paths, str):
        configured_paths = [configured_paths]
    if not isinstance(configured_paths, list):
        raise ValueError(f"config.yaml 的 {RESULT2_SEARCH_PATHS_KEY} 必须是数组")

    paths: list[str] = []
    for raw in configured_paths:
        text = str(raw or "").strip()
        if not text:
            continue
        path = Path(text).expanduser()
        paths.append(str(path if path.is_absolute() else config_path.parent / path))
    inventory = str(default_result2_inventory_glob(config_path))
    if inventory not in paths:
        paths.insert(0, inventory)
    return paths


def result2_xlsx_candidates(config_path: Path) -> list[Path]:
    """按优先级列出 result-2.xlsx 候选文件：配置路径在前，其余按修改时间新→旧。"""
    configured = load_result2_xlsx_path(config_path)
    ordered: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        if key in seen:
            return
        seen.add(key)
        ordered.append(path)

    if configured is not None and configured.is_file():
        add(configured)

    discovered: list[Path] = []
    try:
        patterns = list(load_result2_search_paths(config_path))
    except Exception as exc:  # 配置写错不影响导出，退回只用配置路径
        logging.warning("读取 %s 失败，仅使用配置的 result-2.xlsx: %s", RESULT2_SEARCH_PATHS_KEY, exc)
        patterns = []
    # 门户周报产出目录始终纳入候选：配置里的相对层级写错时也能兜住
    patterns.append(str(default_result2_produced_glob(config_path)))
    for pattern in patterns:
        for match in glob.glob(pattern):
            path = Path(match)
            if path.is_file() and path.name.lower().startswith("result-2"):
                discovered.append(path)
    # 所有搜索位置统一按修改时间新→旧，保证用的是最近一周的数据（而非某个目录先命中）
    discovered.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for path in discovered:
        add(path)
    return ordered


def result2_algorithm_names(
    result2_path: Path | None,
    station_name: str,
    quiet: bool = False,
) -> list[str] | None:
    """读取 result-2.xlsx 中该站点的算法小类；无可用明细时返回 None。

    quiet=True 用于探测候选文件（逐个试读），不打印「站点未找到」等提示。
    """
    if result2_path is None:
        if not quiet:
            logging.info("未配置 result-2.xlsx 路径，跳过算法类别比对")
        return None
    if not result2_path.is_file():
        if not quiet:
            logging.info("result-2.xlsx 不存在，跳过算法类别比对: %s", result2_path)
        return None
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("读取 result-2.xlsx 需要 openpyxl") from exc

    station_key = normalize_algorithm_name(station_name)
    if not station_key:
        if not quiet:
            logging.warning("站点名称为空，跳过 result-2.xlsx 算法类别比对")
        return None
    names: list[str] = []
    seen_names: set[str] = set()
    matched_rows = 0
    workbook = load_workbook(result2_path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            algorithm_column_index = RESULT2_ALGORITHM_COLUMN_INDEX
            for row in sheet.iter_rows(values_only=True):
                header_index = next(
                    (
                        index
                        for index, value in enumerate(row)
                        if normalize_algorithm_name(value) == "算法小类"
                    ),
                    None,
                )
                if header_index is not None:
                    algorithm_column_index = header_index
                    continue
                values = [str(value or "") for value in row]
                if not any(station_key in normalize_algorithm_name(value) for value in values):
                    continue
                matched_rows += 1
                if len(row) <= algorithm_column_index:
                    continue
                algorithm = normalize_algorithm_name(row[algorithm_column_index])
                if is_meaningful_result2_algorithm(algorithm) and algorithm not in seen_names:
                    names.append(algorithm)
                    seen_names.add(algorithm)
    finally:
        workbook.close()
    if not matched_rows:
        if not quiet:
            logging.warning("result-2.xlsx 未找到对应站点: %s", station_name)
        return None
    if not names:
        # 有该站点行但「算法小类」全是 '-' 之类：这条数据没有基线，不能据此判定新增/未补充
        if not quiet:
            logging.info("result-2.xlsx 中站点 %s 无算法明细，跳过算法差异比对: %s", station_name, result2_path)
        return None
    logging.info(
        "读取 result-2.xlsx 算法类别: station=%s count=%s path=%s",
        station_name,
        len(names),
        result2_path,
    )
    return names


def resolve_result2_xlsx(
    config_path: Path,
    station_name: str,
) -> tuple[Path, list[str]] | None:
    """挑出真正可用的 result-2.xlsx：该站点必须有算法明细。

    逐候选试读（配置路径 → 周报历史/门户上传 → 门户产出），
    命中即返回 (文件, 算法名列表)；都不行返回 None。
    """
    for path in result2_xlsx_candidates(config_path):
        names = result2_algorithm_names(path, station_name, quiet=True)
        if names:
            logging.info("算法差异：使用 result-2.xlsx: %s（%s 个算法）", path, len(names))
            return path, names
    return None


def checklist_table_point_names(workbook_path: Path | None) -> list[str]:
    if workbook_path is None or not workbook_path.is_file():
        return []
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("读取清单 xlsx 需要 openpyxl") from exc

    point_names: list[str] = []
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            point_column_index: int | None = None
            for row in sheet.iter_rows(values_only=True):
                values = list(row)
                header_index = next(
                    (
                        index
                        for index, value in enumerate(values)
                        if str(value or "").strip() == "点位名称"
                    ),
                    None,
                )
                if header_index is not None:
                    point_column_index = header_index
                    continue
                if point_column_index is not None:
                    if len(values) <= point_column_index:
                        continue
                    point_name = str(values[point_column_index] or "").strip()
                    if point_name:
                        point_names.append(point_name)
                    continue
                if (
                    len(values) > 1
                    and isinstance(values[0], (int, float))
                    and not isinstance(values[0], bool)
                ):
                    point_name = str(values[1] or "").strip()
                    if point_name and point_name != "点位名称":
                        point_names.append(point_name)
    finally:
        workbook.close()

    logging.info("读取清单表格点位: count=%s path=%s", len(point_names), workbook_path)
    return point_names


def checklist_algorithm_records(
    accuracy: dict[str, Any],
    algo_type_labels: dict[str, str],
) -> list[dict[str, str]]:
    statistics = accuracy.get("data", {}).get("statistic") or []
    records: list[dict[str, str]] = []
    seen_algo_types: set[str] = set()
    for stat in statistics:
        algo_type = str(stat.get("algoType") or "").strip()
        if not algo_type or algo_type in seen_algo_types:
            continue
        seen_algo_types.add(algo_type)
        label = algo_type_labels.get(algo_type, algo_type)
        records.append({"label": label, "algoType": algo_type})
    return records


def formatted_checklist_algorithm(record: dict[str, str]) -> str:
    label = str(record.get("label") or "").strip()
    algo_type = str(record.get("algoType") or "").strip()
    if label and algo_type and label != algo_type:
        return f"{label}（{algo_type}）"
    return label or algo_type


def compare_checklist_and_result2_algorithms(
    checklist_records: list[dict[str, str]],
    result2_algorithms: list[str],
    aliases: dict[str, set[str]],
) -> tuple[list[str], list[str]]:
    checklist_candidates: list[tuple[dict[str, str], set[str]]] = []
    for record in checklist_records:
        target = normalize_algorithm_name(record.get("label"))
        candidates = {target}
        candidates.update(normalize_algorithm_name(value) for value in aliases.get(target, set()))
        checklist_candidates.append((record, {candidate for candidate in candidates if candidate}))

    result2_only: list[str] = []
    for result_algorithm in result2_algorithms:
        if not any(result_algorithm in candidates for _, candidates in checklist_candidates):
            result2_only.append(result_algorithm)

    checklist_only: list[str] = []
    for record, candidates in checklist_candidates:
        if not any(
            result_algorithm in candidates
            for result_algorithm in result2_algorithms
        ):
            checklist_only.append(formatted_checklist_algorithm(record))
    return result2_only, checklist_only


def checklist_algorithm_names(
    accuracy: dict[str, Any],
    algo_type_labels: dict[str, str],
) -> list[str]:
    algorithm_names: list[str] = []
    seen_algorithm_names: set[str] = set()
    for record in checklist_algorithm_records(accuracy, algo_type_labels):
        algorithm_name = record["label"]
        if algorithm_name not in seen_algorithm_names:
            seen_algorithm_names.add(algorithm_name)
            algorithm_names.append(algorithm_name)
    return algorithm_names


def find_single_file(root: Path, name: str) -> Path:
    matches = [path for path in root.rglob(name) if path.is_file()]
    if not matches:
        raise FileNotFoundError(f"未找到 {name}: {root}")
    if len(matches) > 1:
        raise ValueError(f"找到多个 {name}: {matches}")
    return matches[0]


def zip_dir_contents(source_dir: Path, target_zip: Path) -> None:
    target_zip.parent.mkdir(parents=True, exist_ok=True)
    if target_zip.exists():
        target_zip.unlink()
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source_dir.rglob("*"), key=lambda item: item.relative_to(source_dir).as_posix()):
            if path.is_file():
                archive.write(path, path.relative_to(source_dir).as_posix())


def nonconflicting_path(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem} -{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def format_file_size(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return "-"
    units = ("B", "KB", "MB", "GB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def safe_upload_filename(filename: str) -> str:
    name = Path(filename or "offline_package.zip").name
    stem = sanitize_stem(Path(name).stem, "offline_package", max_length=100)
    return f"{stem}.zip"


def is_complete_outer_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            names = sorted(
                info.filename
                for info in archive.infolist()
                if not info.is_dir() and info.filename
            )
    except (OSError, zipfile.BadZipFile):
        return False
    # === patch-detail-iou ===
    accuracy = [
        name for name in names
        if name.lower().startswith("accuracy_") and name.lower().endswith(".zip")
    ]
    image = [
        name for name in names
        if name.lower().startswith("image_result_") and name.lower().endswith(".zip")
    ]
    detail = [
        name for name in names
        if name.lower().startswith("detail_") and name.lower().endswith(".zip")
    ]
    if set(accuracy) | set(image) | set(detail) != set(names):
        return False
    return len(accuracy) == 1 and len(image) == 1 and len(detail) <= 1
    # === /patch-detail-iou ===


TEST_CODE_METADATA = {
    "projectSN": "testCode",
    "stationSN": "testCode",
    "stationName": "测试环境",
}


def _metadata_matches_test_code(doc: Any) -> dict[str, str] | None:
    if not isinstance(doc, dict):
        return None
    matched: dict[str, str] = {}
    for field, expected in TEST_CODE_METADATA.items():
        if doc.get(field) == expected:
            matched[field] = expected
    return matched or None


def _package_test_code_hits(package_path: Path) -> list[tuple[str, dict[str, str]]]:
    """返回命中的 (内层包/文件名, 字段字典)；空列表表示未命中。"""
    import io

    hits: list[tuple[str, dict[str, str]]] = []
    try:
        with zipfile.ZipFile(package_path) as outer:
            for inner_name in outer.namelist():
                if not inner_name.lower().endswith(".zip"):
                    continue
                try:
                    inner_bytes = outer.read(inner_name)
                except (OSError, zipfile.BadZipFile):
                    continue
                try:
                    with zipfile.ZipFile(io.BytesIO(inner_bytes)) as inner:
                        targets = {
                            name.rsplit("/", 1)[-1].lower(): name
                            for name in inner.namelist()
                            if name.rsplit("/", 1)[-1].lower()
                            in ("accuracy.json", "image.json")
                        }
                        for target_name in targets.values():
                            try:
                                doc = json.loads(
                                    inner.read(target_name).decode("utf-8-sig")
                                )
                            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                                continue
                            matched = _metadata_matches_test_code(doc)
                            if matched:
                                hits.append(
                                    (f"{inner_name}/{target_name}", matched)
                                )
                except zipfile.BadZipFile:
                    continue
    except (OSError, zipfile.BadZipFile) as exc:
        logging.warning(
            "检查测试环境元数据时无法打开压缩包: %s (%s)", package_path, exc
        )
    return hits


def enforce_no_test_code_package(package_path: Path) -> None:
    """accuracy.json 或 image.json 任一字段命中 testCode/测试环境即拒绝。"""
    hits = _package_test_code_hits(package_path)
    if not hits:
        return
    first_source, first_matched = hits[0]
    fields = ",".join(first_matched.keys())
    logging.warning(
        "场站码不规范（%s 命中 testCode/测试环境），已拒绝进入 m/h 模式: %s",
        fields,
        first_source,
    )
    raise TestCodePackageRejected(
        f"场站码不规范（{fields} 命中 testCode/测试环境），已拒绝进入 m/h 模式"
    )


def prepare_package_for_review(
    package_path: Path,
    output_dir: Path,
    config_path: Path,
    force_rebuild: bool = False,
    database_path: Path | None = None,
) -> Path:
    if not force_rebuild and is_complete_outer_zip(package_path):
        logging.info("m 模式上传完整外层 ZIP，直接进入标注: %s", package_path)
        enforce_no_test_code_package(package_path)
        return package_path

    from rebuild_sources import load_bool_config, load_keywords, process_outer_zip

    run_dt = datetime.now().replace(microsecond=0)
    new_task_id = run_dt.strftime("%Y%m%d%H%M%S")
    logging.info("m 模式上传原始离线包，先执行 Y 模式整理: %s", package_path)
    result = process_outer_zip(
        outer_zip=package_path,
        output_dir=output_dir,
        keywords=load_keywords(config_path),
        empty_recognition_last=load_bool_config(config_path, "empty_recognition_last", True),
        cluster_by_recognition=load_bool_config(config_path, "cluster_by_recognition", False),
        new_task_id=new_task_id,
        run_dt=run_dt,
        split_limit=None,
        annotation_db=AnnotationDatabase(database_path) if database_path else None,
    )
    if len(result.output_zips) != 1:
        raise ValueError(f"上传离线包整理后输出数量异常: {len(result.output_zips)}")
    logging.info("m 模式上传离线包整理完成: %s", result.output_zips[0])
    enforce_no_test_code_package(result.output_zips[0])
    return result.output_zips[0]


def find_input_package(output_dir: Path, package: Path | None) -> Path:
    if package is not None:
        candidate = package.expanduser().resolve()
        if candidate.is_dir():
            zips = [path for path in candidate.glob("*.zip") if is_complete_outer_zip(path)]
            if not zips:
                raise FileNotFoundError(f"目录中没有完整外层 ZIP: {candidate}")
            return max(zips, key=lambda path: path.stat().st_mtime_ns)
        if not candidate.is_file() or not is_complete_outer_zip(candidate):
            raise ValueError(f"不是完整外层 ZIP（应只包含 accuracy_*.zip 和 image_result_*.zip）: {candidate}")
        return candidate

    candidates = [
        path
        for path in output_dir.rglob("*.zip")
        if path.is_file() and is_complete_outer_zip(path)
    ]
    if not candidates:
        raise FileNotFoundError(
            f"output 中没有完整外层 ZIP: {output_dir}；请先执行 Y 模式，或使用 --package 指定"
        )
    return max(candidates, key=lambda path: path.stat().st_mtime_ns)


def choose_local_package(output_dir: Path, package: Path | None) -> Path:
    if package is not None:
        return find_input_package(output_dir, package)

    candidates = sorted(
        (
            path
            for path in output_dir.rglob("*.zip")
            if path.is_file() and is_complete_outer_zip(path)
        ),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(
            "output 中没有完整外层 ZIP；请先执行 Y 模式，或使用 --package 指定"
        )
    if not sys.stdin.isatty():
        return candidates[0]

    print("本地模式选择离线包：")
    for index, path in enumerate(candidates, 1):
        print(f"  {index}. {path}")
    selection = input("请选择序号，回车默认最新 [1] ").strip()
    index = 1 if not selection else int(selection)
    if index < 1 or index > len(candidates):
        raise ValueError(f"本地模式离线包序号超出范围: {index}")
    selected = candidates[index - 1]
    logging.info("m 模式本地模式选择离线包: %s", selected)
    return selected


def find_inner_zips(root: Path) -> tuple[Path, Path]:
    entries = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"]
    accuracy = [path for path in entries if path.name.lower().startswith("accuracy_")]
    image = [path for path in entries if path.name.lower().startswith("image_result_")]
    if len(accuracy) != 1 or len(image) != 1:
        raise ValueError(f"完整外层 ZIP 内层包数量错误: {root}")
    return accuracy[0], image[0]


# === patch-detail-iou ===
def find_detail_zip(root: Path) -> Path | None:
    """detail_*.zip 可选：至多一个，没有则返回 None。"""
    entries = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"]
    details = [path for path in entries if path.name.lower().startswith("detail_")]
    if not details:
        return None
    if len(details) > 1:
        raise ValueError(f"外层 ZIP 内包含多个 detail_*.zip: {details}")
    return details[0]
# === /patch-detail-iou ===


def _normalize_search_key(text: Any) -> str:
    """规范化搜索关键词：去除空白、tab、全角空格、零宽字符。"""
    if text is None:
        return ""
    s = str(text)
    s = s.replace('\u3000', '')  # 全角空格
    s = s.replace('\u00a0', '')  # NBSP
    s = s.replace('\u200b', '')  # 零宽空格
    s = s.replace('\ufeff', '')  # BOM / 零宽不换行空格
    s = re.sub(r'\s+', '', s)
    return s


def status_value(value: Any) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return value if value in STATUS_NAMES else 0


def percentage_value(numerator: int, denominator: int) -> float | int:
    if not denominator:
        return 0
    return int(numerator * 100 / denominator)


def sanitize_stem(value: str, fallback: str, max_length: int = 120) -> str:
    text = value.strip() or fallback
    text = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "-", text)
    text = re.sub(r"\s+", " ", text)
    text = text.strip(" ._-")
    if not text:
        text = fallback
    return text[:max_length].rstrip(" ._-") or fallback


def unique_filename(stem: str, suffix: str, used: set[str]) -> str:
    suffix = suffix if suffix.startswith(".") else f".{suffix}"
    candidate = f"{stem}{suffix}"
    counter = 2
    while candidate.lower() in used:
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def selected_filename_for_item(item: dict[str, Any], original_name: str) -> str:
    suffix = Path(original_name).suffix.lower() or ".jpg"
    recognition = str(item.get("recognition") or "").strip()
    point_name = str(item.get("pointName") or "").strip()
    point_code = str(item.get("pointCode") or "").strip()
    fallback = Path(original_name).stem
    parts = [part for part in (recognition, point_name or point_code) if part]
    stem = sanitize_stem("-".join(parts), fallback)
    # 去除对 Excel/WPS 超链接有影响的特殊字符
    stem = stem.replace("#", "").replace("%", "").replace("&", "").replace("?", "")
    return f"{stem}{suffix}"


def session_package_key(input_package: Path) -> str:
    """稳定的包指纹：绝对路径 + 文件大小。

    不含 mtime：同名文件被覆盖后 mtime 必变，用 mtime 会导致恢复命不中。
    size 相同即认为同一份包；内容变了 size 不变是极少数场景，此时用户
    可在页面上重新开始（删除 .review_state/<key>.json 即可）。
    """
    resolved = input_package.resolve()
    try:
        size = resolved.stat().st_size
    except OSError:
        size = 0
    payload = f"{resolved}|{size}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def prune_expired_states(state_dir: Path, ttl_seconds: int = STATE_TTL_SECONDS) -> int:
    """删除超过 TTL 的审核快照，返回清理数量。"""
    if not state_dir.is_dir():
        return 0
    now = datetime.now()
    removed = 0
    for path in state_dir.glob("*.json"):
        if not path.is_file():
            continue
        updated_at: datetime | None = None
        try:
            payload = load_json(path)
            value = str(payload.get("updated_at") or "").strip()
            if value:
                updated_at = datetime.fromisoformat(value)
        except Exception:
            updated_at = None
        if updated_at is None:
            try:
                updated_at = datetime.fromtimestamp(path.stat().st_mtime)
            except OSError:
                continue
        if (now - updated_at).total_seconds() > ttl_seconds:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        logging.info(
            "m 模式清理过期快照: %d 个（ttl=%d 秒）", removed, ttl_seconds
        )
    return removed


def reviewed_output_stem(input_package: Path) -> str:
    return input_package.stem.replace("未审核", "")


# === patch-export-name-limit ===
# 导出压缩包命名前的收敛（Windows 路径/可读性）：先把纯数字段整段去掉，
# 这样仍然超过 30 个字符时，只保留第一组连续中文。
EXPORT_NAME_LIMIT = 30
# 纯数字段：19 / 20261124153159 / 202611240609~202611241141 / 2026.11.24
_NUMERIC_SEGMENT_RE = re.compile(r"^[\d０-９]+(?:[~～\-—.．:/][\d０-９]+)*$")


def _is_numeric_segment(segment: str) -> bool:
    text = str(segment or "").strip()
    return bool(text) and bool(_NUMERIC_SEGMENT_RE.match(text))


def _first_cjk_run(text: str) -> str:
    match = re.search(r"[\u4e00-\u9fff]+", str(text or ""))
    return match.group(0) if match else ""


def limit_export_stem(stem: str, limit: int = EXPORT_NAME_LIMIT) -> str:
    """导出名收敛：去纯数字段 → 仍超长则只留首组中文。

    例（limit=30）：
      「19_宁夏京能红墩子光伏站_202611240609~202611241141_巡视-离线包_m_20261124115041」
        → 「宁夏京能红墩子光伏站_巡视-离线包_m」
      「20250506115655_闵村光伏_algo_tool离线包_m_20261124153159」
        → 「闵村光伏_algo_tool离线包_m」
      「19_宁夏京能红墩子光伏站_啊撒旦飞洒发顺丰1_巡视-离线_m_阿道夫…」
        → 「宁夏京能红墩子光伏站」
    去完纯数字段为空（名字本身全是数字）时保留原名，不做清空。
    """
    text = str(stem or "").strip()
    if not text:
        return text
    parts = [part for part in re.split(r"_+", text) if part.strip()]
    kept = [part for part in parts if not _is_numeric_segment(part)]
    cleaned = "_".join(kept).strip("_- .")
    if not cleaned:
        # 整个名字都是数字段：只在超长时截断，避免产出一个空名字
        return text[:limit].rstrip("_- .") or text
    if len(cleaned) > limit:
        cjk = _first_cjk_run(cleaned) or _first_cjk_run(text)
        # 首组中文本身也可能超长（整段中文站名），再按上限截一次
        cleaned = (cjk or cleaned)[:limit].rstrip("_- .") or cleaned[:limit]
    return cleaned
# === /patch-export-name-limit ===


def attachment_output_stem(input_package: Path) -> str:
    text = reviewed_output_stem(input_package)
    text = re.sub(r"^\d+[_-]", "", text)
    text = re.sub(r"(?i)[_-]?m[_-]?\d{14}$", "", text)
    text = re.sub(r"[_-]?\d{14}$", "", text)
    text = re.sub(r"(巡检|巡视|静默).*?$", "", text)
    text = text.replace("_", "-").strip(" -_*")
    return sanitize_stem(text, reviewed_output_stem(input_package))


def dated_attachment_output_stem(input_package: Path) -> str:
    return f"{datetime.now():%m%d}-{attachment_output_stem(input_package)}"


def calculate_statistics(stat: dict[str, Any], report_time: int | None = None) -> dict[str, Any]:
    images = stat.get("imagesData")
    if not isinstance(images, list):
        raise ValueError(f"imagesData 不是数组: {stat.get('algoType', '')}")

    correct = sum(1 for item in images if status_value(item.get("auditStatus")) == 1)
    inaccuracy = sum(1 for item in images if status_value(item.get("auditStatus")) == 2)
    blur = sum(1 for item in images if status_value(item.get("auditStatus")) == 3)
    detected = correct + inaccuracy
    total = len(images)

    stat["pointTotal"] = total
    stat["correct"] = correct
    stat["inaccuracy"] = inaccuracy
    stat["blur"] = blur
    stat["accuracyRate"] = percentage_value(correct, detected)
    stat["detectionRate"] = percentage_value(detected, total)
    if report_time is not None:
        stat["latestReportTime"] = report_time
    return stat


def prepare_accuracy_for_export(
    accuracy: dict[str, Any],
    report_time: int,
    save_problem_images: bool,
) -> dict[str, Any]:
    exported = copy.deepcopy(accuracy)
    statistics = exported.get("data", {}).get("statistic")
    if not isinstance(statistics, list):
        raise ValueError("accuracy.json 缺少 data.statistic 数组")

    for stat in statistics:
        if not isinstance(stat, dict):
            raise ValueError("statistic 条目不是对象")
        calculate_statistics(stat, report_time)
        if not save_problem_images:
            images = stat.get("imagesData")
            if not isinstance(images, list):
                raise ValueError(f"imagesData 不是数组: {stat.get('algoType', '')}")
            stat["imagesData"] = [
                item
                for item in images
                if status_value(item.get("auditStatus")) in (1, 2) or item.get("abnormal_type")
            ]
        
        # 清理异常状态标记字段
        for item in stat.get("imagesData", []):
            if isinstance(item, dict):
                item.pop("abnormal_type", None)
                item.pop("gray_problem_auto", None)
                item.pop("gray_problem_released", None)
    return exported


def build_state(accuracy: dict[str, Any]) -> list[dict[str, Any]]:
    statistics = accuracy.get("data", {}).get("statistic")
    if not isinstance(statistics, list):
        raise ValueError("accuracy.json 缺少 data.statistic 数组")

    categories: list[dict[str, Any]] = []
    for stat in statistics:
        if not isinstance(stat, dict):
            raise ValueError("statistic 条目不是对象")
        algo_type = str(stat.get("algoType") or "").strip()
        images = stat.get("imagesData")
        if not algo_type or not isinstance(images, list):
            raise ValueError(f"statistic 数据无效: {stat}")
        normalized_images: list[dict[str, Any]] = []
        for item in images:
            if not isinstance(item, dict):
                raise ValueError(f"imagesData 条目不是对象: {algo_type}")
            normalized = copy.deepcopy(item)
            normalized["auditStatus"] = status_value(normalized.get("auditStatus"))
            normalized_images.append(normalized)
        completed = sum(1 for item in normalized_images if item["auditStatus"] != 0)
        correct = sum(1 for item in normalized_images if item["auditStatus"] == 1)
        inaccuracy = sum(1 for item in normalized_images if item["auditStatus"] == 2)
        blur = sum(1 for item in normalized_images if item["auditStatus"] == 3)
        detected = correct + inaccuracy
        total = len(normalized_images)
        if not normalized_images:
            continue
        categories.append({
            "algoType": algo_type,
            "images": normalized_images,
            "completed": completed,
            "pointTotal": total,
            "correct": correct,
            "inaccuracy": inaccuracy,
            "blur": blur,
            "accuracyRate": percentage_value(correct, detected),
            "detectionRate": percentage_value(detected, total),
            "latestReportTime": stat.get("latestReportTime"),
        })
    return categories


def apply_mark(accuracy: dict[str, Any], algo_type: str, index: int, audit_status: int) -> dict[str, Any]:
    categories = accuracy.get("data", {}).get("statistic")
    if not isinstance(categories, list):
        raise ValueError("accuracy.json 缺少 data.statistic 数组")
    if audit_status not in (0, 1, 2, 3):
        raise ValueError(f"auditStatus 无效: {audit_status}")

    for stat in categories:
        if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
            continue
        images = stat.get("imagesData")
        if not isinstance(images, list) or index < 0 or index >= len(images):
            raise IndexError(f"点位索引无效: {algo_type}/{index}")
        images[index]["auditStatus"] = audit_status
        calculate_statistics(stat)
        state_category = build_state(accuracy)[
            next(i for i, item in enumerate(categories) if item is stat)
        ]
        return state_category
    raise KeyError(f"不存在的 algoType: {algo_type}")


def all_marked(accuracy: dict[str, Any]) -> bool:
    categories = build_state(accuracy)
    return bool(categories) and all(item["auditStatus"] != 0 for category in categories for item in category["images"])


# === patch-export-refresh-time ===
def export_time_fields(moment: datetime) -> dict[str, str]:
    """导出包内时间字段的统一取值（与导出批次同一秒）。"""
    return {
        "taskID": moment.strftime("%Y%m%d%H%M%S"),
        "taskRunTime": moment.strftime("%Y-%m-%d %H:%M:%S"),
        "statisticDate": moment.strftime("%Y%m%d"),
    }


def refresh_accuracy_timestamps(
    accuracy: dict[str, Any],
    moment: datetime | None = None,
) -> dict[str, str]:
    """把 accuracy.json 的 taskID / taskRunTime / statisticDate 刷成当前时间。

    标准位置在 data 层；部分老包在根层也有一份，原地同步但不新增根层 key。
    """
    values = export_time_fields(moment or datetime.now())
    if isinstance(accuracy, dict):
        for key, value in values.items():
            if key in accuracy:
                accuracy[key] = value
        inner = accuracy.get("data")
        if isinstance(inner, dict):
            for key, value in values.items():
                inner[key] = value
    return values


def refresh_image_timestamps(
    image_json: Any,
    moment: datetime | None = None,
) -> dict[str, str]:
    """把 image.json 根层的 taskID / taskRunTime 刷成当前时间（图片元数据无统计日期）。"""
    values = export_time_fields(moment or datetime.now())
    if isinstance(image_json, dict):
        image_json["taskID"] = values["taskID"]
        image_json["taskRunTime"] = values["taskRunTime"]
        # 个别老包的 image.json 也带统计日期：有则同步，无则不新增
        if "statisticDate" in image_json:
            image_json["statisticDate"] = values["statisticDate"]
    return values
# === /patch-export-refresh-time ===


def inject_metadata(obj: Any, metadata: dict[str, str]) -> Any:
    """递归替换已存在的 projectSN/stationSN/stationName 字段，不新增 key。"""
    if isinstance(obj, dict):
        for key in list(obj.keys()):
            if key in metadata and isinstance(obj[key], str):
                obj[key] = metadata[key]
            else:
                obj[key] = inject_metadata(obj[key], metadata)
        return obj
    if isinstance(obj, list):
        return [inject_metadata(item, metadata) for item in obj]
    return obj
# === patch-export-recognition-from-db ===
def apply_export_recognition(
    accuracy: dict[str, Any],
    resolver: Callable[[str, dict[str, Any]], str] | None,
) -> int:
    """detail 包导出前用「历史库结果 / detail 显示文本」覆盖 recognition。

    accuracy.json 里 detail 包的 recognition 常常只是占位值（如 ok），
    直接导出会把 ok 带给下游；这里按 pointCode 换成历史库里存的那段结果
    （已去「第x个目标:」「x.」等前缀）。resolver 返回空表示该点位确实没有
    可信文本，保留原值，避免导出空结果后还要人工补录。
    """
    if resolver is None:
        return 0
    changed = 0
    for statistic in accuracy.get("data", {}).get("statistic", []) or []:
        if not isinstance(statistic, dict):
            continue
        algo_type = str(statistic.get("algoType") or "").strip()
        images = statistic.get("imagesData")
        if not isinstance(images, list):
            continue
        for item in images:
            if not isinstance(item, dict):
                continue
            try:
                value = str(resolver(algo_type, item) or "").strip()
            except Exception:  # noqa: BLE001 - 单点取值失败不应中断导出
                logging.debug("导出 recognition 覆盖失败", exc_info=True)
                value = ""
            if not value:
                continue
            if str(item.get("recognition") or "") != value:
                item["recognition"] = value
                changed += 1
    return changed
# === /patch-export-recognition-from-db ===


def export_reviewed_package(
    input_package: Path,
    output_root: Path,
    accuracy: dict[str, Any],
    save_problem_images: bool,
    source_accuracy_root: Path | None = None,
    source_image_root: Path | None = None,
    metadata: dict[str, str] | None = None,
    detail_records: dict[str, dict[str, Any]] | None = None,
    box_color: str | None = None,
    moment: datetime | None = None,
    recognition_resolver: Callable[[str, dict[str, Any]], str] | None = None,
    keep_detail: bool = False,
) -> Path:
    timestamp = (moment or datetime.now()).replace(microsecond=0)
    stamp = timestamp.strftime("%Y%m%d%H%M%S")
    # === patch-export-name-limit ===
    # 命名前先收敛：去纯数字段，仍超 30 字则只留首组中文（见 limit_export_stem）。
    # 收敛后的名字直接作为外层 ZIP 名（不再追加 _m_时间戳），
    # 目录名仍保留 _m_时间戳，导出批次照样可追溯。
    output_stem = limit_export_stem(reviewed_output_stem(input_package)) or "未命名"
    # === /patch-export-name-limit ===
    # 目录名仍带 _m_时间戳：输入名若已带 _m（上一次导出），先剥掉再补，避免 _m_m_
    dir_stem = re.sub(r"(?i)[_-]?m$", "", output_stem).rstrip("_- .") or output_stem
    output_dir = nonconflicting_path(output_root / f"{dir_stem}_m_{stamp}")
    output_dir.mkdir(parents=True)
    report_time = int(timestamp.timestamp() * 1000)

    with zipfile.ZipFile(input_package) as outer:
        outer_names = [info.filename for info in outer.infolist() if not info.is_dir()]
        # === patch-detail-iou ===
        # 允许输入含 detail_*.zip；导出必写 accuracy_*.zip 和 image_result_*.zip，
        # detail_*.zip 若存在则原样保留（见 patch-export-keep-detail）。
        accuracy_names = [name for name in outer_names if name.lower().startswith("accuracy_")]
        image_names = [name for name in outer_names if name.lower().startswith("image_result_")]
        if len(accuracy_names) != 1 or len(image_names) != 1:
            raise ValueError(
                "输入外层 ZIP 必须包含一个 accuracy_*.zip 和一个 image_result_*.zip"
            )
        # === patch-export-keep-detail ===
        # detail_*.zip 只是录入辅助（result_text/result_items 供标注页显示）；
        # 现在导出时 recognition 已按历史库/detail 文本回填 accuracy.json，
        # 下游不再依赖 detail 包，所以默认不带出，只有 config 里
        # export_keep_detail_zip: yes 才原样保留。
        detail_names = [
            name
            for name in outer_names
            if name.lower().startswith("detail_") and name.lower().endswith(".zip")
        ]
        if detail_names and not keep_detail:
            logging.info(
                "导出不保留 detail_*.zip（export_keep_detail_zip=no）: %s",
                ", ".join(detail_names),
            )
            detail_names = []
        elif detail_names:
            logging.info(
                "导出保留 detail_*.zip（export_keep_detail_zip=yes）: %s",
                ", ".join(detail_names),
            )
        # === /patch-export-keep-detail ===
        # === /patch-detail-iou ===
        outer_extract = output_dir / "_outer"
        safe_extract(input_package, outer_extract)

    accuracy_zip, image_zip = find_inner_zips(outer_extract)
    accuracy_root = output_dir / "_accuracy"
    image_root = output_dir / "_image"
    if source_accuracy_root and source_image_root:
        # 直接使用内存中最新的目录（含所有替换、标注修改），跳过旧包解压
        shutil.copytree(source_accuracy_root, accuracy_root)
        shutil.copytree(source_image_root, image_root)
    else:
        safe_extract(accuracy_zip, accuracy_root)
        safe_extract(image_zip, image_root)

    accuracy_json = find_single_file(accuracy_root, "accuracy.json")
    image_json_path = find_single_file(image_root, "image.json")
    exported_accuracy = prepare_accuracy_for_export(
        accuracy,
        report_time=report_time,
        save_problem_images=save_problem_images,
    )
    if metadata:
        inject_metadata(exported_accuracy, metadata)
    # === patch-export-recognition-from-db ===
    overridden = apply_export_recognition(exported_accuracy, recognition_resolver)
    if overridden:
        logging.info(
            "m 模式导出 recognition 覆盖: %d 条（历史库/detail 文本，替代 ok 占位值）",
            overridden,
        )
    # === /patch-export-recognition-from-db ===
    # === patch-export-refresh-time ===
    # 导出前把包内时间刷成当前批次（与目录名/外层 ZIP 同一秒）：带不带 detail_*.zip 都生效。
    # 否则审核包一直沿用原始采集时间，下游按 taskID/statisticDate 归档会认成没更新。
    refreshed = refresh_accuracy_timestamps(exported_accuracy, timestamp)
    try:
        image_json = load_json(image_json_path)
        if isinstance(image_json, (dict, list)):
            if metadata:
                inject_metadata(image_json, metadata)
            refresh_image_timestamps(image_json, timestamp)
            write_json(image_json_path, image_json)
        else:
            logging.warning(
                "image.json 不是对象/数组，跳过 metadata 注入与时间刷新: %s",
                image_json_path,
            )
    except Exception as exc:
        logging.warning("image.json 时间刷新失败: %s (%s)", image_json_path, exc)
    logging.info(
        "m 模式导出时间已刷新: taskID=%s taskRunTime=%s statisticDate=%s",
        refreshed["taskID"],
        refreshed["taskRunTime"],
        refreshed["statisticDate"],
    )
    # === /patch-export-refresh-time ===
    write_json(accuracy_json, exported_accuracy)

    image_tree = image_root / "image"
    # === patch-render-offset-cover ===
    if detail_records:
        import cv2
        import numpy as np
        from PIL import Image
        for stat in exported_accuracy.get("data", {}).get("statistic", []):
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData", []):
                if isinstance(item, dict) and item.get("abnormal_type") == "偏移":
                    image_name = str(item.get("imageName") or "").strip()
                    if not image_name:
                        continue
                    target_img = image_tree / algo_type / image_name
                    if not target_img.is_file():
                        continue
                    
                    record = None
                    key = f"{algo_type}|{image_name}"
                    if key in detail_records:
                        record = detail_records[key]
                    else:
                        for k, v in detail_records.items():
                            if isinstance(v, dict) and v.get("algo_type") == algo_type and Path(str(v.get("image_url"))).name == image_name:
                                record = v
                                break
                    if record:
                        pts = _detail_raw_points(record, algo_type)
                        if pts:
                            try:
                                pil_img = Image.open(target_img).convert('RGB')
                                cv_img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                                polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
                                cv2.polylines(cv_img, [polygon], isClosed=True,
                                              color=parse_box_bgr(box_color), thickness=2)
                                is_success, im_buf_arr = cv2.imencode(target_img.suffix, cv_img)
                                if is_success:
                                    im_buf_arr.tofile(str(target_img))
                            except Exception as exc:
                                logging.warning("覆盖偏移图片失败: %s (%s)", target_img, exc)
    # === /patch-render-offset-cover ===
    
    validate_reviewed_package(exported_accuracy, image_tree)

    rebuilt_accuracy = output_dir / accuracy_zip.name
    rebuilt_image = output_dir / image_zip.name
    zip_dir_contents(accuracy_root, rebuilt_accuracy)
    zip_dir_contents(image_root, rebuilt_image)

    # === patch-export-name-limit ===
    output_package = nonconflicting_path(output_dir / f"{output_stem}.zip")
    # === /patch-export-name-limit ===
    with zipfile.ZipFile(output_package, "w", compression=zipfile.ZIP_DEFLATED) as outer:
        outer.write(rebuilt_accuracy, rebuilt_accuracy.name)
        outer.write(rebuilt_image, rebuilt_image.name)
        # === patch-export-keep-detail ===
        kept_detail_names: list[str] = []
        for name in detail_names:
            source = outer_extract / name
            if not source.is_file():
                logging.warning("导出保留 detail 包失败（源文件缺失）: %s", name)
                continue
            outer.write(source, name)
            kept_detail_names.append(name)
        # === /patch-export-keep-detail ===
    with zipfile.ZipFile(output_package) as archive:
        names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
    expected_names = sorted(
        [rebuilt_accuracy.name, rebuilt_image.name] + kept_detail_names
    )
    if expected_names != names:
        raise ValueError(f"新外层 ZIP 条目不符合预期: {names}")

    shutil.rmtree(outer_extract, ignore_errors=True)
    shutil.rmtree(accuracy_root, ignore_errors=True)
    shutil.rmtree(image_root, ignore_errors=True)
    logging.info("m 模式产出完成: %s", output_package)
    return output_package


def validate_reviewed_package(accuracy: dict[str, Any], image_root: Path) -> None:
    categories = accuracy.get("data", {}).get("statistic")
    if not isinstance(categories, list):
        raise ValueError("导出校验失败: data.statistic 不是数组")

    missing_total = 0
    for stat in categories:
        algo_type = str(stat.get("algoType") or "")
        images = stat.get("imagesData") or []
        if not isinstance(images, list):
            raise ValueError(f"导出校验失败: imagesData 不是数组: {algo_type}")
        image_dir = image_root / algo_type
        disk_names = {path.name for path in image_dir.iterdir() if path.is_file()} if image_dir.is_dir() else set()
        json_names = [str(item.get("imageName") or "") for item in images]
        if len(json_names) != len(set(json_names)):
            logging.warning("导出校验: imageName 重复，保留原状: %s", algo_type)
        missing = sorted(set(json_names) - disk_names)
        if not missing:
            continue
        # 缺失图片自动补齐：用 sources/images/Image_missing.jpg 兜底
        try:
            placeholder = load_missing_image_bytes()
        except Exception as exc:
            raise ValueError(
                f"导出校验失败: 图片缺失且无法生成兜底图: {algo_type} -> "
                f"{missing[:5]} ({type(exc).__name__}: {exc})"
            ) from exc
        try:
            image_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(
                f"导出校验失败: 无法创建图片目录 {image_dir}: {exc}"
            ) from exc
        for name in missing:
            target = image_dir / name
            try:
                target.write_bytes(placeholder)
            except OSError as exc:
                raise ValueError(
                    f"导出校验失败: 无法写入兜底图 {target}: {exc}"
                ) from exc
        missing_total += len(missing)
        logging.warning(
            "导出校验: 图片缺失已用兜底图补齐: %s -> %d 张 (%s)",
            algo_type, len(missing), missing[:5],
        )
    if missing_total:
        logging.warning("导出校验: 本次共补齐缺失图片 %d 张", missing_total)


@dataclass(frozen=True)
class ReviewSessionOptions:
    config_path: Path
    database_path: Path | None
    state_dir: Path | None
    source_package: Path | None
    save_problem_images: bool
    show_algorithm_diff_in_report: bool
    recognition_red_keywords: list[str]
    point_name_red_keywords: list[str]
    point_name_end_open: bool
    point_name_end_characters: int
    point_name_end_character_color: str
    default_zoom: float
    auto_click_times_ms: list[int]
    show_auto_click: bool
    show_mark_all_correct: bool
    show_mark_same_recognition: bool
    exit_after_export: bool
    web_hotkeys: dict[str, str]
    newkeywords: list[str]
    default_wrong_keywords: list[str]
    default_problem_keywords: list[str]
    extra_xlsx_recognition_enabled: bool
    extra_xlsx_recognition_keywords: list[str]
    show_algorithm_normal: bool
    checklist_image_width_enabled: bool
    algo_type_labels: dict[str, str]
    solution_rules: list[tuple[str, str, str]]
    solution_options: list[str]
    responsible_rules: list[tuple[str, str]]
    recheck_wrong_and_problem: bool = False
    review_snapshot_enabled: bool = False
    recognition_edit_show_chars: int = 5
    direct_problem_images: list[str] | None = None
    direct_errors: list[str] | None = None
    trueno_inference_mode: str = "local"
    ref_panel_width: int = 120
    draw_calib_by_default: bool = False
    abnormal_hotkey: str = "."
    auto_offset_threshold: float = 0.0
    checklist_style: str = "classic"
    mode2_box_color: str = "blue"
    mode2_box_thickness: int = 3
    calib_box_color: str = "blue"
    calib_box_thickness: int = 2
    # 导出前是否提示“存在异常点位”（yes=需二次点击确认，no=点击即导出）
    export_confirm_abnormal: bool = True
    # 导出包是否保留 detail_*.zip（默认 False：录入用的 detail 包不进输出）
    export_keep_detail_zip: bool = False
    # 辅助原图包 orig_images-*.zip 的导出范围：0=只错误 1=只问题图片 2=都导出
    orig_images_export_mode: int = 0
    # 偏移/模糊/遮掩/失误 快捷键与“清空状态”快捷键（authority.yaml）
    abnormal_hotkey_offset: str = "z"
    abnormal_hotkey_blur: str = "x"
    abnormal_hotkey_occlusion: str = "c"
    abnormal_hotkey_mistake: str = "v"
    clear_status_hotkey: str = " "

    def session_kwargs(self) -> dict[str, Any]:
        return {
            "config_path": self.config_path,
            "database_path": self.database_path,
            "state_dir": self.state_dir,
            "source_package": self.source_package,
            "save_problem_images": self.save_problem_images,
            "show_algorithm_diff_in_report": self.show_algorithm_diff_in_report,
            "recognition_red_keywords": self.recognition_red_keywords,
            "point_name_red_keywords": self.point_name_red_keywords,
            "point_name_end_open": self.point_name_end_open,
            "point_name_end_characters": self.point_name_end_characters,
            "point_name_end_character_color": self.point_name_end_character_color,
            "default_zoom": self.default_zoom,
            "auto_click_times_ms": self.auto_click_times_ms,
            "show_auto_click": self.show_auto_click,
            "show_mark_all_correct": self.show_mark_all_correct,
            "show_mark_same_recognition": self.show_mark_same_recognition,
            "exit_after_export": self.exit_after_export,
            "web_hotkeys": self.web_hotkeys,
            "newkeywords": self.newkeywords,
            "default_wrong_keywords": self.default_wrong_keywords,
            "default_problem_keywords": self.default_problem_keywords,
            "extra_xlsx_recognition_enabled": self.extra_xlsx_recognition_enabled,
            "extra_xlsx_recognition_keywords": self.extra_xlsx_recognition_keywords,
            "show_algorithm_normal": self.show_algorithm_normal,
            "checklist_image_width_enabled": self.checklist_image_width_enabled,
            "algo_type_labels": self.algo_type_labels,
            "solution_rules": self.solution_rules,
            "solution_options": self.solution_options,
            "responsible_rules": self.responsible_rules,
            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,
            "review_snapshot_enabled": self.review_snapshot_enabled,
            "recognition_edit_show_chars": self.recognition_edit_show_chars,
            "direct_problem_images": self.direct_problem_images,
            "direct_errors": self.direct_errors,
            "trueno_inference_mode": self.trueno_inference_mode,
            "ref_panel_width": self.ref_panel_width,
            "draw_calib_by_default": self.draw_calib_by_default,
            "abnormal_hotkey": self.abnormal_hotkey,
            "auto_offset_threshold": self.auto_offset_threshold,
            "checklist_style": self.checklist_style,
            "mode2_box_color": self.mode2_box_color,
            "mode2_box_thickness": self.mode2_box_thickness,
            "calib_box_color": self.calib_box_color,
            "calib_box_thickness": self.calib_box_thickness,
            "export_confirm_abnormal": self.export_confirm_abnormal,
            "export_keep_detail_zip": self.export_keep_detail_zip,
            "orig_images_export_mode": self.orig_images_export_mode,
            "abnormal_hotkey_offset": self.abnormal_hotkey_offset,
            "abnormal_hotkey_blur": self.abnormal_hotkey_blur,
            "abnormal_hotkey_occlusion": self.abnormal_hotkey_occlusion,
            "abnormal_hotkey_mistake": self.abnormal_hotkey_mistake,
            "clear_status_hotkey": self.clear_status_hotkey,
        }


@dataclass(frozen=True)
class ExportedFiles:
    package: Path
    checklist: Path
    orig_images_zip: Path | None = None


class ReviewSession:
    def __init__(
        self,
        input_package: Path,
        output_root: Path,
        temp_root: Path,
        config_path: Path,
        save_problem_images: bool,
        recognition_red_keywords: list[str],
        point_name_red_keywords: list[str],
        point_name_end_open: bool,
        point_name_end_characters: int,
        point_name_end_character_color: str,
        default_zoom: float,
        auto_click_times_ms: list[int],
        show_auto_click: bool,
        show_mark_all_correct: bool,
        show_mark_same_recognition: bool,
        exit_after_export: bool,
        web_hotkeys: dict[str, str],
        newkeywords: list[str],
        default_wrong_keywords: list[str],
        default_problem_keywords: list[str],
        extra_xlsx_recognition_enabled: bool,
        extra_xlsx_recognition_keywords: list[str],
        show_algorithm_normal: bool,
        checklist_image_width_enabled: bool,
        algo_type_labels: dict[str, str],
        solution_rules: list[tuple[str, str, str]],
        solution_options: list[str],
        responsible_rules: list[tuple[str, str]],
        database_path: Path | None = None,
        state_dir: Path | None = None,
        source_package: Path | None = None,
        show_algorithm_diff_in_report: bool = False,
        recheck_wrong_and_problem: bool = False,
        review_snapshot_enabled: bool = False,
        recognition_edit_show_chars: int = 5,
        direct_problem_images: list[str] | None = None,
        direct_errors: list[str] | None = None,
        trueno_inference_mode: str = "local",
        ref_panel_width: int = 120,
        draw_calib_by_default: bool = False,
        abnormal_hotkey: str = ".",
        auto_offset_threshold: float = 0.0,
        checklist_style: str = "classic",
        mode2_box_color: str = "blue",
        mode2_box_thickness: int = 3,
        calib_box_color: str = "blue",
        calib_box_thickness: int = 2,
        export_confirm_abnormal: bool = True,
        export_keep_detail_zip: bool = False,
        orig_images_export_mode: int = 0,
        abnormal_hotkey_offset: str = "z",
        abnormal_hotkey_blur: str = "x",
        abnormal_hotkey_occlusion: str = "c",
        abnormal_hotkey_mistake: str = "v",
        clear_status_hotkey: str = " ",
    ) -> None:
        self.input_package = input_package
        self.source_package = Path(source_package) if source_package is not None else None
        self.show_algorithm_diff_in_report = bool(show_algorithm_diff_in_report)
        self.recheck_wrong_and_problem = bool(recheck_wrong_and_problem)
        self.review_snapshot_enabled = bool(review_snapshot_enabled)
        self.recognition_edit_show_chars = recognition_edit_show_chars
        self.direct_problem_images = direct_problem_images or []
        self.direct_errors = direct_errors or []
        self.trueno_inference_mode = trueno_inference_mode
        self.ref_panel_width = ref_panel_width
        self.draw_calib_by_default = draw_calib_by_default
        self.abnormal_hotkey = abnormal_hotkey
        self.auto_offset_threshold = auto_offset_threshold
        self.checklist_style = checklist_style
        self.mode2_box_color = mode2_box_color
        self.mode2_box_thickness = mode2_box_thickness
        self.calib_box_color = calib_box_color
        self.calib_box_thickness = calib_box_thickness
        self.export_confirm_abnormal = bool(export_confirm_abnormal)
        self.export_keep_detail_zip = bool(export_keep_detail_zip)
        self.orig_images_export_mode = int(orig_images_export_mode)
        if self.orig_images_export_mode not in ORIG_IMAGES_EXPORT_MODE_STATUSES:
            self.orig_images_export_mode = ORIG_IMAGES_EXPORT_MODE_DEFAULT
        self.abnormal_hotkey_offset = str(abnormal_hotkey_offset or "z")
        self.abnormal_hotkey_blur = str(abnormal_hotkey_blur or "x")
        self.abnormal_hotkey_occlusion = str(abnormal_hotkey_occlusion or "c")
        self.abnormal_hotkey_mistake = str(abnormal_hotkey_mistake or "v")
        self.clear_status_hotkey = str(clear_status_hotkey)
        self.output_root = output_root
        self.config_path = config_path
        self.save_problem_images = save_problem_images
        self.recognition_red_keywords = recognition_red_keywords
        self.point_name_red_keywords = point_name_red_keywords
        self.point_name_end_open = point_name_end_open
        self.point_name_end_characters = point_name_end_characters
        self.point_name_end_character_color = point_name_end_character_color
        self.default_zoom = default_zoom
        self.auto_click_times_ms = auto_click_times_ms
        self.show_auto_click = show_auto_click
        self.show_mark_all_correct = show_mark_all_correct
        self.show_mark_same_recognition = show_mark_same_recognition
        self.exit_after_export = exit_after_export
        self.web_hotkeys = web_hotkeys
        self.newkeywords = newkeywords
        self.default_wrong_keywords = default_wrong_keywords
        self.default_problem_keywords = default_problem_keywords
        self.extra_xlsx_recognition_enabled = extra_xlsx_recognition_enabled
        self.extra_xlsx_recognition_keywords = extra_xlsx_recognition_keywords
        self.show_algorithm_normal = show_algorithm_normal
        self.checklist_image_width_enabled = checklist_image_width_enabled
        self.algo_type_labels = algo_type_labels
        self.solution_rules = solution_rules
        self.solution_options = solution_options
        self.responsible_rules = responsible_rules
        self.annotation_db = AnnotationDatabase(database_path) if database_path else None
        self.temp_root = temp_root
        self.state_dir = (
            Path(state_dir)
            if state_dir is not None
            else (self.output_root / SESSION_STATE_DIRNAME)
        )
        # 改为存放在临时目录，避免在 output_root 生成文件夹，程序结束会自动清理
        # 改为存放在输出目录的隐藏文件夹，供后续 workload_record 使用，用完即删
        self.backup_dir = self.output_root / ".workload_images"
        self.outer_root = temp_root / "outer"
        self.accuracy_root = temp_root / "accuracy"
        self.image_root = temp_root / "image_result"
        safe_extract(input_package, self.outer_root)
        self.accuracy_zip, self.image_zip = find_inner_zips(self.outer_root)
        safe_extract(self.accuracy_zip, self.accuracy_root)
        safe_extract(self.image_zip, self.image_root)
        self.accuracy_path = find_single_file(self.accuracy_root, "accuracy.json")
        self.image_json_path = find_single_file(self.image_root, "image.json")
        self.image_tree = self.image_root / "image"
        self.accuracy = load_json(self.accuracy_path)
        # === patch-detail-iou ===
        self.detail_iou_threshold = load_authority_detail_iou_threshold(
            Path(__file__).resolve().parent
        )
        self.detail_zip = find_detail_zip(self.outer_root)
        self.detail_records: dict[str, dict[str, Any]] = {}
        self.detail_root: Path | None = None
        if self.detail_zip is not None:
            self.detail_root = temp_root / "detail"
            safe_extract(self.detail_zip, self.detail_root)
            try:
                detail_path = find_single_file(self.detail_root, "detail.json")
                detail_doc = load_json(detail_path)
                raw_records = detail_doc.get("records") if isinstance(detail_doc, dict) else None
                if isinstance(raw_records, dict):
                    self.detail_records = {
                        str(key): value
                        for key, value in raw_records.items()
                        if isinstance(value, dict)
                    }
                logging.info(
                    "m 模式 detail_*.zip 已读取: %s（%d 条记录，阈值 %.2f）",
                    self.detail_zip.name,
                    len(self.detail_records),
                    self.detail_iou_threshold,
                )
            except FileNotFoundError:
                logging.warning("m 模式 detail_*.zip 内缺少 detail.json，忽略重合度显示")
        # === /patch-detail-iou ===
        # === patch-annotation-overlay ===
        # 含 detail_*.zip 的包：先把所有识别框渲染进内存缓存，完成后再放行标注。
        self.overlay_cache: dict[str, bytes] = {}
        # patch-overlay-image-mode-coord: (algo, name) -> 显示像素/坐标像素
        self.overlay_coord_scales: dict[tuple[str, str], float] = {}
        self.overlay_done = 0
        self.overlay_total = 0
        self.overlay_ready = self.detail_zip is None
        self.overlay_lock = threading.Lock()
        # === patch-overlay-image-mode ===
        # 主图模式与放大倍数（config-*.yaml）；default 用 image_result 平台图。
        self.image_mode = _overlay_normalize_mode(
            load_yaml_scalar(self.config_path, "Annotation_Image_Mode", OVERLAY_MODE_DEFAULT)
        )
        try:
            self.image_zoom = float(
                load_yaml_scalar(self.config_path, "Annotation_Image_Zoom", str(OVERLAY_ZOOM_DEFAULT))
            )
        except (TypeError, ValueError):
            self.image_zoom = OVERLAY_ZOOM_DEFAULT
        if self.image_zoom <= 0:
            self.image_zoom = 1.0
        try:
            self.image_max_width = int(
                float(
                    load_yaml_scalar(
                        self.config_path, "Annotation_Image_Max_Width", str(OVERLAY_MAX_WIDTH_DEFAULT)
                    )
                )
            )
        except (TypeError, ValueError):
            self.image_max_width = OVERLAY_MAX_WIDTH_DEFAULT
        logging.info(
            "识别框图模式: %s（放大 %.2fx，宽度上限 %d）",
            self.image_mode,
            self.image_zoom,
            self.image_max_width,
        )
        # === patch-overlay-label-font ===
        # 黄框文字字号：字号 = 图宽 × (框宽/图宽) × scale，夹到 [min, max]
        try:
            self.label_font_scale = float(
                load_yaml_scalar(
                    self.config_path, "Annotation_Label_Font_Scale", str(OVERLAY_LABEL_FONT_SCALE)
                )
            )
        except (TypeError, ValueError):
            self.label_font_scale = OVERLAY_LABEL_FONT_SCALE
        try:
            self.label_font_min = int(
                float(
                    load_yaml_scalar(
                        self.config_path, "Annotation_Label_Font_Min", str(OVERLAY_LABEL_FONT_MIN)
                    )
                )
            )
        except (TypeError, ValueError):
            self.label_font_min = OVERLAY_LABEL_FONT_MIN
        try:
            self.label_font_max = int(
                float(
                    load_yaml_scalar(
                        self.config_path, "Annotation_Label_Font_Max", str(OVERLAY_LABEL_FONT_MAX)
                    )
                )
            )
        except (TypeError, ValueError):
            self.label_font_max = OVERLAY_LABEL_FONT_MAX
        if self.label_font_scale <= 0:
            self.label_font_scale = OVERLAY_LABEL_FONT_SCALE
        if self.label_font_min < 6:
            self.label_font_min = 6
        if self.label_font_max < self.label_font_min:
            self.label_font_max = self.label_font_min
        logging.info(
            "黄框文字字号: 框宽×%.2f（%d~%d px）",
            self.label_font_scale,
            self.label_font_min,
            self.label_font_max,
        )
        # === /patch-overlay-label-font ===
        # === /patch-overlay-image-mode ===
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
            try:
                self._warm_overlay_cache()
            except Exception as exc:  # 预热失败降级为按需渲染，不阻断标注
                logging.warning("识别框预渲染失败，改为按需渲染: %s", exc)
                self.overlay_ready = True
        # === /patch-annotation-overlay ===
        self.metadata = self._load_metadata()
        # === device-point-name-xlsx ===
        # 设备配置清单映射：仅在含 detail_*.zip 的包上生效（无 detail 的包行为不变）。
        self.device_point_map: dict[str, str] = {}
        self.device_config_info: dict[str, Any] = {}
        # 点位名称体检结果（供页面提示：缺失数量与回退策略）
        self.point_name_report: dict[str, Any] = {}
        # === /device-point-name-xlsx ===
        data = self.accuracy.get("data", {})
        fallback_audit_time = _format_archive_time(data.get("taskRunTime")) or "-"
        self.archive_audit_time = load_archive_audit_time(
            [self.accuracy_root, self.image_root],
            fallback_audit_time,
        )
        self.category_index = 0
        self.image_index = 0
        self.backed_up_images: set[str] = set()
        self.backup_names: set[str] = set()
        self.backup_records: dict[str, dict[str, str]] = {}
        fingerprint_source = (
            self.source_package if self.source_package is not None else self.input_package
        )
        self.session_key = session_package_key(fingerprint_source)
        self.state_path = self._build_state_path()
        if self.review_snapshot_enabled:
            self.state_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.exported: Path | None = None
        self.exported_checklist: Path | None = None
        restored_state = self._restore_state()
        self._apply_review_sorting(preserve_position=restored_state)
        self._apply_direct_execution()
        # === patch-abnormal-scope-only-problem ===
        self._normalize_abnormal_scope()
        # === /patch-abnormal-scope-only-problem ===
        self._apply_auto_abnormal()
        if self.annotation_db:
            skip_statuses = (2, 3) if self.recheck_wrong_and_problem else ()
            applied = self.annotation_db.apply_to_accuracy(
                self.accuracy,
                skip_statuses=skip_statuses,
                recognition_variants=self._history_recognition_variants,
                # detail 包只认 detail 显示文本，accuracy.json 的占位值不参与匹配
                strict_key=bool(self.detail_records),
            )
            if applied:
                self._clamp_position()
                logging.info("m/h 模式复用历史标注: %s 条", applied)
        # === patch-inference-focus ===
        self.infer_results: dict[tuple[str, str], dict[str, Any]] = {}
        self.infer_image_root = self.temp_root / "infer_images"
        self.inference_config = load_inference_config(config_path)
        # === patch-inference-focus-h-only ===
        if self.inference_config.get("enabled"):
            if self.annotation_db is not None:
                logging.info("推理聚焦：H 模式启用")
                self._run_batch_inference()
            else:
                logging.info("推理聚焦：非 H 模式，跳过")
        # === patch-gray-problem-image ===
        # 放在历史标注回填之后：黑白问题图的判定不被历史结果覆盖。
        try:
            self._apply_gray_problem_images()
        except Exception as exc:
            logging.warning("黑白问题图落判失败: %s", exc)
        # === /patch-gray-problem-image ===
        validate_reviewed_package(self.accuracy, self.image_tree)
        self._log_detail_recognition_coverage()


    # === patch-inference-focus ===
    def _load_metadata(self) -> dict[str, str]:
        result: dict[str, str] = {}
        image_json: dict[str, Any] = {}
        try:
            loaded = load_json(self.image_json_path)
            if isinstance(loaded, dict):
                image_json = loaded
        except Exception:
            image_json = {}
        for field in ("projectSN", "stationSN", "stationName"):
            value = find_metadata_value(self.accuracy, field)
            if not value:
                value = find_metadata_value(image_json, field)
            result[field] = str(value or "").strip()
        return result
    # === device-point-name-xlsx ===
    def all_point_codes(self) -> list[str]:
        """该包内所有点位的 pointCode（用于与设备配置清单核对归属）。"""
        codes: list[str] = []
        statistics = self.accuracy.get("data", {}).get("statistic")
        if not isinstance(statistics, list):
            return codes
        for stat in statistics:
            if not isinstance(stat, dict):
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                code = str(item.get("pointCode") or "").strip()
                if code:
                    codes.append(code)
        return codes
    def apply_device_config(self, parsed: dict[str, Any], report: dict[str, Any] | None = None) -> dict[str, Any]:
        """登记设备配置清单映射。仅含 detail_*.zip 的包允许登记。"""
        with self.lock:
            if self.detail_zip is None:
                raise ValueError("当前离线包不含 detail_*.zip，无需导入设备配置清单")
            self.device_point_map = dict(parsed.get("pointNames") or {})
            self.device_config_info = dict(report or {})
            return {
                "deviceConfig": dict(self.device_config_info),
                "mapped": len(self.device_point_map),
            }
    # === /device-point-name-xlsx ===
    def update_metadata(self, field: str, value: str) -> dict[str, Any]:
        if field not in ("projectSN", "stationSN", "stationName"):
            raise ValueError(f"不支持的元数据字段: {field!r}")
        value = str(value or "").strip()
        if not value:
            logging.warning(
                "元数据 %s 为空，拒绝覆盖（保留原值 %r）",
                field,
                self.metadata.get(field, ""),
            )
            raise ValueError(f"{field} 不能为空")
        with self.lock:
            self.metadata[field] = value
        return self.state()
    def _project_root_for_inference(self) -> Path:
        current = self.config_path.resolve().parent
        while current != current.parent:
            if (current / "Cargo.toml").is_file():
                return current
            current = current.parent
        return self.config_path.resolve().parent.parent.parent

    def _run_batch_inference(self) -> None:
        """对配置中 infer_algo_types 的所有图片做批量推理，生成渲染图。"""
        cfg = self.inference_config or {}
        if not cfg.get("enabled"):
            return
        try:
            from inference_onnx import OnnxInferencer, render_inference_image
        except Exception as exc:
            logging.warning("导入推理模块失败，跳过推理聚焦: %s", exc)
            return
        model_path_raw = str(cfg.get("model_path") or "").strip()
        if not model_path_raw:
            logging.warning("inference.model_path 未配置，跳过推理聚焦")
            return
        model_path = Path(model_path_raw)
        if not model_path.is_absolute():
            model_path = self._project_root_for_inference() / model_path
        if not model_path.is_file():
            logging.warning("推理模型不存在，跳过推理聚焦: %s", model_path)
            return
        try:
            inferencer = OnnxInferencer(
                model_path,
                input_size=int(cfg.get("input_size", 640)),
                conf_thres=float(cfg.get("confidence_threshold", 0.35)),
                nms_thres=float(cfg.get("nms_threshold", 0.45)),
            )
        except Exception as exc:
            logging.warning("加载 ONNX 模型失败，跳过推理聚焦: %s", exc)
            return
        algo_types = {
            str(item).strip()
            for item in (cfg.get("infer_algo_types") or [])
            if str(item).strip()
        }
        if not algo_types:
            logging.info("inference.infer_algo_types 为空，跳过推理聚焦")
            return
        # === patch-inference-focus-h-only ===
        pending = []  # (algo_type, image_name, recognition, src, point_name)
        skipped_confirmed = 0
        skipped_algo = 0
        skipped_gray = 0  # patch-gray-problem-image
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            if algo_type not in algo_types:
                skipped_algo += len(stat.get("imagesData") or [])
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                audit_status = int(item.get("auditStatus") or 0)
                if audit_status != 0:
                    skipped_confirmed += 1
                    continue
                image_name = str(item.get("imageName") or "").strip()
                if not image_name:
                    continue
                src = self.image_tree / algo_type / image_name
                if not src.is_file():
                    continue
                # === patch-gray-problem-image ===
                # 黑白问题图已直接判为「问题图片」，不做 ONNX 推理
                if (algo_type, image_name) in getattr(self, "gray_problem_keys", ()):
                    skipped_gray += 1
                    continue
                # === /patch-gray-problem-image ===
                recognition = str(item.get("recognition") or "")
                if self.detail_records:
                    # 兼容 detail_*.zip：渲染 recognition 文字与 mode2“识别结果”列同一数据来源
                    recognition = self._get_mode2_recognition(algo_type, image_name, recognition)
                point_name = str(item.get("pointName") or item.get("pointCode") or "")
                pending.append((algo_type, image_name, recognition, src, point_name))
        if not pending:
            logging.info(
                "推理聚焦：无未确认待推理图片，跳过加载 ONNX"
                "（跳过已确认 %d 张，跳过非目标算法 %d 张，跳过黑白问题图 %d 张）",
                skipped_confirmed,
                skipped_algo,
                skipped_gray,
            )
            return
        logging.info(
            "推理聚焦：待推理 %d 张，跳过已确认 %d 张，跳过非目标算法 %d 张，跳过黑白问题图 %d 张",
            len(pending),
            skipped_confirmed,
            skipped_algo,
            skipped_gray,
        )
        draw_boxes = bool(cfg.get("draw_boxes", True))
        draw_recognition = bool(cfg.get("draw_recognition", True))
        draw_point_name = bool(cfg.get("draw_pointName", False))
        point_name_position = str(cfg.get("pointName_position") or "top_left").strip().lower()
        recog_color = str(cfg.get("recognition_color") or "#FFD700")
        box_green = str(cfg.get("box_color_green") or "#00FF00")
        box_red = str(cfg.get("box_color_red") or "#FF0000")
        line_width = int(cfg.get("box_line_width", 2))

        point_name_end_open = getattr(self, "point_name_end_open", False)
        point_name_end_characters = getattr(self, "point_name_end_characters", 0)
        point_name_color_name = getattr(self, "point_name_end_character_color", "")
        
        point_name_color = "#57d38c"
        if point_name_color_name:
            color_lower = point_name_color_name.lower()
            if color_lower in POINT_NAME_END_COLORS:
                point_name_color = POINT_NAME_END_COLORS[color_lower]
            elif point_name_color_name.startswith("#") and len(point_name_color_name) in (4, 7):
                point_name_color = point_name_color_name
        if draw_point_name and not any(str(item[4] or "").strip() for item in pending):
            logging.info("推理聚焦: 待推理图片均无点位名称，渲染图不会绘制点位名")
        self.infer_image_root.mkdir(parents=True, exist_ok=True)
        total = 0
        no_box = 0
        for algo_type, image_name, recognition, src, point_name in pending:
            if point_name_end_open and point_name_end_characters > 0:
                point_name = point_name[-point_name_end_characters:]
            try:
                if self._infer_one(
                    inferencer, src, algo_type, image_name, recognition,
                    draw_boxes, draw_recognition, recog_color,
                    box_green, box_red, line_width,
                    draw_point_name=draw_point_name,
                    point_name=point_name,
                    point_name_color=point_name_color,
                    point_name_position=point_name_position,
                ):
                    total += 1
                else:
                    no_box += 1
            except Exception as exc:
                no_box += 1
                logging.warning(
                    "推理失败，跳过: %s/%s: %s", algo_type, image_name, exc
                )
        logging.info(
            "推理聚焦: 完成 %d 张（已绘制 %d 张，无检测框跳过 %d 张）",
            len(pending),
            total,
            no_box,
        )

    def _infer_one(
        self,
        inferencer: Any,
        src: Path,
        algo_type: str,
        image_name: str,
        recognition: str,
        draw_boxes: bool,
        draw_recognition: bool,
        recog_color: str,
        box_green: str,
        box_red: str,
        line_width: int,
        draw_point_name: bool = False,
        point_name: str = "",
        point_name_color: str = "#57d38c",
        point_name_position: str = "top_left",
    ) -> bool:
        import cv2
        from inference_onnx import render_inference_image
        image = cv2.imread(str(src))
        if image is None:
            return False
        detections = inferencer.infer(image)
        if not detections:
            # 没有检测到框：无从绘制，前端回退原图
            return False
        if len(detections) > 1:
            # 多框（绿框/红框同时命中）时取置信度最高的一个：
            # 聚焦与绘制都以它为准，避免整张图被跳过、表现为“推理绘制失效”
            detections = [
                max(detections, key=lambda item: float(item.get("confidence") or 0.0))
            ]
        rendered = render_inference_image(
            image,
            detections,
            recognition,
            draw_boxes=draw_boxes,
            draw_recognition=draw_recognition,
            recognition_color=recog_color,
            box_color_green=box_green,
            box_color_red=box_red,
            line_width=line_width,
            draw_pointName=draw_point_name,
            point_name=point_name,
            point_name_color=point_name_color,
            pointName_position=point_name_position,
        )
        out_dir = self.infer_image_root / algo_type
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / image_name
        cv2.imwrite(str(out_path), rendered)
        self.infer_results[(algo_type, image_name)] = {
            "bbox": detections[0]["bbox"],
            "class_name": detections[0]["class_name"],
            "confidence": detections[0]["confidence"],
        }
        return True

    def _decorate_inference(self, categories: list[dict[str, Any]]) -> None:
        for category in categories:
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                key = (algo_type, str(item.get("imageName") or ""))
                info = self.infer_results.get(key)
                if info:
                    item["inferred"] = True
                    if info.get("bbox"):
                        item["bbox"] = info["bbox"]
                    else:
                        item.pop("bbox", None)
                else:
                    item["inferred"] = False

    # === patch-detail-iou ===
    def _decorate_detail_iou(self, categories: list[dict[str, Any]]) -> None:
        """为每个 item 注入 detail_iou / detail_iou_hit；detail 不存在时不注入。"""
        if not self.detail_records:
            for category in categories:
                for item in category.get("images") or []:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
            return
        threshold = self.detail_iou_threshold
        for category in categories:
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                record = self._lookup_detail_record(
                    algo_type, str(item.get("imageName") or "")
                )
                if record is None:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
                    continue
                iou, warn_bad, warn_no_res = _detail_iou_for_record(record, algo_type)
                item["detail_iou"] = round(float(iou), 4)
                item["detail_iou_hit"] = bool(iou >= threshold)
                item["detail_warn_bad"] = bool(warn_bad)
                item["detail_warn_no_res"] = bool(warn_no_res)
                item["has_calib"] = bool(_detail_raw_points(record, algo_type))

    # === patch: detail-recognition-display ===
    def _decorate_detail_recognition(self, categories: list[dict[str, Any]]) -> None:
        """标定页 recognition 显示区：导入 detail_*.zip 时改用 detail.json 匹配内容。

        数据来源与 mode2 清单“识别结果”列一致（_get_mode2_recognition）；
        未导入 detail_*.zip 或点位无匹配记录时，回退到原 recognition。
        """
        if not self.detail_records:
            for category in categories:
                for item in category.get("images") or []:
                    item.pop("recognition_display", None)
            return
        for category in categories:
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                default_rec = str(item.get("recognition") or "")
                item["recognition_display"] = self._get_mode2_recognition(
                    algo_type, str(item.get("imageName") or ""), default_rec
                )
    # === /patch: detail-recognition-display ===

    # === patch-cluster-mask-target-prefix ===
    def _review_cluster_key(self, algo_type: str, item: dict[str, Any]) -> str:
        """聚合键：detail 包用「屏蔽第N个目标:/{N.}序号」后的识别文本，显示文本不受影响。

        例：「第1个目标:红灯亮」「第2个目标:红灯亮」「{3.红灯亮}」聚合键同为「红灯亮」，
        会排在一起；但页面仍显示原始的「第x个目标:xxx」/「{x.xxx}」。
        """
        from rebuild_sources import mask_target_prefix

        raw = str(item.get("recognition") or "")
        if not self.detail_records:
            return raw
        display = self._get_mode2_recognition(
            algo_type, str(item.get("imageName") or ""), raw
        )
        return mask_target_prefix(display) or raw
    # === /patch-cluster-mask-target-prefix ===

    # === patch-history-recognition-match ===
    def _history_recognition_value(self, algo_type: str, item: dict[str, Any]) -> str:
        """历史库匹配/存档用的识别文本 = 标注页显示的那段结果（来自 detail.json）。

        传空串作为默认值：detail 里查不到该点位时返回空，绝不能退回
        accuracy.json 的 recognition（detail 包那里通常只是 ok 之类占位值），
        否则会把「数据已变」的点位也当成命中。
        """
        if not self.detail_records:
            return ""
        image_name = str(item.get("imageName") or "")
        if not image_name:
            return ""
        return str(self._get_mode2_recognition(algo_type, image_name, "") or "").strip()

    def _history_recognition_variants(
        self,
        algo_type: str,
        item: dict[str, Any],
    ) -> list[str]:
        """历史库匹配候选（仅含 detail_*.zip 的包生效）：只给 detail 显示文本。"""
        value = self._history_recognition_value(algo_type, item)
        return [value] if value else []
    # === /patch-history-recognition-match ===

    # === patch-export-recognition-from-db ===
    def _export_history_recognition_map(self) -> dict[str, str]:
        """本站在历史库里的 pointCode → recognition（已去前缀的那段结果）。"""
        if not (self.detail_records and self.annotation_db):
            return {}
        station_sn = find_metadata_value(self.accuracy, "stationSN")
        if not station_sn:
            return {}
        try:
            records = self.annotation_db.get_station_resolved(station_sn)
        except Exception as exc:  # noqa: BLE001 - 读库失败时退回 detail 文本
            logging.warning("导出读取历史库识别文本失败: %s", exc)
            return {}
        result: dict[str, str] = {}
        for code, record in records.items():
            value = str(getattr(record, "recognition", "") or "").strip()
            if value:
                result[str(code)] = value
        return result

    def _export_recognition_resolver(
        self,
    ) -> Callable[[str, dict[str, Any]], str] | None:
        """detail 包导出 accuracy.json 的 recognition 取值。

        优先级：历史库（本轮刚存的前端结果，已去前缀）> detail 显示文本
        （同样去前缀）> 原值。返回 None 表示不是 detail 包，完全不动。
        """
        if not self.detail_records:
            return None
        history = self._export_history_recognition_map()

        def resolve(algo_type: str, item: dict[str, Any]) -> str:
            code = str(item.get("pointCode") or "").strip()
            if code:
                value = history.get(code, "")
                if value:
                    return value
            text = self._history_recognition_value(algo_type, item)
            return normalize_recognition_for_store(text) if text else ""

        return resolve
    # === /patch-export-recognition-from-db ===

    # === device-point-name-xlsx ===
    def _decorate_device_point_names(self, categories: list[dict[str, Any]]) -> None:
        """按「设备点位ID」注入 devicePointName；未导入清单或无匹配时不注入。

        accuracy.json 自带 pointName 时以它为准，不再用设备配置清单覆盖。
        """
        mapping = self.device_point_map
        for category in categories:
            for item in category.get("images") or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("pointName") or "").strip():
                    item.pop("devicePointName", None)
                    continue
                code = str(item.get("pointCode") or "").strip()
                name = mapping.get(normalize_point_key(code)) if (code and mapping) else ""
                if name:
                    item["devicePointName"] = name
                else:
                    item.pop("devicePointName", None)
    # === /device-point-name-xlsx ===

    # === patch-checklist-device-point-name ===
    def _checklist_point_name(self, item: dict[str, Any]) -> str:
        """清单「点位名称」列。

        accuracy.json 的 pointName 非空时以它为准；为空则用导入时设备配置清单
        匹配到的「设备点位名称」（仅含 detail_*.zip 的包），最后才回退到
        pointCode → imageName。与标注页 pointDisplayName 同口径。
        """
        native = str(item.get("pointName") or "").strip()
        if native:
            return native
        if self.detail_zip is not None and self.device_point_map:
            code = str(item.get("pointCode") or "").strip()
            if code:
                name = str(self.device_point_map.get(normalize_point_key(code)) or "").strip()
                if name:
                    return name
        # 兜底：点位编码 → 图片名（去扩展名），与标注页 pointDisplayName 同口径
        code = str(item.get("pointCode") or "").strip()
        if code:
            return code
        image_name = str(item.get("imageName") or "").strip()
        if image_name:
            return Path(image_name).stem or image_name
        return native

    def point_name_probe(self) -> dict[str, int]:
        """统计点位名称可用性。

        total    —— 点位总数
        empty    —— accuracy.json pointName 为空的点位数
        mapped   —— 其中可用设备配置清单（设备点位ID→名称）补全的数量
        code     —— 其中无映射但可回退 pointCode 的数量
        filename —— 其中连 pointCode 都没有、只能回退图片名的数量
        missing  —— 连 pointCode / imageName 都没有、无法命名的极端数量
        """
        total = 0
        empty = 0
        mapped = 0
        code_fallback = 0
        name_fallback = 0
        missing = 0
        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:
            if not isinstance(stat, dict):
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                total += 1
                if str(item.get("pointName") or "").strip():
                    continue
                empty += 1
                code = str(item.get("pointCode") or "").strip()
                name = (
                    self.device_point_map.get(normalize_point_key(code))
                    if (code and self.device_point_map)
                    else ""
                )
                if str(name or "").strip():
                    mapped += 1
                elif code:
                    code_fallback += 1
                elif str(item.get("imageName") or "").strip():
                    name_fallback += 1
                else:
                    missing += 1
        return {
            "total": total,
            "empty": empty,
            "mapped": mapped,
            "code": code_fallback,
            "filename": name_fallback,
            "missing": missing,
        }

    def ensure_point_names(self) -> dict[str, Any]:
        """进入标注流程前的点位名称体检：只降级、不打断。

        历史实现遇到 pointName 为空且没有设备配置清单时直接抛错终止整个流程，
        实际现场经常拿不到配置清单，导致离线包完全无法使用。现在改为多级回退：
        accuracy.pointName → 设备配置清单（设备点位ID）→ pointCode → 图片名。
        只要还有任一级可用就继续进入标注页，并把缺失情况写进日志与页面提示。
        """
        report: dict[str, Any] = dict(self.point_name_probe())
        if report["total"] == 0:
            report.update({"level": "ok", "message": ""})
            self.point_name_report = dict(report)
            return report
        if report["empty"] == 0:
            report.update({"level": "ok", "message": ""})
            self.point_name_report = dict(report)
            return report

        if self.detail_zip is None:
            # 无 detail 的包本就不参与设备配置清单映射，能回退编码/文件名即可
            level = "unnamed" if report["missing"] and not (report["mapped"] + report["code"] + report["filename"]) else "degraded"
        elif report["mapped"] == 0 and report["code"] == 0 and report["filename"] == 0:
            level = "unnamed"
        else:
            level = "degraded"

        total = report["total"]
        empty = report["empty"]
        usable = report["mapped"] + report["code"] + report["filename"]
        if level == "unnamed":
            message = (
                f"该离线包有 {empty}/{total} 个点位在 accuracy.json 里 pointName 为空，"
                "且没有可匹配的「电力设备配置*.xlsx」，pointCode 与图片名也都缺失；"
                "相关点位将显示为「未命名点位」，建议补传设备配置清单或在源数据中补齐 pointName。"
            )
            logging.warning("点位名称缺失（已降级，不中断）: %s", message)
        else:
            parts = []
            if report["mapped"]:
                parts.append(f"{report['mapped']} 个用设备配置清单补全")
            if report["code"]:
                parts.append(f"{report['code']} 个回退点位编码")
            if report["filename"]:
                parts.append(f"{report['filename']} 个回退图片名")
            detail = "、".join(parts) or "无可用兜底"
            if report["mapped"] == 0:
                message = (
                    f"该离线包有 {empty}/{total} 个点位在 accuracy.json 里 pointName 为空，"
                    f"且未匹配到「电力设备配置*.xlsx」；已自动降级：{detail}，流程继续。"
                    "如需显示设备点位名称，可补传设备配置清单。"
                )
                logging.warning("点位名称缺失（已自动降级）: %s", message)
            else:
                message = (
                    f"点位名称：accuracy.json 有 {empty}/{total} 个 pointName 为空，已自动补全（{detail}）。"
                )
                logging.info(message)
        report.update({"level": level, "message": message})
        self.point_name_report = dict(report)
        if usable == 0 and empty:
            logging.warning("点位名称全部无法补全，标注页将显示占位名称，不影响标注与导出")
        return report
    # === /patch-checklist-device-point-name ===

    def _lookup_detail_record(
        self, algo_type: str, image_name: str
    ) -> dict[str, Any] | None:
        """优先用 records[\"<algoType>|<imageName>\"] 直接查；
        否则按 algo_type + image_url 的 basename 做规范化匹配。"""
        key = f"{algo_type}|{image_name}"
        direct = self.detail_records.get(key)
        if isinstance(direct, dict):
            return direct
        target_algo = str(algo_type or "").strip().lower()
        target_name = str(image_name or "").strip().lower()
        if not target_algo and not target_name:
            return None
        target_stem = Path(target_name).stem
        for value in self.detail_records.values():
            if not isinstance(value, dict):
                continue
            record_algo = str(value.get("algo_type") or "").strip().lower()
            record_name = Path(str(value.get("image_url") or "")).name.lower()
            if record_algo != target_algo:
                continue
            if record_name == target_name or Path(record_name).stem == target_stem:
                return value
        return None
    # === /patch-detail-iou ===

    # === patch-annotation-overlay ===
    def _overlay_targets(self) -> list[tuple[str, str]]:
        """accuracy.json 里所有 (algoType, imageName)，去重保序。"""
        targets: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        statistic = self.accuracy.get("data", {}).get("statistic")
        for stat in statistic or []:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            if not algo_type:
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                image_name = str(item.get("imageName") or "").strip()
                if not image_name:
                    continue
                key = (algo_type, image_name)
                if key in seen:
                    continue
                seen.add(key)
                targets.append(key)
        return targets

    def _warm_overlay_cache(self) -> None:
        """预渲染所有能查到 detail 记录的点位；完成后置 overlay_ready。"""
        targets = [
            (algo_type, image_name)
            for algo_type, image_name in self._overlay_targets()
            if self._lookup_detail_record(algo_type, image_name) is not None
        ]
        self.overlay_total = len(targets)
        self.overlay_done = 0
        logging.info("识别框预渲染开始: %d 张", self.overlay_total)
        # patch-overlay-warm-parallel: default 模式要放大底图，串行太慢，
        # PIL 的 resize/JPEG 编码会释放 GIL，多线程能明显压缩等待时间。
        workers = min(4, max(1, (os.cpu_count() or 1)))
        if workers <= 1 or len(targets) <= 1:
            for algo_type, image_name in targets:
                self.render_overlay(algo_type, image_name)
                self.overlay_done += 1
        else:
            from concurrent.futures import ThreadPoolExecutor

            def _warm_one(target: tuple[str, str]) -> None:
                self.render_overlay(target[0], target[1])
                with self.overlay_lock:
                    self.overlay_done += 1

            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(_warm_one, targets))
        self.overlay_ready = True
        logging.info("识别框预渲染完成: %d 张", self.overlay_total)

    def render_overlay(
        self,
        algo_type: str,
        image_name: str,
        plain: bool = False,
        mode: str | None = None,
    ) -> bytes | None:
        """按模式返回主图字节。

        mode=None 用 config 的 Annotation_Image_Mode；plain=True 等价 mode=plain。
        default 用 image_result 平台图放大后只画黄框；overlay 用 detail 原图画三层框。
        """
        active = _overlay_normalize_mode(
            mode if mode is not None else getattr(self, "image_mode", OVERLAY_MODE_DEFAULT)
        )
        if plain:
            active = "plain"
        # === patch-gray-problem-image ===
        # 黑白问题图不画任何识别框（省掉 opencv/PIL 绘框）
        if (algo_type, image_name) in getattr(self, "gray_problem_keys", ()):
            active = "plain"
        # === /patch-gray-problem-image ===
        zoom = float(getattr(self, "image_zoom", OVERLAY_ZOOM_DEFAULT) or 1.0)
        max_width = int(getattr(self, "image_max_width", OVERLAY_MAX_WIDTH_DEFAULT) or 0)
        key = f"{algo_type}/{image_name}|{active}|{zoom:.3f}|{max_width}"

        with self.overlay_lock:
            cached = self.overlay_cache.get(key)
        if cached is not None:
            return cached

        record = self._lookup_detail_record(algo_type, image_name)
        platform_image = self.image_tree / algo_type / image_name
        orig_image: Path | None = None
        if self.detail_root is not None:
            candidate = self.detail_root / "orig_images" / algo_type / image_name
            if candidate.is_file():
                orig_image = candidate

        # default/plain 用 image_result 的平台渲染图（OpenCV 已画好推理框），
        # overlay 用 detail 包内原图；缺哪个退回另一个，都不存在就返回 None。
        if active == "overlay":
            ordered = [orig_image, platform_image]
        else:
            ordered = [platform_image, orig_image]
        base = next((path for path in ordered if path is not None and path.is_file()), None)
        if base is None:
            return None

        scale = 1.0
        if active == "default":
            # 框坐标与 orig_images 同一坐标系：底图尺寸不一致时先归一到同一坐标系，
            # 再乘配置的放大倍数，最后按输出宽度上限收敛。
            if orig_image is not None and base != orig_image:
                base_width = _overlay_image_size(base)[0]
                ref_width = _overlay_image_size(orig_image)[0]
                ratio = (ref_width / base_width) if base_width else 1.0
                scale = zoom * ratio if ratio > 0 else zoom
            else:
                scale = zoom
            if max_width:
                base_width = _overlay_image_size(base)[0]
                if base_width and base_width * scale > max_width:
                    scale = max_width / base_width

        if active == "default":
            # 放大后的像素空间 / 标注坐标空间，前端用它换算标定点与框
            with self.overlay_lock:
                self.overlay_coord_scales[(algo_type, image_name)] = float(scale)

        payload = render_overlay_image(
            base,
            None if active == "plain" else record,
            algo_type,
            mode=active,
            scale=scale,
            max_width=max_width,
            # patch-overlay-label-font
            label_font_scale=self.label_font_scale,
            label_font_min=self.label_font_min,
            label_font_max=self.label_font_max,
        )
        with self.overlay_lock:
            self.overlay_cache[key] = payload
        return payload
    # === /patch-annotation-overlay ===

    # === patch-gray-problem-image ===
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
        include_list = _gray_problem_algo_list(config.get("include_algo_types"))
        exclude_list = _gray_problem_algo_list(config.get("exclude_algo_types"))
        if include_list:
            logging.info(
                "黑白问题图检测: 已启用（白名单 %s；其他类别全部放行，走原流程）",
                "、".join(include_list),
            )
            if exclude_list:
                logging.info("黑白问题图检测: 白名单内再排除 %s", "、".join(exclude_list))
        else:
            logging.info(
                "黑白问题图检测: 已启用（判定全部类别；放行 %s）",
                "、".join(exclude_list) or "无",
            )
        logging.info(
            "黑白问题图判定阈值: 灰度占比>=%.2f，有彩占比(chroma>=%.0f)<=%.3f，"
            "明显彩色占比(chroma>=%.0f)<=%.4f，成片彩色占比<=%.5f"
            "（严格模式：有成片彩色即按正常图处理）",
            float(config.get("gray_ratio") or 0.92),
            float(config.get("strong_chroma") or 40.0),
            float(config.get("max_strong_ratio") or 0.01),
            float(config.get("high_chroma") or 60.0),
            float(config.get("max_high_chroma_ratio") or 0.0005),
            float(config.get("max_solid_ratio", 0.00002)),
        )
        targets: list[tuple[str, str, Path]] = []
        seen: set[tuple[str, str]] = set()
        skipped_algos: dict[str, int] = {}
        for stat in self.accuracy.get("data", {}).get("statistic", []) or []:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            if not algo_type:
                continue
            if not gray_problem_algo_enabled(algo_type, config):
                # 配置里排除的类别：黑白图片也放行，全部交人工判定
                skipped_algos[algo_type] = len(stat.get("imagesData") or [])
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
        if skipped_algos:
            logging.info(
                "黑白问题图检测: 按配置放行类别 %s（共 %d 张，黑白也交人工判定）",
                "、".join(sorted(skipped_algos)),
                sum(skipped_algos.values()),
            )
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
        if self.gray_problem_keys:
            by_algo: dict[str, int] = {}
            for algo_name, _ in self.gray_problem_keys:
                by_algo[algo_name] = by_algo.get(algo_name, 0) + 1
            logging.info(
                "黑白问题图命中分布: %s",
                "、".join(f"{name}={count}" for name, count in sorted(by_algo.items())),
            )
        self.gray_problem_scanned = True

    def _apply_gray_problem_images(self) -> None:
        """黑白问题图：直接判为「问题图片」(auditStatus=3)，并整体排到该类别末尾。"""
        keys = getattr(self, "gray_problem_keys", None)
        # 放行类别先撤掉上一次自动判定的残留（快照恢复 / 之前未放行时跑的包）；
        # 白名单类别只要本轮检测跑过，也按最新阈值复核一遍，不命中的同样撤销。
        self._release_gray_problem_images(keys if getattr(self, "gray_problem_scanned", False) else None)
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
                    item["gray_problem_auto"] = True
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

    # === patch-gray-exclude-reset ===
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

    # === /patch-gray-problem-image ===

    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:
        path = self.infer_image_root / algo_type / image_name
        if path.is_file():
            return path
        return None

    # === patch: replace-image ===
    def replace_image(self, algo_type: str, image_name: str, payload: bytes) -> dict[str, Any]:
        with self.lock:
            algo_type = str(algo_type or "").strip()
            image_name = str(image_name or "").strip()
            if not algo_type or not image_name:
                raise ValueError("缺少点位类别或图片名")
            if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
                raise ValueError("点位类别或图片名不合法")
            matched = False
            for stat in self.accuracy.get("data", {}).get("statistic", []):
                if not isinstance(stat, dict):
                    continue
                if str(stat.get("algoType") or "").strip() != algo_type:
                    continue
                for item in stat.get("imagesData") or []:
                    if (
                        isinstance(item, dict)
                        and str(item.get("imageName") or "").strip() == image_name
                    ):
                        matched = True
                        break
                if matched:
                    break
            if not matched:
                raise ValueError("当前点位不存在")
            target = self.image_tree / algo_type / image_name
            from PIL import Image
            import io as _io

            try:
                with Image.open(_io.BytesIO(payload)) as image:
                    suffix = target.suffix.lower()
                    output = _io.BytesIO()
                    if suffix in (".jpg", ".jpeg"):
                        if image.mode != "RGB":
                            image = image.convert("RGB")
                        image.save(output, format="JPEG", quality=95, optimize=True)
                    elif suffix == ".png":
                        image.save(output, format="PNG")
                    elif suffix == ".webp":
                        image.save(output, format="WEBP")
                    elif suffix == ".bmp":
                        image.save(output, format="BMP")
                    else:
                        raise ValueError(f"不支持的目标图片扩展名：{suffix or '无'}")
                    image_bytes = output.getvalue()
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"图片转换失败：{exc}") from exc

            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.replace-tmp")
            temporary.write_bytes(image_bytes)
            os.replace(temporary, target)

            key = (algo_type, image_name)
            self.infer_results.pop(key, None)
            infer_path = self.infer_image_root / algo_type / image_name
            if infer_path.is_file():
                try:
                    infer_path.unlink()
                except OSError:
                    pass

            backup_key = f"{algo_type}/{image_name}"
            record = self.backup_records.get(backup_key)
            if record:
                backup_name = str(record.get("filename") or "")
                if backup_name:
                    backup_target = self.backup_dir / backup_name
                    try:
                        shutil.copy2(target, backup_target)
                    except OSError:
                        pass

            self._persist_state()
            return self.state()


    def _apply_auto_abnormal(self) -> None:
        if self.auto_offset_threshold <= 0:
            return
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData", []):
                if not isinstance(item, dict):
                    continue
                # === patch-abnormal-scope-only-problem ===
                # 三状态只属于「问题图片」(3)：不再给「错」(2) 自动补「偏移」
                if status_value(item.get("auditStatus")) != 3 or item.get("abnormal_type"):
                    continue
                # === /patch-abnormal-scope-only-problem ===
                record = self._lookup_detail_record(algo_type, str(item.get("imageName") or ""))
                if record:
                    iou, _, _ = _detail_iou_for_record(record, algo_type)
                    if iou < self.auto_offset_threshold:
                        item["abnormal_type"] = "偏移"

    # === patch-abnormal-scope-only-problem ===
    def _normalize_abnormal_scope(self) -> None:
        """清理历史状态里「错/对/未标注 + 偏移/模糊/遮掩」的脏组合。

        三状态（偏移/模糊/遮掩）只属于「问题图片」(auditStatus=3)；
        判定为错误的点位默认不属于三状态，重开会话时也一并清空。
        """
        cleared = 0
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            if not isinstance(stat, dict):
                continue
            for item in stat.get("imagesData", []):
                if not isinstance(item, dict):
                    continue
                if status_value(item.get("auditStatus")) == 3:
                    continue
                if item.pop("abnormal_type", None):
                    cleared += 1
        if cleared:
            logging.info("清理 %d 个「错误/未标注 + 三状态」的历史标注组合", cleared)
    # === /patch-abnormal-scope-only-problem ===

    def _apply_direct_execution(self) -> None:
        """在应用历史标注之前，强制将命中后门规则的 recognition 设为已确认状态。"""
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            if not isinstance(stat, dict):
                continue
            for item in stat.get("imagesData", []):
                if not isinstance(item, dict):
                    continue
                recognition = str(item.get("recognition") or "")
                if not recognition:
                    continue
                
                # 优先级：问题图片 > 错误
                if any(kw in recognition for kw in self.direct_problem_images):
                    item["auditStatus"] = 3
                elif any(kw in recognition for kw in self.direct_errors):
                    item["auditStatus"] = 2

    def _apply_review_sorting(self, preserve_position: bool = False) -> None:
        anchor: tuple[str, str] | None = None
        if preserve_position:
            try:
                statistics = self.accuracy["data"]["statistic"]
                stat = statistics[self.category_index]
                item = stat["imagesData"][self.image_index]
                anchor = (
                    str(stat.get("algoType") or ""),
                    str(item.get("imageName") or ""),
                )
            except (AttributeError, IndexError, KeyError, TypeError):
                anchor = None

        from rebuild_sources import (
            load_bool_config,
            load_keywords,
            sort_accuracy_by_config,
        )

        cluster_by_recognition = load_bool_config(
            self.config_path,
            "cluster_by_recognition",
            False,
        )
        sort_accuracy_by_config(
            self.accuracy,
            keywords=load_keywords(self.config_path),
            empty_recognition_last=load_bool_config(
                self.config_path,
                "empty_recognition_last",
                True,
            ),
            cluster_by_recognition=cluster_by_recognition,
            # === patch-cluster-mask-target-prefix ===
            # 含 detail_*.zip 的包：聚合键屏蔽「第N个目标:」和「{N.}」前缀，显示文本不变。
            cluster_key_resolver=(
                self._review_cluster_key
                if (cluster_by_recognition and self.detail_zip is not None and self.detail_records)
                else None
            ),
            # === /patch-cluster-mask-target-prefix ===
        )

        if anchor:
            statistics = self.accuracy.get("data", {}).get("statistic") or []
            for category_index, stat in enumerate(statistics):
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != anchor[0]:
                    continue
                for image_index, item in enumerate(stat.get("imagesData") or []):
                    if isinstance(item, dict) and str(item.get("imageName") or "") == anchor[1]:
                        self.category_index = category_index
                        self.image_index = image_index
                        self._clamp_position()
                        return
        self._clamp_position()

    def _build_state_path(self) -> Path:
        return self.state_dir / f"{self.session_key}.json"

    def _current_categories(self) -> list[dict[str, Any]]:
        return build_state(self.accuracy)

    def _clamp_position(self, categories: list[dict[str, Any]] | None = None) -> None:
        categories = categories if categories is not None else self._current_categories()
        if not categories:
            self.category_index = 0
            self.image_index = 0
            return
        self.category_index = max(0, min(self.category_index, len(categories) - 1))
        category = categories[self.category_index]
        images = category["images"]
        self.image_index = max(0, min(self.image_index, len(images) - 1))

    def _position_payload(self) -> dict[str, int]:
        return {"categoryIndex": self.category_index, "imageIndex": self.image_index}

    def _persist_state(self) -> None:
        if not self.review_snapshot_enabled:
            return
        payload = {
            "inputPackage": str(self.input_package.resolve()),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "categoryIndex": self.category_index,
            "imageIndex": self.image_index,
            "backedUpImages": sorted(self.backed_up_images),
            "backupRecords": self.backup_records,
            "accuracy": self.accuracy,
        }
        write_json(self.state_path, payload)

    def _restore_state(self) -> bool:
        if not self.review_snapshot_enabled or not self.state_path.is_file():
            self.backup_names = {
                path.name.lower()
                for path in self.backup_dir.glob("*")
                if path.is_file()
            }
            return False
        try:
            payload = load_json(self.state_path)
            if str(Path(payload.get("inputPackage") or "").resolve()) != str(self.input_package.resolve()):
                raise ValueError("input package mismatch")
            updated_at_value = str(payload.get("updated_at") or "").strip()
            if updated_at_value:
                try:
                    updated_at = datetime.fromisoformat(updated_at_value)
                except ValueError:
                    updated_at = None
                if updated_at is not None:
                    age = (datetime.now() - updated_at).total_seconds()
                    if age > STATE_TTL_SECONDS:
                        logging.info(
                            "m 模式快照已过期（%.0f 秒 > %d 秒），忽略并删除: %s",
                            age,
                            STATE_TTL_SECONDS,
                            self.state_path,
                        )
                        try:
                            self.state_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        self.backed_up_images = set()
                        self.backup_records = {}
                        self.backup_names = {
                            path.name.lower()
                            for path in self.backup_dir.glob("*")
                            if path.is_file()
                        }
                        return False
            accuracy = payload.get("accuracy")
            if not isinstance(accuracy, dict):
                raise ValueError("accuracy state missing")
            self.accuracy = accuracy
            self.category_index = int(payload.get("categoryIndex", 0))
            self.image_index = int(payload.get("imageIndex", 0))
            self.backed_up_images = {str(item) for item in payload.get("backedUpImages") or []}
            records = payload.get("backupRecords")
            self.backup_records = records if isinstance(records, dict) else {}
            self.backup_names = {
                path.name.lower()
                for path in self.backup_dir.glob("*")
                if path.is_file()
            }
            logging.info("m 模式恢复快照: %s", self.state_path)
            return True
        except Exception as exc:
            logging.warning("m 模式快照恢复失败，改用原始包: %s", exc)
            self.backed_up_images = set()
            self.backup_records = {}
            self.backup_names = {
                path.name.lower()
                for path in self.backup_dir.glob("*")
                if path.is_file()
            }
            return False

    def _backup_problem_image(self, algo_type: str, item: dict[str, Any]) -> str | None:
        image_name = str(item.get("imageName") or "").strip()
        if not image_name:
            return None
        key = f"{algo_type}/{image_name}"
        record = self.backup_records.get(key)
        if record:
            filename = str(record.get("filename") or "")
            if filename and (self.backup_dir / filename).is_file():
                return filename
        source_image = self.image_tree / algo_type / image_name
        missing = False
        if not source_image.is_file():
            missing = True
            logging.warning("问题图片源文件缺失，使用占位图: %s", source_image)
        backup_name = selected_filename_for_item(item, image_name)
        final_name = unique_filename(Path(backup_name).stem, Path(backup_name).suffix, self.backup_names)
        while (self.backup_dir / final_name).exists():
            final_name = unique_filename(Path(final_name).stem, Path(final_name).suffix, self.backup_names)
        target_path = self.backup_dir / final_name
        if missing:
            target_path.write_bytes(load_missing_image_bytes())
        else:
            if item.get("abnormal_type") == "偏移":
                record = self._lookup_detail_record(algo_type, image_name)
                pts = _detail_raw_points(record, algo_type) if record else None
                if pts:
                    import cv2
                    import numpy as np
                    from PIL import Image
                    img = None
                    try:
                        # 通过 PIL 读取解决 cv2.imread 不支持中文路径的问题
                        pil_img = Image.open(source_image).convert('RGB')
                        img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                    except Exception:
                        pass
                        
                    if img is not None:
                        polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
                        cv2.polylines(
                            img, [polygon], isClosed=True,
                            color=parse_box_bgr(getattr(self, "calib_box_color", DEFAULT_BOX_COLOR)),
                            thickness=int(getattr(self, "calib_box_thickness", 2) or 2),
                        )
                        # 通过 imencode + tofile 解决 cv2.imwrite 不支持中文路径的问题
                        is_success, im_buf_arr = cv2.imencode(target_path.suffix, img)
                        if is_success:
                            im_buf_arr.tofile(str(target_path))
                        else:
                            shutil.copy2(source_image, target_path)
                    else:
                        shutil.copy2(source_image, target_path)
                else:
                    shutil.copy2(source_image, target_path)
            else:
                shutil.copy2(source_image, target_path)
        self.backed_up_images.add(key)
        logging.info("m 模式备份问题图片: %s -> %s", source_image, target_path)
        return final_name

    def _ensure_problem_image_record(self, algo_type: str, item: dict[str, Any], audit_status: int) -> dict[str, str] | None:
        image_name = str(item.get("imageName") or "").strip()
        if not image_name:
            return None
        filename = self._backup_problem_image(algo_type, item)
        if not filename:
            return None
        key = f"{algo_type}/{image_name}"
        record = {
            "filename": filename,
            "pointName": str(item.get("pointName") or item.get("pointCode") or Path(filename).stem),
            "status": STATUS_NAMES.get(audit_status, str(audit_status)),
            "recognition": str(item.get("recognition") or ""),
        }
        self.backup_records[key] = record
        return record

    # === patch-detail-recognition-coverage ===
    def _log_detail_recognition_coverage(self) -> None:
        """启动时打印 detail 识别结果覆盖率，便于排查「清单/前端与 detail 对不上」。

        识别结果的正规来源是 detail.json 中 `类别|图片名` 块的 result_text；
        该块缺失（键名口径不同、detail 包没随包上传）时会回落到 accuracy.json 的
        recognition（detail 包通常只是占位值 ok），这里把回落点位显式列出来。
        """
        if not self.detail_records:
            return
        total = 0
        matched = 0
        fallback: list[str] = []
        statistics = self.accuracy.get("data", {}).get("statistic")
        if not isinstance(statistics, list):
            return
        for stat in statistics:
            if not isinstance(stat, dict):
                continue
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                total += 1
                image_name = str(item.get("imageName") or "").strip()
                record = self._lookup_detail_record(algo_type, image_name)
                text = ""
                if isinstance(record, dict):
                    text = str(record.get("result_text") or "").strip()
                if text:
                    matched += 1
                else:
                    fallback.append(f"{algo_type}|{image_name}")
        logging.info(
            "detail 识别结果覆盖: %d/%d 条使用 result_text，%d 条回落 accuracy.recognition",
            matched,
            total,
            len(fallback),
        )
        if fallback:
            logging.warning(
                "下列点位在 detail.json 中没有 result_text，将回落 accuracy.recognition（前 5 条）: %s",
                fallback[:5],
            )
    # === /patch-detail-recognition-coverage ===

    def _get_mode2_recognition(self, algo_type: str, image_name: str, default_recognition: str) -> str:
        record = self._lookup_detail_record(algo_type, image_name)
        if record:
            res_text = str(record.get("result_text") or "").strip()
            if res_text:
                return res_text
            items = record.get("result_items") or []
            if isinstance(items, list) and items:
                parts = []
                for item in items:
                    if not isinstance(item, dict): continue
                    label = str(item.get("label") or "").strip()
                    val = str(item.get("value") or "").strip()
                    if label and val:
                        parts.append(f"{label}:{val}")
                    elif val:
                        parts.append(val)
                if parts:
                    return ", ".join(parts)
        return default_recognition

    def _write_mode2_workbook(self) -> Path:
        try:
            from openpyxl import Workbook
            from openpyxl.drawing.image import Image as ExcelImage
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
            from PIL import Image as PILImage
            import cv2
            import numpy as np
        except ImportError as exc:
            raise RuntimeError("生成 mode2 清单需要 openpyxl, Pillow, opencv-python 和 numpy") from exc

        # mode2 清单的图片只作缩略图：默认走 mode2 子块（JPEG 极限压缩），只为压体积
        compress_cfg = checklist_compress_for_style(
            load_checklist_image_compress(self.config_path), "mode2"
        )

        workbook_path = nonconflicting_path(self.output_root / f"{dated_attachment_output_stem(self.input_package)}-清单.xlsx")
        wb = Workbook()

        # --- Sheet 1: 审核报告 ---
        sheet = wb.active
        sheet.title = "审核报告"
        sheet.sheet_view.showGridLines = False
        
        thin_black = Side(style="thin", color="000000")
        border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)
        centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
        wrapped = Alignment(horizontal="left", vertical="center", wrap_text=True)
        
        # 读取元数据
        data = self.accuracy.get("data", {})
        station_name = str(self.accuracy.get("stationName") or "变电站").strip()
        task_name = str(data.get("taskName") or "").strip()
        task_id = str(data.get("taskID") or "").strip()
        project_id = str(self.accuracy.get("projectSN") or "").strip()
        station_id = str(self.accuracy.get("stationSN") or "").strip()
        node = str(data.get("nodeName") or "jx").strip()
        run_time = str(self.archive_audit_time).strip()
        report_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        # 统计
        all_items = []
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData", []):
                if isinstance(item, dict):
                    all_items.append((algo_type, item))
        
        total_count = len(all_items)
        marked_count = sum(1 for _, i in all_items if status_value(i.get("auditStatus")) != 0)
        correct_count = sum(1 for _, i in all_items if status_value(i.get("auditStatus")) == 1)
        inacc_count = sum(1 for _, i in all_items if status_value(i.get("auditStatus")) == 2)
        problem_count = sum(1 for _, i in all_items if status_value(i.get("auditStatus")) == 3)
        algo_count = len(self.accuracy.get("data", {}).get("statistic", []))
        
        acc_rate = (correct_count / (correct_count + inacc_count) * 100) if (correct_count + inacc_count) > 0 else 0.0
        prob_rate = (problem_count / total_count * 100) if total_count > 0 else 0.0
        
        # 先给 A1:H7 所有单元格统一设置边框，防止合并后在 WPS 中发生边框溢出
        for r in range(1, 8):
            for c in range(1, 9):
                sheet.cell(r, c).border = border
                
        # 标题
        sheet.merge_cells("A1:H1")
        sheet["A1"] = f"{station_name} 站算法审核报告"
        sheet["A1"].font = Font(bold=True, size=18)
        sheet["A1"].alignment = centered
        sheet.row_dimensions[1].height = 40
        
        # 头部信息
        headers = [
            ("任务名称", task_name, "任务编号", task_id),
            ("站点名称", station_name, "所属节点", node),
            ("项目编号", project_id, "站点编号", station_id),
            ("执行时间", run_time, "报告生成时间", report_time)
        ]
        for r_idx, (h1, v1, h2, v2) in enumerate(headers, start=2):
            sheet.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=3)
            sheet.merge_cells(start_row=r_idx, start_column=5, end_row=r_idx, end_column=8)
            
            sheet.cell(r_idx, 1, h1).font = Font(bold=True)
            sheet.cell(r_idx, 2, v1)
            sheet.cell(r_idx, 4, h2).font = Font(bold=True)
            sheet.cell(r_idx, 5, v2)
            
        # 统计概况
        summary_text = (
            f"总任务数量 {total_count} 条，已审核 {marked_count} 条，准确 {correct_count} 条，"
            f"不准确 {inacc_count} 条，拍照问题 {problem_count} 条，准确率 {acc_rate:.1f}%，"
            f"拍照问题率 {prob_rate:.1f}%，覆盖算法 {algo_count} 种。"
        )
        sheet.merge_cells(start_row=6, start_column=2, end_row=6, end_column=8)
        sheet.cell(6, 1, "统计概况").font = Font(bold=True)
        sheet.cell(6, 2, summary_text)
        
        # 审核结论
        conclusion_text = f"发现不准确记录 {inacc_count} 条、拍照问题记录 {problem_count} 条，请安排复核。"
        sheet.merge_cells(start_row=7, start_column=2, end_row=7, end_column=8)
        sheet.cell(7, 1, "审核结论").font = Font(bold=True)
        sheet.cell(7, 2, conclusion_text)
        
        for r in range(2, 8):
            sheet.row_dimensions[r].height = 28
            for c in range(1, 9):
                sheet.cell(r, c).alignment = wrapped
                
        # 明细表头
        sheet.merge_cells("A9:H9")
        sheet["A9"] = f"记录明细（共 {total_count} 条）"
        sheet["A9"].font = Font(bold=True, size=14)
        sheet["A9"].alignment = centered
        sheet.row_dimensions[9].height = 30
        
        detail_headers = ["序号", "点位名称", "执行时间", "算法类型", "识别结果", "审核结论", "原图", "结果图"]
        for c, h in enumerate(detail_headers, 1):
            cell = sheet.cell(10, c, h)
            cell.font = Font(bold=True)
            cell.border = border
            cell.alignment = centered
            cell.fill = PatternFill("solid", fgColor="DDDDDD")
            
        # 列宽设置
        widths = {"A": 6, "B": 30, "C": 22, "D": 20, "E": 30, "F": 12, "G": 30, "H": 30}
        for k, v in widths.items():
            sheet.column_dimensions[k].width = v
            
        img_w, img_h = 200, 150
        
        # 明细数据
        r = 11
        temp_img_dir = self.temp_root / "mode2_imgs"
        temp_img_dir.mkdir(parents=True, exist_ok=True)
        def _compress_for_excel(src: Path, stem: str) -> Path:
            """按 checklist_image_compress 配置生成嵌图副本（PNG 无损 / JPEG 有损）。"""
            return checklist_embed_image_path(src, stem, compress_cfg, temp_img_dir)

        
        for seq, (algo_type, item) in enumerate(all_items, 1):
            image_name = str(item.get("imageName") or "").strip()
            point_name = str(item.get("pointName") or item.get("pointCode") or image_name)
            default_rec = str(item.get("recognition") or "").strip() or "无分析结果"
            rec_text = self._get_mode2_recognition(algo_type, image_name, default_rec)
            
            status = status_value(item.get("auditStatus"))
            status_str = {1: "准确", 2: "不准确", 3: "拍照问题"}.get(status, "未审核")
            
            sheet.cell(r, 1, seq).alignment = centered
            sheet.cell(r, 2, point_name).alignment = wrapped
            sheet.cell(r, 3, run_time).alignment = centered
            sheet.cell(r, 4, algo_type).alignment = wrapped
            sheet.cell(r, 5, rec_text).alignment = wrapped
            sheet.cell(r, 6, status_str).alignment = centered
            
            for c in range(1, 7):
                sheet.cell(r, c).border = border
                
            # 原图 (从 orig_images 画框)
            orig_path = None
            if getattr(self, "detail_root", None) and self.detail_root.is_dir():
                orig_src = self.detail_root / "orig_images" / algo_type / image_name
                if orig_src.is_file():
                    orig_path = temp_img_dir / f"orig_{seq}.jpg"
                    try:
                        pil_img = PILImage.open(orig_src).convert("RGB")
                        cv_img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                        rec = self._lookup_detail_record(algo_type, image_name)
                        pts = _detail_raw_points(rec, algo_type) if rec else None
                        if pts:
                            polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
                            box_bgr = parse_box_bgr(getattr(self, "mode2_box_color", DEFAULT_BOX_COLOR))
                            thickness = int(getattr(self, "mode2_box_thickness", 3) or 3)
                            cv2.polylines(cv_img, [polygon], isClosed=True, color=box_bgr, thickness=thickness)
                        cv2.imwrite(str(orig_path), cv_img)
                    except Exception:
                        orig_path = None
            
            if orig_path and orig_path.is_file():
                try:
                    comp_path = _compress_for_excel(orig_path, f"orig_{seq}")
                    img_obj = ExcelImage(comp_path)
                    img_obj.width = img_w
                    img_obj.height = img_h
                    sheet.add_image(img_obj, f"G{r}")
                except Exception:
                    pass
                    
            # 结果图 (从 image_tree 拿)
            res_src = self.image_tree / algo_type / image_name
            if res_src.is_file():
                try:
                    comp_path = _compress_for_excel(res_src, f"res_{seq}")
                    img_obj = ExcelImage(comp_path)
                    img_obj.width = img_w
                    img_obj.height = img_h
                    sheet.add_image(img_obj, f"H{r}")
                except Exception:
                    pass
                    
            sheet.cell(r, 7).border = border
            sheet.cell(r, 8).border = border
            sheet.row_dimensions[r].height = 120
            r += 1
            
        # --- Sheet 2: 算法准确率 ---
        sheet2 = wb.create_sheet("算法准确率")
        sheet2.sheet_view.showGridLines = False
        
        sheet2.merge_cells("A1:H1")
        # 标题带站点名：墨香光伏-算法准确率统计
        sheet2["A1"] = f"{station_name}-算法准确率统计"
        sheet2["A1"].font = Font(bold=True, size=16)
        sheet2["A1"].alignment = centered
        sheet2.row_dimensions[1].height = 40
        
        sheet2.merge_cells("A2:H2")
        sheet2["A2"] = "统计口径：准确率 = 准确 ÷（准确 + 不准确），拍照问题与未审核不计入分母；按准确率升序排列。"
        sheet2["A2"].alignment = Alignment(horizontal="left", vertical="center")
        
        algo_headers = ["序号", "算法类型", "记录总数", "准确", "不准确", "拍照问题", "未审核", "准确率"]
        for c, h in enumerate(algo_headers, 1):
            cell = sheet2.cell(3, c, h)
            cell.font = Font(bold=True)
            cell.border = border
            cell.alignment = centered
            cell.fill = PatternFill("solid", fgColor="DDDDDD")
            
        algo_widths = {"A": 8, "B": 30, "C": 12, "D": 10, "E": 10, "F": 12, "G": 10, "H": 12}
        for k, v in algo_widths.items():
            sheet2.column_dimensions[k].width = v
            
        # 汇总数据
        algo_stats = {}
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            at = str(stat.get("algoType") or "").strip()
            if not at: continue
            if at not in algo_stats:
                algo_stats[at] = {"total":0, "correct":0, "inacc":0, "prob":0, "unmark":0}
            for i in stat.get("imagesData", []):
                if not isinstance(i, dict): continue
                algo_stats[at]["total"] += 1
                s = status_value(i.get("auditStatus"))
                if s == 1: algo_stats[at]["correct"] += 1
                elif s == 2: algo_stats[at]["inacc"] += 1
                elif s == 3: algo_stats[at]["prob"] += 1
                else: algo_stats[at]["unmark"] += 1
                
        # 按准确率升序排序
        def calc_acc(at):
            st = algo_stats[at]
            denom = st["correct"] + st["inacc"]
            if denom == 0: return -1.0
            return st["correct"] / denom
            
        sorted_algos = sorted(algo_stats.keys(), key=calc_acc)
        
        r2 = 4
        sum_total = sum_correct = sum_inacc = sum_prob = sum_unmark = 0
        
        for seq, at in enumerate(sorted_algos, 1):
            st = algo_stats[at]
            denom = st["correct"] + st["inacc"]
            acc_str = f"{st['correct'] / denom * 100:.1f}%" if denom > 0 else "—"
            
            sheet2.cell(r2, 1, seq).alignment = centered
            # 算法类型：中文优先，无映射回退 algoType（与清单.xlsx 算法类别同源）
            sheet2.cell(r2, 2, self._algo_display_label(at)).alignment = wrapped
            sheet2.cell(r2, 3, st["total"]).alignment = centered
            sheet2.cell(r2, 4, st["correct"]).alignment = centered
            sheet2.cell(r2, 5, st["inacc"]).alignment = centered
            sheet2.cell(r2, 6, st["prob"]).alignment = centered
            sheet2.cell(r2, 7, st["unmark"]).alignment = centered
            sheet2.cell(r2, 8, acc_str).alignment = centered
            
            for c in range(1, 9):
                sheet2.cell(r2, c).border = border
                
            sum_total += st["total"]
            sum_correct += st["correct"]
            sum_inacc += st["inacc"]
            sum_prob += st["prob"]
            sum_unmark += st["unmark"]
            r2 += 1
            
        # 合计行
        sum_denom = sum_correct + sum_inacc
        sum_acc_str = f"{sum_correct / sum_denom * 100:.1f}%" if sum_denom > 0 else "—"
        
        sheet2.cell(r2, 1, "合计").alignment = centered
        sheet2.cell(r2, 2, "").alignment = centered
        sheet2.cell(r2, 3, sum_total).alignment = centered
        sheet2.cell(r2, 4, sum_correct).alignment = centered
        sheet2.cell(r2, 5, sum_inacc).alignment = centered
        sheet2.cell(r2, 6, sum_prob).alignment = centered
        sheet2.cell(r2, 7, sum_unmark).alignment = centered
        sheet2.cell(r2, 8, sum_acc_str).alignment = centered
        sheet2.cell(r2, 1).font = Font(bold=True)
        
        for c in range(1, 9):
            sheet2.cell(r2, c).border = border
            
        wb.save(workbook_path)
        return workbook_path

    def _write_problem_images_workbook(self) -> Path:
        try:
            from openpyxl import Workbook
            from openpyxl.drawing.image import Image as ExcelImage
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
            from openpyxl.worksheet.datavalidation import DataValidation
            from openpyxl.workbook.defined_name import DefinedName
            from PIL import Image as PILImage
        except ImportError as exc:
            raise RuntimeError("生成问题图片 xlsx 需要 openpyxl 和 Pillow") from exc

        # classic 样式同样按 config-x.yaml 的 checklist_image_compress 处理嵌入图片
        compress_cfg = load_checklist_image_compress(self.config_path)
        embed_temp_dir = self.temp_root / "checklist_imgs"

        workbook_path = nonconflicting_path(self.output_root / f"{dated_attachment_output_stem(self.input_package)}-清单.xlsx")
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "核算报告"
        thin_black = Side(style="thin", color="000000")
        cell_border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)
        image_column_border = Border(left=thin_black, right=thin_black, top=thin_black)
        title_fill = PatternFill("solid", fgColor="1F4E78")
        white_fill = PatternFill("solid", fgColor="FFFFFF")
        section_fill = PatternFill("solid", fgColor="F2F2F2")
        centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
        wrapped = Alignment(horizontal="left", vertical="center", wrap_text=True)
        responsible_validation = DataValidation(
            type="list",
            formula1=f'"{",".join(RESPONSIBLE_VALUES)}"',
            allow_blank=True,
        )
        sheet.add_data_validation(responsible_validation)
        solution_validation = None
        if self.solution_options:
            option_sheet = workbook.create_sheet(SOLUTION_OPTIONAL_SHEET_NAME)
            for option_row, option in enumerate(self.solution_options, 1):
                option_sheet.cell(option_row, 1, option)
            option_sheet.sheet_state = "hidden"
            option_range = f"'{option_sheet.title}'!$A$1:$A${len(self.solution_options)}"
            workbook.defined_names.add(
                DefinedName("solution_options", attr_text=option_range)
            )
            solution_validation = DataValidation(
                type="list",
                formula1="=solution_options",
                allow_blank=True,
            )
            sheet.add_data_validation(solution_validation)

        sheet.column_dimensions["A"].width = 8
        sheet.column_dimensions["B"].width = 40
        sheet.column_dimensions["C"].width = 24
        sheet.column_dimensions["D"].width = 16
        sheet.column_dimensions["E"].width = 16
        sheet.column_dimensions["F"].width = 30
        sheet.column_dimensions["G"].width = 28
        sheet.column_dimensions["H"].width = 43
        image_display_width = 320
        image_display_height = 180
        sheet.column_dimensions["I"].width = 43
        sheet.freeze_panes = None
        sheet.sheet_view.showGridLines = False
        header_row_height = 28.20

        statistics = self.accuracy.get("data", {}).get("statistic") or []
        data = self.accuracy.get("data", {})
        all_items = [
            item
            for stat in statistics
            for item in (stat.get("imagesData") or [])
            if isinstance(item, dict)
        ]
        total_count = len(all_items)
        online_count = sum(
            1 for item in all_items if "不在线" in str(item.get("recognition") or "")
        )
        failure_count = sum(
            1
            for item in all_items
            if any(keyword in str(item.get("recognition") or "") for keyword in ("失败", "为空"))
        )
        abnormal_point_count = sum(
            1
            for item in all_items
            if status_value(item.get("auditStatus")) not in (0, 1)
        )

        def percentage_text(count: int) -> str:
            return f"{count * 100 / total_count:.2f}%" if total_count else "0.00%"

        # === patch: point-accuracy-in-checklist ===
        # 点位准确率 = 算法正常数量 / 总点位
        # 算法正常 = 总点位 - 偏移/模糊/遮掩/失误/算法不准
        offset_count = 0
        blur_count = 0
        cover_count = 0
        mistake_count = 0
        inacc_stat_count = 0

        for item in all_items:
            status = status_value(item.get("auditStatus"))
            abn = str(item.get("abnormal_type") or "").strip()
            if status == 1:
                item.pop("abnormal_type", None)
            elif status in (2, 3):
                if status == 2:
                    inacc_stat_count += 1
                if abn == "偏移":
                    offset_count += 1
                elif abn == "模糊":
                    blur_count += 1
                elif abn == "遮掩":
                    cover_count += 1
                elif abn == "失误":
                    mistake_count += 1
                    
        normal_point_count = max(
            0,
            total_count - offset_count - blur_count - cover_count - mistake_count - inacc_stat_count,
        )
        valid_total = (
            normal_point_count + offset_count + blur_count + cover_count + mistake_count + inacc_stat_count
        )
        
        def pct(val):
            return f"{val * 100 / valid_total:.1f}%" if valid_total else "0.0%"
            
        s1 = pct(normal_point_count)
        s2 = pct(offset_count)
        s3 = pct(blur_count)
        s4 = pct(cover_count)
        s6 = pct(mistake_count)
        s5 = pct(inacc_stat_count)

        normal_accuracy_rate = (
            normal_point_count * 100 / total_count if total_count else 0.0
        )
        def format_report_date(value: Any) -> str:
            text = str(value or "").strip()
            if re.fullmatch(r"\d{8}", text):
                return f"{text[:4]}-{text[4:6]}-{text[6:]}"
            return text or "-"

        def format_report_time(value: Any) -> str:
            text = str(value or "").strip()
            if re.fullmatch(r"\d{14}", text):
                return (
                    f"{text[:4]}-{text[4:6]}-{text[6:8]} "
                    f"{text[8:10]}:{text[10:12]}:{text[12:]}"
                )
            return text or "-"

        station_name = str(self.accuracy.get("stationName") or "变电站").strip()
        task_name = str(data.get("taskName") or attachment_output_stem(self.input_package)).strip()
        algorithm_names = checklist_algorithm_names(self.accuracy, self.algo_type_labels)
        algorithm_summary = "、".join(algorithm_names) if algorithm_names else "无"
        task_summary = (
            f"{task_name}；共 {len(algorithm_names)} 个算法，分别为（{algorithm_summary}）"
        )
        report_date = format_report_date(data.get("statisticDate"))
        task_run_time = format_report_time(data.get("taskRunTime"))
        report_time = self.archive_audit_time

        sheet.merge_cells("A1:I1")
        sheet["A1"] = f"{station_name}·核算报告"
        sheet["A1"].font = Font(bold=True, color="FFFFFF", size=16)
        sheet["A1"].fill = title_fill
        sheet["A1"].alignment = centered
        sheet.row_dimensions[1].height = header_row_height

        def write_info_row(row: int, left_label: str, left_value: str, right_label: str = "", right_value: str = "") -> None:
            sheet.cell(row, 1, left_label)
            sheet.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
            sheet.cell(row, 2, left_value)
            sheet.cell(row, 4, right_label)
            sheet.merge_cells(start_row=row, start_column=5, end_row=row, end_column=9)
            sheet.cell(row, 5, right_value)
            for column in range(1, 10):
                cell = sheet.cell(row, column)
                cell.border = cell_border
                cell.alignment = wrapped if column in (2, 5) else centered
                if column in (1, 4):
                    cell.font = Font(bold=True, color="000000")
                if column == 1:
                    cell.fill = white_fill

        write_info_row(2, "变电站", station_name, "异常点位", str(abnormal_point_count))
        write_info_row(3, "巡视日期", report_date, "巡视任务", task_summary)
        write_info_row(
            4,
            "巡视设备在线率",
            f"包含“不在线”点位 {online_count} 个，占全部点位 {percentage_text(online_count)}",
            "巡视结果失败率",
            f"包含“失败/为空”点位 {failure_count} 个，占全部点位 {percentage_text(failure_count)}"
            f"，点位准确率 {normal_accuracy_rate:.2f}%",
        )
        write_info_row(5, "审核人", "-", "审核时间", report_time)
        write_info_row(6, "巡视开始时间", task_run_time, "巡视结束时间", report_time)

        inaccurate_rows: list[dict[str, Any]] = []
        problem_rows: list[dict[str, Any]] = []
        normal_rows: list[dict[str, Any]] = []
        for stat in statistics:
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                audit_status = status_value(item.get("auditStatus"))
                recognition = str(item.get("recognition") or "")
                display_recognition = recognition
                if self.detail_records:
                    # 兼容 detail_*.zip：识别结果列与 mode2“识别结果”列同一数据来源
                    display_recognition = self._get_mode2_recognition(
                        algo_type, str(item.get("imageName") or ""), recognition
                    )
                extra_match = self.extra_xlsx_recognition_enabled and any(
                    not recognition.strip() if keyword == "" else keyword in recognition
                    for keyword in self.extra_xlsx_recognition_keywords
                )
                is_failure = any(keyword in recognition for keyword in ("失败", "为空"))
                is_normal = self.show_algorithm_normal and audit_status == 1
                if audit_status == 1 and not self.show_algorithm_normal:
                    continue
                if audit_status != 3 and audit_status != 2 and not is_failure and not extra_match and not is_normal:
                    continue
                record: dict[str, Any] = {
                    "algoType": self.algo_type_labels.get(algo_type, algo_type),
                    "pointName": self._checklist_point_name(item),
                    "recognition": display_recognition.strip() or "无分析结果",
                    "auditStatus": audit_status,
                    "item": item,
                    "algoKey": algo_type,
                }
                if audit_status in (2, 3):
                    record = self._ensure_problem_image_record(algo_type, item, audit_status)
                    if not record:
                        continue
                    record = {
                        "algoType": self.algo_type_labels.get(algo_type, algo_type),
                        "pointName": self._checklist_point_name(item) or record["pointName"],
                        "recognition": display_recognition.strip() or "无分析结果",
                        "auditStatus": audit_status,
                        "imagePath": self.backup_dir / record["filename"],
                        "imageLabel": record["filename"],
                    }
                else:
                    image_name = str(item.get("imageName") or "").strip()
                    if not image_name:
                        continue
                    image_path = self.image_tree / algo_type / image_name
                    if not image_path.is_file():
                        logging.warning("清单跳过缺失图片: %s", image_path)
                        continue
                    record["imagePath"] = image_path
                    record["imageLabel"] = image_name

                abn = str(item.get("abnormal_type") or "")
                if abn:
                    record["situation"] = abn
                else:
                    record["situation"] = {
                        1: "算法正常",
                        2: "算法不准",
                        3: "问题图片",
                    }.get(audit_status, "未标注")
                    
                if abn == "偏移":
                    record["solution"] = "1.确定预置位标定是否正常（存在偏移） 2.确保标定无问题的前提下，预置位重新识别"
                elif abn == "模糊":
                    record["solution"] = "1.图片存在模糊等影响识别因素 2.轻度模糊可以尝试重新采集，解决稍微模糊时的识别准确率，但是最好直接解决模糊问题，避免偶发性无法捕获图像目标"
                elif abn == "遮掩":
                    record["solution"] = "1.遮掩或显示屏不显示又或黑白等图片内无识别对象性质问题，需要现场及时处理"
                elif abn == "失误":
                    record["solution"] = "1.现场存在人为操作失误（误动云台/预置位、碰动设备或柜门等） 2.核实并恢复设备与预置位原状态，规范现场操作后重新识别验证，必要时重新采集图片"
                else:
                    record["solution"] = resolve_solution(
                        self.solution_rules,
                        record["situation"],
                        record["recognition"],
                        # 兼容 detail_*.zip：错误/问题图片的 Result 用模糊匹配
                        fuzzy=bool(self.detail_records) and record["situation"] in ("算法不准", "问题图片"),
                    )
                record["responsible"] = resolve_responsible(
                    self.responsible_rules,
                    record["recognition"],
                )
                record["auditTime"] = self.archive_audit_time
                if audit_status == 3:
                    problem_rows.append(record)
                elif audit_status == 1:
                    normal_rows.append(record)
                else:
                    inaccurate_rows.append(record)

        # 嵌图临时文件的自增编号：write_section 会被多段复用，sequence 每段都从 1 起，
        # 直接用 sequence 会导致不同段落的临时图片互相覆盖。
        embed_seq = 0

        def write_section(row: int, title: str, rows: list[dict[str, Any]]) -> int:
            nonlocal embed_seq
            sheet.merge_cells(start_row=row, start_column=1, end_row=row + 1, end_column=9)
            title_cell = sheet.cell(row, 1, title)
            title_cell.font = Font(bold=True, color="FF0000", size=16)
            title_cell.fill = section_fill
            title_cell.alignment = centered
            sheet.row_dimensions[row + 1].height = 21
            row += 2
            headers = ["序号", "点位名称", "算法类型", "审算时间", "识别结果", "判断情况", "负责人", "解决方案", "图片"]
            for column, header in enumerate(headers, 1):
                cell = sheet.cell(row, column, header)
                cell.font = Font(bold=True, color="000000")
                cell.fill = white_fill
                cell.alignment = centered
                cell.border = image_column_border if column == 9 else cell_border
            row += 1
            first_data_row = row
            for sequence, record in enumerate(rows, 1):
                image_path = Path(record["imagePath"])
                current_algo_type = str(record["algoType"])
                sheet.cell(row, 1, sequence)
                sheet.cell(row, 2, record["pointName"])
                sheet.cell(row, 3, current_algo_type)
                sheet.cell(row, 4, record["auditTime"])
                sheet.cell(row, 5, record["recognition"])
                sheet.cell(row, 6, record["situation"])
                sheet.cell(row, 7, record["responsible"])
                sheet.cell(row, 8, record["solution"])
                sheet.cell(row, 9, record["imageLabel"])
                sheet.cell(row, 9).hyperlink = image_path.resolve().as_uri()
                sheet.cell(row, 9).style = "Hyperlink"
                sheet.row_dimensions[row].height = image_display_height * 0.75
                for column in range(1, 10):
                    cell = sheet.cell(row, column)
                    cell.alignment = centered if column in (1, 3, 4, 5, 6, 7, 8, 9) else wrapped
                    cell.border = image_column_border if column == 9 else cell_border
                    cell.fill = white_fill
                    if column == 1:
                        cell.font = Font(color="000000")
                try:
                    embed_seq += 1
                    embed_path = checklist_embed_image_path(
                        image_path, f"classic_{embed_seq}", compress_cfg, embed_temp_dir
                    )
                    with PILImage.open(embed_path) as source:
                        width, height = source.size
                    image = ExcelImage(embed_path)
                    scale = min(image_display_width / width, image_display_height / height)
                    image.width = int(width * scale)
                    image.height = int(height * scale)
                    if (
                        self.checklist_image_width_enabled
                        and image.width < CHECKLIST_IMAGE_MIN_WIDTH_PX
                    ):
                        scale = CHECKLIST_IMAGE_TARGET_WIDTH_PX / image.width
                        image.width = round(image.width * scale)
                        image.height = round(image.height * scale)
                        sheet.row_dimensions[row].height = max(
                            sheet.row_dimensions[row].height or 0,
                            image.height * 0.75,
                        )
                    sheet.add_image(image, f"I{row}")
                except (OSError, ValueError) as exc:
                    logging.warning("清单嵌入图片失败，保留图片链接: %s (%s)", image_path, exc)
                row += 1
            if row > first_data_row:
                responsible_validation.add(f"G{first_data_row}:G{row - 1}")
                if solution_validation is not None:
                    solution_validation.add(f"H{first_data_row}:H{row - 1}")
            return row

        problem_count = len(problem_rows)
        inaccurate_count = len(inaccurate_rows)
        
        stats_parts = [f"总点位{total_count}个"]
        pct_names = ["正常"]
        pct_values = [s1]
        if offset_count > 0:
            stats_parts.append(f"偏移点位{offset_count}个")
            pct_names.append("偏移")
            pct_values.append(s2)
        if blur_count > 0:
            stats_parts.append(f"模糊点位{blur_count}个")
            pct_names.append("模糊")
            pct_values.append(s3)
        if cover_count > 0:
            stats_parts.append(f"遮掩点位{cover_count}个")
            pct_names.append("遮掩")
            pct_values.append(s4)
        if mistake_count > 0:
            stats_parts.append(f"失误点位{mistake_count}个")
            pct_names.append("失误")
            pct_values.append(s6)
        if inacc_stat_count > 0:
            stats_parts.append(f"算法不准{inacc_stat_count}个")
            pct_names.append("不准")
            pct_values.append(s5)
            
        summary = ",".join(stats_parts) + ","
        summary += "{" + ":".join(pct_names) + "} {" + ":".join(pct_values) + "}。"
        if self.show_algorithm_diff_in_report:
            added_algos, missing_algos = self._compute_algorithm_diff()
            diff_lines = []
            if added_algos:
                diff_lines.append("本次新添加 算法：" + "、".join(added_algos))
            if missing_algos:
                diff_lines.append("未补充算法：" + "、".join(missing_algos))
            if diff_lines:
                summary = summary + "\n" + "\n".join(diff_lines)
        conclusion = (
            summarize_algorithm_counts(inaccurate_rows, "一、算法不准")
            + ";"
            + summarize_algorithm_counts(problem_rows, "二、问题图片")
            + ";三、解决方案涉及\"采集\"字样的点位如有需要请及时采集图片，用以优化更新模型、"
            "涉及现场调试还请及时处理或反馈无法处理缘由，一同推进算法优化进程。"
        )
        sheet.merge_cells("A7:A7")
        sheet.cell(7, 1, "核算报告")
        sheet.merge_cells("B7:I7")
        sheet.cell(7, 2, summary)
        sheet.merge_cells("A8:A8")
        sheet.cell(8, 1, "核算结论")
        sheet.merge_cells("B8:I8")
        sheet.cell(8, 2, conclusion)
        for row in (7, 8):
            for column in range(1, 10):
                cell = sheet.cell(row, column)
                cell.border = cell_border
                cell.alignment = wrapped if column == 2 else centered
                cell.fill = white_fill
                cell.font = Font(bold=(column == 1), color="000000")
        for row in range(1, 9):
            sheet.row_dimensions[row].height = header_row_height

        row_index = 9
        if inaccurate_rows:
            row_index = write_section(row_index, "算法不准", inaccurate_rows)
        if problem_rows:
            row_index = write_section(row_index, "问题图片", problem_rows)
        if normal_rows:
            write_section(row_index, "算法正常", normal_rows)

        # classic 样式：右侧追加“算法统计”子表（布局同 mode2 算法准确率，附 seaborn 图）
        self._write_algorithm_stats_sheet(workbook)

        workbook.save(workbook_path)
        logging.info(
            "m 模式生成核算报告清单: %s（算法不准=%s，问题图片=%s，算法正常=%s）",
            workbook_path,
            inaccurate_count,
            problem_count,
            len(normal_rows),
        )
        return workbook_path

    def _algo_display_label(self, algo_type: str) -> str:
        """算法类别的展示名：中文优先（config.yaml mapping_rules），无映射回退 algoType。

        与清单.xlsx「算法类别」列同源（同用 algo_type_labels），保证清单/图表口径一致。
        """
        # === patch-algo-cn-label ===
        algo_type = str(algo_type or "").strip()
        if not algo_type:
            return ""
        label = str(self.algo_type_labels.get(algo_type, "") or "").strip()
        return label or algo_type
        # === /patch-algo-cn-label ===

    def _write_algorithm_stats_sheet(self, workbook) -> None:
        """classic 清单追加“算法统计”子表。

        布局与 mode2 的“算法准确率”一致；并在合计行下方附加两张 seaborn 图：
        1) 堆叠直方图：x 轴为算法类别（默认按记录总数从左到右递增），
           图例位于图内右上方，状态色自下而上由淡到鲜艳，可 3D 化；
        2) 饼图：展示合计行各状态（准确/不准确/偏移/模糊/遮掩/失误/未定义）占比，
           可伪 3D 化；内部百分比与外部状态名按梯度螺旋逐级错开半径，避免相互遮盖。
        两张图都弱化“准确/正常”（浅色、标签转灰），异常状态保持鲜艳；
        堆叠直方图的图例自上而下与堆叠次序一致（正常状态排在图例最下方）。
        显示细节由 checklist_chart 配置控制（可隐藏轴标签/标题等）。
        """
        # 汇总各算法状态：
        # 偏移/模糊/遮掩/失误 的点位自动从 不准确/问题图片 中排除；
        # 问题图片（无偏移/模糊/遮掩/失误）与未审核一并归入 未定义。
        algo_stats: dict[str, dict[str, int]] = {}
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            at = str(stat.get("algoType") or "").strip()
            if not at:
                continue
            if at not in algo_stats:
                algo_stats[at] = {
                    "total": 0, "correct": 0, "inacc": 0,
                    "offset": 0, "blur": 0, "cover": 0, "mistake": 0, "undefined": 0,
                }
            for i in stat.get("imagesData", []):
                if not isinstance(i, dict):
                    continue
                algo_stats[at]["total"] += 1
                status = status_value(i.get("auditStatus"))
                abn = str(i.get("abnormal_type") or "").strip()
                if status == 1:
                    algo_stats[at]["correct"] += 1
                elif abn == "偏移":
                    algo_stats[at]["offset"] += 1
                elif abn == "模糊":
                    algo_stats[at]["blur"] += 1
                elif abn == "遮掩":
                    algo_stats[at]["cover"] += 1
                elif abn == "失误":
                    algo_stats[at]["mistake"] += 1
                elif status == 2:
                    algo_stats[at]["inacc"] += 1
                else:
                    # 未审核(0) 与 问题图片(3，无偏移/模糊/遮掩/失误) 归入未定义
                    algo_stats[at]["undefined"] += 1
        if not algo_stats:
            return

        def calc_acc(at: str) -> float:
            st = algo_stats[at]
            denom = st["correct"] + st["inacc"]
            if denom == 0:
                return -1.0
            return st["correct"] / denom

        sorted_algos = sorted(algo_stats.keys(), key=calc_acc)

        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        thin_black = Side(style="thin", color="000000")
        border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)
        centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
        wrapped = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # === patch-algo-cn-label ===
        # 算法类别统一走「中文名优先、无映射回退 algoType」，与清单.xlsx 的算法类别同源
        station_label = str(
            self.accuracy.get("stationName")
            or self.accuracy.get("data", {}).get("stationName")
            or ""
        ).strip() or "变电站"

        # === /patch-algo-cn-label ===
        sheet = workbook.create_sheet("算法统计", 1)
        sheet.sheet_view.showGridLines = False
        sheet.merge_cells("A1:K1")
        # 标题带站点名：墨香光伏-算法准确率统计
        sheet["A1"] = f"{station_label}-算法准确率统计"
        sheet["A1"].font = Font(bold=True, size=16)
        sheet["A1"].alignment = centered
        sheet.row_dimensions[1].height = 40
        sheet.merge_cells("A2:K2")
        sheet["A2"] = "统计口径：准确率 = 准确 ÷（准确 + 不准确）；偏移/模糊/遮掩/失误/未定义不计入分母；按准确率升序排列。"
        sheet["A2"].alignment = Alignment(horizontal="left", vertical="center")
        algo_headers = ["序号", "算法类型", "记录总数", "准确", "不准确", "偏移", "模糊", "遮掩", "失误", "未定义", "准确率"]
        for c, h in enumerate(algo_headers, 1):
            cell = sheet.cell(3, c, h)
            cell.font = Font(bold=True)
            cell.border = border
            cell.alignment = centered
            cell.fill = PatternFill("solid", fgColor="DDDDDD")
        algo_widths = {"A": 8, "B": 30, "C": 12, "D": 10, "E": 10, "F": 10, "G": 10, "H": 10, "I": 10, "J": 12, "K": 12}
        for k, v in algo_widths.items():
            sheet.column_dimensions[k].width = v

        r2 = 4
        sum_total = sum_correct = sum_inacc = sum_offset = sum_blur = sum_cover = 0
        sum_mistake = sum_undefined = 0
        for seq, at in enumerate(sorted_algos, 1):
            st = algo_stats[at]
            denom = st["correct"] + st["inacc"]
            acc_str = f"{st['correct'] / denom * 100:.1f}%" if denom > 0 else "—"
            sheet.cell(r2, 1, seq).alignment = centered
            sheet.cell(r2, 2, self._algo_display_label(at)).alignment = wrapped
            sheet.cell(r2, 3, st["total"]).alignment = centered
            sheet.cell(r2, 4, st["correct"]).alignment = centered
            sheet.cell(r2, 5, st["inacc"]).alignment = centered
            sheet.cell(r2, 6, st["offset"]).alignment = centered
            sheet.cell(r2, 7, st["blur"]).alignment = centered
            sheet.cell(r2, 8, st["cover"]).alignment = centered
            sheet.cell(r2, 9, st["mistake"]).alignment = centered
            sheet.cell(r2, 10, st["undefined"]).alignment = centered
            sheet.cell(r2, 11, acc_str).alignment = centered
            for c in range(1, 12):
                sheet.cell(r2, c).border = border
            sum_total += st["total"]
            sum_correct += st["correct"]
            sum_inacc += st["inacc"]
            sum_offset += st["offset"]
            sum_blur += st["blur"]
            sum_cover += st["cover"]
            sum_mistake += st["mistake"]
            sum_undefined += st["undefined"]
            r2 += 1

        sum_denom = sum_correct + sum_inacc
        sum_acc_str = f"{sum_correct / sum_denom * 100:.1f}%" if sum_denom > 0 else "—"
        sheet.cell(r2, 1, "合计").alignment = centered
        sheet.cell(r2, 2, "").alignment = centered
        sheet.cell(r2, 3, sum_total).alignment = centered
        sheet.cell(r2, 4, sum_correct).alignment = centered
        sheet.cell(r2, 5, sum_inacc).alignment = centered
        sheet.cell(r2, 6, sum_offset).alignment = centered
        sheet.cell(r2, 7, sum_blur).alignment = centered
        sheet.cell(r2, 8, sum_cover).alignment = centered
        sheet.cell(r2, 9, sum_mistake).alignment = centered
        sheet.cell(r2, 10, sum_undefined).alignment = centered
        sheet.cell(r2, 11, sum_acc_str).alignment = centered
        sheet.cell(r2, 1).font = Font(bold=True)
        for c in range(1, 12):
            sheet.cell(r2, c).border = border

        # ---- seaborn 图表 ----
        try:
            import numpy as np
            import matplotlib

            try:
                matplotlib.use("Agg")
            except Exception:
                pass
            import matplotlib.pyplot as plt

            try:
                import seaborn as sns
            except Exception:
                sns = None

            from openpyxl.drawing.image import Image as ExcelImage
        except Exception as exc:
            logging.warning("classic 算法统计图表依赖缺失，已跳过图表: %s", exc)
            return

        # 中文字体（Windows 常用 CJK 字体优先），避免算法类别/图例乱码
        try:
            matplotlib.rcParams["font.sans-serif"] = [
                "Microsoft YaHei", "SimHei", "SimSun", "Noto Sans CJK SC", "DejaVu Sans",
            ]
            matplotlib.rcParams["axes.unicode_minus"] = False
        except Exception:
            pass

        # 图表显示参数（checklist_chart 配置，缺失时用内置默认）
        chart_cfg = load_checklist_chart(self.config_path)
        show_labels = bool(chart_cfg.get("show_labels", False))
        show_title = bool(chart_cfg.get("show_title", False))
        legend_position = str(chart_cfg.get("legend_position", "inside_top_right")).strip().lower()
        sort_x_by = str(chart_cfg.get("sort_x_by", "count")).strip().lower()
        color_gradient = bool(chart_cfg.get("color_gradient", True))
        legend_sort_by_count = bool(chart_cfg.get("legend_sort_by_count", True))
        bar_3d = bool(chart_cfg.get("bar_3d", True))
        pie_3d = bool(chart_cfg.get("pie_3d", True))
        bar_figsize = tuple(chart_cfg.get("bar_figsize", (11.0, 6.5)))
        pie_figsize = tuple(chart_cfg.get("pie_figsize", (8.5, 6.5)))
        pie_labels_fontsize = int(chart_cfg.get("pie_labels_fontsize", 13))
        pie_labels_colored = bool(chart_cfg.get("pie_labels_colored", True))
        bar_width = float(chart_cfg.get("bar_width", 0.6))
        bar_gap = float(chart_cfg.get("bar_gap", 0.0))
        bar_edge_width = float(chart_cfg.get("bar_edge_width", 0.8))
        bar_edge_color = str(chart_cfg.get("bar_edge_color", "black")).strip()
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_edge_color):
            bar_edge_color = "#" + bar_edge_color
        try:
            matplotlib.colors.to_rgba(bar_edge_color)
        except (ValueError, TypeError):
            # 颜色写错时不至于让两张图一起失败，回退黑边
            bar_edge_color = "black"
        bar_inner_edge = bool(chart_cfg.get("bar_inner_edge", True))
        bar_background = str(chart_cfg.get("bar_background", "panel")).strip().lower()
        if bar_background not in ("none", "panel"):
            bar_background = "panel"
        bar_bg_color = str(chart_cfg.get("bar_background_color", "#EAEAF2")).strip() or "#EAEAF2"
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_bg_color):
            bar_bg_color = "#" + bar_bg_color
        bar_grid_color = str(chart_cfg.get("bar_grid_color", "#FFFFFF")).strip() or "#FFFFFF"
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_grid_color):
            bar_grid_color = "#" + bar_grid_color
        try:
            matplotlib.colors.to_rgba(bar_bg_color)
        except (ValueError, TypeError):
            bar_bg_color = "#EAEAF2"
        try:
            matplotlib.colors.to_rgba(bar_grid_color)
        except (ValueError, TypeError):
            bar_grid_color = "#FFFFFF"
        pie_edge_color = str(chart_cfg.get("pie_edge_color", "black")).strip()
        if re.fullmatch(r"[0-9A-Fa-f]{6}", pie_edge_color):
            pie_edge_color = "#" + pie_edge_color
        try:
            matplotlib.colors.to_rgba(pie_edge_color)
        except (ValueError, TypeError):
            pie_edge_color = "black"
        pie_edge_width = float(chart_cfg.get("pie_edge_width", 1.0))

        status_keys = [
            ("correct", "准确"),
            ("inacc", "不准确"),
            ("offset", "偏移"),
            ("blur", "模糊"),
            ("cover", "遮掩"),
            ("mistake", "失误"),
            ("undefined", "未定义"),
        ]

        def _lighten(hex_color: str, factor: float) -> str:
            """把颜色向白色方向提亮；factor=0 保持原色，factor=1 变白。"""
            from matplotlib.colors import to_hex, to_rgb
            r, g, b = to_rgb(hex_color)
            f = max(0.0, min(1.0, float(factor)))
            return to_hex((r + (1 - r) * f, g + (1 - g) * f, b + (1 - b) * f))

        def _contrast_color(hex_color: str) -> str:
            """按底色明度返回反色文字色：深底用白字，浅底用深灰字。"""
            from matplotlib.colors import to_rgb
            r, g, b = to_rgb(hex_color)
            return "#333333" if 0.299 * r + 0.587 * g + 0.114 * b >= 0.5 else "#FFFFFF"

        def _readable(hex_color: str, target: float = 0.45) -> str:
            """把颜色压到可读明度，用于饼图旁的状态名（浅色也不至于看不见）。"""
            from matplotlib.colors import hsv_to_rgb, rgb_to_hsv, to_hex, to_rgb
            r, g, b = to_rgb(hex_color)
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            hue, sat, val = rgb_to_hsv((r, g, b))
            if lum > target:
                val = max(0.05, val * target / max(lum, 1e-6))
            # 浅色压暗后容易变成灰块，饱和度过低时补一点，保留状态色相
            return to_hex(hsv_to_rgb((hue, max(sat, 0.30), val)))

        # 状态配色：checklist_chart.status_colors 按序覆盖（准确/不准确/偏移/模糊/遮掩/失误/未定义），
        # 未配置的状态沿用内置配色，部分覆盖、非法颜色都不会影响出图
        overrides: dict[int, str] = {}
        for idx, raw in enumerate(chart_cfg.get("status_colors") or ()):
            if idx >= len(status_keys):
                break
            item = str(raw).strip()
            candidate = "#" + item if re.fullmatch(r"[0-9A-Fa-f]{6}", item) else item
            try:
                matplotlib.colors.to_rgba(candidate)
            except (ValueError, TypeError):
                logging.warning("checklist_chart.status_colors 第 %d 项颜色非法，已忽略: %s", idx + 1, item)
                continue
            overrides[idx] = candidate

        # deep 基色（seaborn 优先，缺失时用等价的 deep 十六进制色）
        if sns is not None:
            base_colors = [matplotlib.colors.to_hex(c) for c in sns.color_palette("deep", len(status_keys))]
        else:
            base_colors = ["#4C72B0", "#DD8452", "#55A868", "#C44E52", "#8172B3", "#937860", "#DA8BC3", "#8C8C8C", "#CCB974", "#64B5CD"]
        # 模糊/遮掩/失误/未定义 常以窄条并排：深红—浅紫—深青—深棕交替明暗，相邻层色差更明显
        base_colors[3:7] = ["#C0392B", "#B39DDB", "#00796B", "#5D4037"]
        # 颜色渐变：状态自下而上由淡到鲜艳（准确淡，越往上的偏移/遮掩越鲜艳）
        if color_gradient:
            n = len(status_keys)
            palette = [
                _lighten(base_colors[i], (n - 1 - i) / max(1, n - 1) * 0.18)
                for i in range(n)
            ]
        else:
            palette = list(base_colors)
        # 弱化“正常/准确”：该状态通常占绝大多数，颜色压到背景层，其余状态保持鲜艳优先被看到
        palette[0] = _lighten(base_colors[0], 0.80)
        # 配置显式指定的颜色按原样生效（在渐变与弱化之后覆盖，所见即配置）
        for idx, color in overrides.items():
            palette[idx] = color
        colors = dict(zip([label for _, label in status_keys], palette))
        # 饼图直接在扇区旁标注文字，浅色不可读：所有状态名统一压到可读明度
        pie_label_colors = {label: _readable(c) for label, c in colors.items()}

        # 堆叠图 X 轴算法顺序：count=按记录总数从左到右递增 / accuracy=按准确率升序
        if sort_x_by == "accuracy":
            chart_algos = list(sorted_algos)
        else:
            chart_algos = sorted(algo_stats.keys(), key=lambda a: (algo_stats[a]["total"], a))

        # === patch-algo-cn-label ===
        # X 轴类别：有中文映射用中文，无映射回退 algoType（与清单.xlsx 算法类别同源）
        chart_labels = [self._algo_display_label(a) for a in chart_algos]
        latin_tick_fontsize = float(chart_cfg.get("bar_xtick_fontsize", 9) or 9)
        cjk_tick_fontsize = float(chart_cfg.get("bar_cjk_xtick_fontsize", 8) or 8)
        _cjk_re = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")

        def _apply_xtick_sizes(axis) -> None:
            """中文类别字号略小一些，视觉宽度与英文类别相当，避免相邻标签压字。"""
            for tick, label in zip(axis.get_xticklabels(), chart_labels):
                tick.set_fontsize(
                    cjk_tick_fontsize if _cjk_re.search(str(label)) else latin_tick_fontsize
                )
        # === /patch-algo-cn-label ===

        def _legend_handles():
            from matplotlib.patches import Patch
            # 图例自上而下的顺序与堆叠次序一致：堆顶状态在最上，正常状态在最下
            entries = [(label, colors[label]) for _, label in reversed(status_keys)]
            if legend_sort_by_count:
                totals = {
                    label: sum(algo_stats[a][key] for a in algo_stats)
                    for key, label in status_keys
                }
                entries = sorted(entries, key=lambda e: totals[e[0]])
            return [
                Patch(
                    facecolor=c, edgecolor=bar_edge_color,
                    linewidth=max(0.4, bar_edge_width * 0.5), label=l,
                )
                for l, c in entries
            ]

        chart_dir = self.temp_root / "classic_stats_charts"
        chart_dir.mkdir(parents=True, exist_ok=True)

        try:
            # 1) 堆叠直方图：x=算法类别，y=各算法状态个数（可 3D / 2D）
            bar_path = chart_dir / "stats_stacked_bar.png"
            drawn = False
            if bar_3d:
                try:
                    from mpl_toolkits.mplot3d import Axes3D  # noqa: F401
                    fig = plt.figure(figsize=bar_figsize, dpi=100)
                    fig.patch.set_facecolor("white")
                    ax = fig.add_subplot(111, projection="3d")
                    if bar_background == "panel":
                        # 3D 面板沿用浅灰底色，与 2D 的 panel 背景保持一致
                        ax.set_facecolor(bar_bg_color)
                        for _axis in (ax.xaxis, ax.yaxis, ax.zaxis):
                            _axis.set_pane_color(matplotlib.colors.to_rgba(bar_bg_color))
                            _axis.pane.set_edgecolor(bar_grid_color)
                    xpos = np.arange(len(chart_algos))
                    bottoms = np.zeros(len(chart_algos))
                    for key, label in status_keys:
                        values = np.array([algo_stats[a][key] for a in chart_algos])
                        ax.bar3d(
                            xpos, np.zeros(len(chart_algos)), bottoms,
                            bar_width, bar_width, values,
                            color=colors[label], shade=True, alpha=0.95,
                            edgecolor=bar_edge_color,
                            linewidth=bar_edge_width,
                        )
                        bottoms += values
                    ax.set_xticks(xpos)
                    ax.set_xticklabels(chart_labels, rotation=30, ha="right", fontsize=9)
                    _apply_xtick_sizes(ax)
                    ax.set_yticks([])
                    ax.set_yticklabels([])
                    if show_labels:
                        ax.set_xlabel("算法类别")
                        ax.set_zlabel("算法状态个数")
                    if show_title:
                        ax.set_title("各算法状态个数统计（堆叠直方图）", fontsize=13)
                    if legend_position != "none":
                        if legend_position == "inside_top_left":
                            ax.legend(
                                handles=_legend_handles(),
                                loc="upper left",
                                bbox_to_anchor=(0.0, 1.0),
                                frameon=True,
                                fontsize=9,
                            )
                        elif legend_position == "inside_top_right":
                            ax.legend(
                                handles=_legend_handles(),
                                loc="upper right",
                                bbox_to_anchor=(1.0, 1.0),
                                frameon=True,
                                fontsize=9,
                            )
                        else:
                            ax.legend(
                                handles=_legend_handles(),
                                loc="upper left",
                                bbox_to_anchor=(1.02, 1),
                                frameon=True,
                                fontsize=9,
                            )
                    # 3D 轴不适用 tight_layout，手动留白
                    fig.subplots_adjust(left=0.02, right=0.98, top=0.98, bottom=0.10)
                    fig.savefig(bar_path, bbox_inches="tight", facecolor="white")
                    plt.close(fig)
                    drawn = True
                except Exception:
                    plt.close("all")
            if not drawn:
                # 2D 堆叠直方图（回退或 bar_3d=false）
                fig, ax = plt.subplots(figsize=bar_figsize, dpi=100)
                fig.patch.set_facecolor("white")
                bottoms = np.zeros(len(chart_algos))
                # 用数值位置画柱：中文标签可能重名（同一中文对应多个 algoType），不能直接当类别用
                bar_x = np.arange(len(chart_algos))
                boundaries = []
                for key, label in status_keys:
                    values = np.array([algo_stats[a][key] for a in chart_algos])
                    ax.bar(
                        bar_x, values, bottom=bottoms, label=label,
                        color=colors[label], width=bar_width,
                        edgecolor="none", linewidth=0.0,
                    )
                    bottoms += values
                    boundaries.append(bottoms.copy())
                # 柱子外边界：整根柱一个矩形描边，线宽不随堆叠层数叠加
                if boundaries and bar_edge_width > 0:
                    from matplotlib.patches import Rectangle
                    for xi, total in enumerate(boundaries[-1]):
                        if total <= 0:
                            continue
                        ax.add_patch(Rectangle(
                            (xi - bar_width / 2, 0), bar_width, total,
                            fill=False, edgecolor=bar_edge_color,
                            linewidth=bar_edge_width, zorder=5,
                        ))
                # 堆叠层之间留缝（bar_gap>0 时生效，仅 2D；缝用背景色，与背景融为一体）
                if bar_gap > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors=bar_bg_color if bar_background == "panel" else "white",
                                linewidth=bar_gap, zorder=3,
                            )
                # 不同颜色之间的内部隔断：与外边界同色同宽（bar_inner_edge=false 可关闭，留缝时以缝代替）
                elif bar_inner_edge and bar_edge_width > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors=bar_edge_color, linewidth=bar_edge_width, zorder=5,
                            )
                if show_labels:
                    ax.set_xlabel("算法类别")
                    ax.set_ylabel("算法状态个数")
                if show_title:
                    ax.set_title("各算法状态个数统计（堆叠直方图）", fontsize=13)
                if legend_position != "none":
                    if legend_position == "inside_top_left":
                        ax.legend(handles=_legend_handles(), loc="upper left", bbox_to_anchor=(0.0, 1.0), frameon=True, fontsize=9)
                    elif legend_position == "inside_top_right":
                        ax.legend(handles=_legend_handles(), loc="upper right", bbox_to_anchor=(1.0, 1.0), frameon=True, fontsize=9)
                    else:
                        ax.legend(handles=_legend_handles(), loc="upper left", bbox_to_anchor=(1.02, 1), frameon=True, fontsize=9)
                # 背景：panel=浅灰面板+白色网格（类 seaborn），none=纯白+虚线网格
                ax.set_axisbelow(True)
                if bar_background == "panel":
                    ax.set_facecolor(bar_bg_color)
                    ax.grid(True, axis="both", color=bar_grid_color, linewidth=1.1)
                    ax.tick_params(axis="both", length=0)
                    for spine in ax.spines.values():
                        spine.set_visible(False)
                else:
                    ax.grid(axis="y", linestyle="--", alpha=0.5)
                ax.set_xticks(bar_x)
                ax.set_xticklabels(chart_labels, rotation=30, ha="right")
                _apply_xtick_sizes(ax)
                fig.tight_layout()
                fig.savefig(bar_path, bbox_inches="tight", facecolor="white")
                plt.close(fig)

            # 2) 饼图：合计行各状态占比（伪 3D 甜甜圈）
            total_values = [
                sum_correct, sum_inacc, sum_offset, sum_blur, sum_cover, sum_mistake, sum_undefined
            ]
            pie_labels = [label for _, label in status_keys]
            pie_items = [
                (label, value, colors[label])
                for label, value in zip(pie_labels, total_values)
                if value > 0
            ]
            fig2, ax2 = plt.subplots(figsize=pie_figsize, dpi=100)
            fig2.patch.set_facecolor("white")
            wedge_width = 0.32 if pie_3d else 1.0
            explode = ([0.03] * len(pie_items)) if pie_3d else None
            wedges, _ = ax2.pie(
                [v for _, v, _ in pie_items],
                colors=[c for _, _, c in pie_items],
                startangle=90,
                counterclock=False,
                shadow=pie_3d,
                explode=explode,
                wedgeprops=dict(width=wedge_width, edgecolor=pie_edge_color, linewidth=pie_edge_width),
            )
            # 文字手动排布：窄扇区密集时按“梯度螺旋”逐级外推半径，避免相互遮盖
            total_sum = sum(v for _, v, _ in pie_items) or 1
            inner_base, inner_step = (0.80, 0.12) if pie_3d else (0.58, 0.12)
            outer_base, outer_step = 1.04, 0.10
            dense_deg = 16.0
            inner_min_deg = 18.0
            rank = 0
            prev_theta = None
            if wedges:
                prev_theta = np.deg2rad((wedges[-1].theta1 + wedges[-1].theta2) / 2.0)
            for (label, value, color), wedge in zip(pie_items, wedges):
                theta = np.deg2rad((wedge.theta1 + wedge.theta2) / 2.0)
                if prev_theta is not None:
                    delta = abs(((theta - prev_theta + np.pi) % (2 * np.pi)) - np.pi)
                    rank = rank + 1 if np.rad2deg(delta) < dense_deg else 0
                prev_theta = theta
                cos_t, sin_t = float(np.cos(theta)), float(np.sin(theta))
                pct_text = f"{value / total_sum * 100:.1f}%"
                # 扇区够宽才在内部标百分比：按底色反色（深底白字、浅底深字）
                if abs(wedge.theta2 - wedge.theta1) >= inner_min_deg:
                    inner_r = inner_base + inner_step * rank
                    ax2.text(
                        cos_t * inner_r, sin_t * inner_r, pct_text,
                        ha="center", va="center",
                        fontsize=max(9, pie_labels_fontsize - 2),
                        color="#5F5F5F" if label == "准确" else _contrast_color(color),
                        weight="normal" if label == "准确" else "bold",
                    )
                    outer_text = label
                else:
                    # 窄扇区放不下内部文字，百分比并入外部名称，避免压到相邻扇区
                    outer_text = f"{label} {pct_text}"
                # 外部状态名：与百分比共用同一螺旋，同步错级
                outer_r = outer_base + outer_step * rank
                ax2.text(
                    cos_t * outer_r, sin_t * outer_r, outer_text,
                    ha="left" if cos_t >= 0 else "right", va="center",
                    fontsize=pie_labels_fontsize,
                    color=pie_label_colors[label] if pie_labels_colored else "#333333",
                )
            if show_title:
                ax2.set_title("合计状态分布（饼图）", fontsize=13)
            ax2.axis("equal")
            fig2.tight_layout()
            pie_path = chart_dir / "stats_pie.png"
            fig2.savefig(pie_path, bbox_inches="tight", facecolor="white")
            plt.close(fig2)

            # 合计行下方放置两张图
            chart_row = r2 + 2
            bar_img = ExcelImage(bar_path)
            bar_img.width = 520
            bar_img.height = 330
            sheet.add_image(bar_img, f"A{chart_row}")
            pie_img = ExcelImage(pie_path)
            pie_img.width = 400
            pie_img.height = 310
            sheet.add_image(pie_img, f"F{chart_row}")
        except Exception as exc:
            logging.warning("classic 算法统计图表生成失败: %s", exc)

    def _compute_algorithm_diff(self) -> tuple[list[str], list[str]]:
        """对比 accuracy.json 的 algoType 与 result-2.xlsx 的算法小类。

        返回 (新增, 未补充)：
          新增   = 清单有、result-2 无；格式 "中文名[algoType]" 或 "[algoType]"。
          未补充 = result-2 有、清单无；格式 "中文名[algoType]" 或 "[中文名]"。
        失败时返回空列表，不抛异常，避免影响导出。
        """
        try:
            station_name = str(
                self.accuracy.get("stationName")
                or self.accuracy.get("data", {}).get("stationName")
                or ""
            )
            # 逐个候选文件找「该站点确实有算法明细」的 result-2.xlsx：
            # 配置路径失效时仍能从周报上传/产出目录里找到可用基线，而不是直接跳过对比。
            resolved = resolve_result2_xlsx(self.config_path, station_name)
            if resolved is None:
                logging.info(
                    "算法差异：未找到含站点 %s 算法明细的 result-2.xlsx，跳过对比",
                    station_name or "(空)",
                )
                return [], []
            result2_path, result2_names = resolved
            aliases = load_result2_algorithm_aliases(self.config_path)
        except Exception as exc:
            logging.warning("算法差异对比准备失败：%s", exc)
            return [], []

        def normalize(name: str) -> str:
            return normalize_algorithm_name(name)

        def normalize_result2(name: str) -> str:
            normalized = normalize(name)
            for target, matches in aliases.items():
                candidate_set = {normalize(target)}
                candidate_set.update(normalize(value) for value in matches)
                if normalized in candidate_set:
                    return normalize(target)
            return normalized

        checklist_ids: list[str] = []
        seen_ids: set[str] = set()
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            algo_type = str(stat.get("algoType") or "").strip()
            if algo_type and algo_type not in seen_ids:
                seen_ids.add(algo_type)
                checklist_ids.append(algo_type)

        algo_type_labels = self.algo_type_labels or {}
        reverse_labels: dict[str, str] = {}
        for algo_id, label in algo_type_labels.items():
            normalized_label = normalize(label)
            if normalized_label and normalized_label not in reverse_labels:
                reverse_labels[normalized_label] = algo_id

        result2_normalized_set = {normalize_result2(name) for name in result2_names}

        checklist_normalized_set: set[str] = set()
        checklist_display: dict[str, str] = {}
        for algo_id in checklist_ids:
            display = str(algo_type_labels.get(algo_id, algo_id)).strip() or algo_id
            checklist_display[algo_id] = display
            checklist_normalized_set.add(normalize_result2(display))

        added: list[str] = []
        for algo_id in checklist_ids:
            display = checklist_display[algo_id]
            if normalize_result2(display) in result2_normalized_set:
                continue
            if display == algo_id:
                added.append(f"[{algo_id}]")
            else:
                added.append(f"{display}[{algo_id}]")

        missing: list[str] = []
        for name in result2_names:
            normalized = normalize_result2(name)
            if normalized in checklist_normalized_set:
                continue
            reverse_id = reverse_labels.get(normalized, "")
            if reverse_id:
                missing.append(f"{name}[{reverse_id}]")
            else:
                missing.append(f"[{name}]")
        return added, missing

    def _compare_result2_algorithm_names(self) -> tuple[list[str], list[str]] | None:
        station_name = str(
            self.accuracy.get("stationName")
            or self.accuracy.get("data", {}).get("stationName")
            or ""
        )
        resolved = resolve_result2_xlsx(self.config_path, station_name)
        if resolved is None:
            return None
        _result2_path, result2_algorithms = resolved
        aliases = load_result2_algorithm_aliases(self.config_path)
        return compare_checklist_and_result2_algorithms(
            checklist_algorithm_records(self.accuracy, self.algo_type_labels),
            result2_algorithms,
            aliases,
        )

    def _write_newkeywords_report(
        self,
        report_path: Path | None = None,
        ensure_exists: bool = False,
    ) -> Path | None:
        report_path = report_path or nonconflicting_path(
            self.output_root / f"{dated_attachment_output_stem(self.input_package)}-清单.txt"
        )
        statistics = self.accuracy.get("data", {}).get("statistic") or []
        lines: list[str] = []
        checklist_points = checklist_table_point_names(report_path.with_suffix(".xlsx"))
        if checklist_points:
            lines.append(f"类型 => {CHECKLIST_TABLE_REPORT_TITLE}")
            lines.extend(checklist_points)
            lines.append("")

        for keyword in self.newkeywords:
            title = '""' if keyword == "" else keyword
            seen: set[str] = set()
            matches: list[str] = []
            for stat in statistics:
                images = stat.get("imagesData") or []
                if not isinstance(images, list):
                    continue
                for item in images:
                    if not isinstance(item, dict):
                        continue
                    recognition = str(item.get("recognition") or "")
                    matched = not recognition.strip() if keyword == "" else keyword in recognition
                    if not matched:
                        continue
                    point_name = str(item.get("pointName") or item.get("pointCode") or item.get("imageName") or "").strip()
                    if point_name and point_name not in seen:
                        matches.append(point_name)
                        seen.add(point_name)
            if matches:
                lines.append(f"类型 => {title}")
                lines.extend(matches)
                lines.append("")

        algorithm_differences = self._compare_result2_algorithm_names()
        if algorithm_differences is not None:
            result2_only, checklist_only = algorithm_differences
            if lines and lines[-1]:
                lines.append("")
            lines.append("本次核算中autoedge未被覆盖的算法有{")
            lines.extend(result2_only)
            lines.append("}")
            lines.append("")
            lines.append("本次核算中autoedge应该新增的算法有{")
            lines.extend(checklist_only)
            lines.append("}")

        if not lines:
            if ensure_exists:
                report_path.write_text("", encoding="utf-8")
                logging.info("生成空清单文本: %s", report_path)
                return report_path
            logging.info("清单文本无命中内容，不生成报告")
            return None

        report_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        logging.info("生成清单文本报告: %s", report_path)
        return report_path

    def _next_position(self, category_index: int, image_index: int, categories: list[dict[str, Any]] | None = None) -> tuple[int, int]:
        categories = categories if categories is not None else self._current_categories()
        if not categories:
            return 0, 0
        next_category = category_index
        next_image = image_index + 1
        if next_image >= len(categories[category_index]["images"]):
            next_category += 1
            while next_category < len(categories) and not categories[next_category]["images"]:
                next_category += 1
            if next_category >= len(categories):
                next_category = len(categories) - 1
                next_image = len(categories[next_category]["images"]) - 1
            else:
                next_image = 0
        return next_category, next_image

    def _set_position(self, category_index: int, image_index: int) -> None:
        self.category_index = category_index
        self.image_index = image_index
        self._clamp_position()

    # === patch-overlay-image-mode-coord ===
    def _decorate_coord_scale(self, categories: list[dict[str, Any]]) -> None:
        """给每个点位补 imageCoordScale（显示像素 / 标定坐标像素）。

        default 模式底图被放大过，前端画标定点、取点、自动聚焦都要按这个比例换算；
        其余模式为 1，保持原有行为。
        """
        scales = getattr(self, "overlay_coord_scales", None) or {}
        for category in categories:
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("imageName") or "")
                item["imageCoordScale"] = float(scales.get((algo_type, name), 1.0) or 1.0)
    # === /patch-overlay-image-mode-coord ===

    def state(self) -> dict[str, Any]:
        with self.lock:
            categories = self._current_categories()
            self._clamp_position(categories)
            self._decorate_inference(categories)
            self._decorate_detail_iou(categories)
            self._decorate_detail_recognition(categories)
            self._decorate_device_point_names(categories)
            self._decorate_coord_scale(categories)
            return {
                "package": self.input_package.name,
                "categories": categories,
                "metadata": dict(self.metadata),
                "allMarked": all_marked(self.accuracy),
                "currentCategoryIndex": self.category_index,
                "currentImageIndex": self.image_index,
                "recognitionRedKeywords": self.recognition_red_keywords,
            "recognitionEditShowChars": self.recognition_edit_show_chars,
                "pointNameRedKeywords": self.point_name_red_keywords,
                "pointNameEndOpen": self.point_name_end_open,
                "pointNameEndCharacters": self.point_name_end_characters,
                "pointNameEndCharacterColor": self.point_name_end_character_color,
                "defaultWrongKeywords": self.default_wrong_keywords,
                "defaultProblemKeywords": self.default_problem_keywords,
                "defaultZoom": self.default_zoom,
                "autoClickTimesMs": self.auto_click_times_ms,
                "showAutoClick": self.show_auto_click,
                "showMarkAllCorrect": self.show_mark_all_correct,
                "showMarkSameRecognition": self.show_mark_same_recognition,
                "exitAfterExport": self.exit_after_export,
                # no 时不弹「[WARN:存在异常点位]」提示、不做 3s 冷却，点击即导出
                "exportConfirmAbnormal": self.export_confirm_abnormal,
                "webHotkeys": self.web_hotkeys,
                "refPanelWidth": self.ref_panel_width,
                # patch-overlay-calib-conflict: overlay 包一律从「原图+三框」起步，
                # 否则 config 的 Draw_a_calibration_box_in_OpenCV=true 会让主图走
                # calib_image，画面上只剩平台红框 + 蓝标定，看不到小识别框。
                "drawCalibByDefault": self.draw_calib_by_default and self.detail_zip is None,
                "abnormalHotkey": self.abnormal_hotkey,
                # === patch-abnormal-type-hotkeys ===
                # 偏移/模糊/遮掩/失误 与「清空状态」的快捷键（authority.yaml 可配，默认 z/x/c/v 与空格）
                "abnormalHotkeys": {
                    "offset": self.abnormal_hotkey_offset,
                    "blur": self.abnormal_hotkey_blur,
                    "occlusion": self.abnormal_hotkey_occlusion,
                    "mistake": self.abnormal_hotkey_mistake,
                    "clear": self.clear_status_hotkey,
                },
                # === /patch-abnormal-type-hotkeys ===
                # === device-point-name-xlsx ===
                # 仅含 detail_*.zip 的包启用“点位编码/图片名”回退显示，其余包保持原样。
                "detailPointNameFallback": self.detail_zip is not None,
                "deviceConfig": dict(self.device_config_info) if self.device_config_info else None,
                # 点位名称体检结果：missing/degraded 时页面提示，但流程照常继续
                "pointNameReport": dict(self.point_name_report) if self.point_name_report else None,
                # === /device-point-name-xlsx ===
                # 无 detail_*.zip（即不含 orig_images）的原初压缩包：右侧不显示 map@50 与标定入口
                "detailAvailable": bool(self.detail_records),
                "detailRawAvailable": bool(
                    self.detail_root is not None
                    and (self.detail_root / "orig_images").is_dir()
                ),
                # === patch-annotation-overlay ===
                # 含 detail_*.zip 的包：识别框渲染未完成前，前端禁止进入标注操作
                "overlayEnabled": self.detail_zip is not None,
                "overlayReady": bool(self.overlay_ready),
                "overlayDone": int(self.overlay_done),
                "overlayTotal": int(self.overlay_total),
                # === patch-overlay-image-mode ===
                # default=平台渲染图放大+黄框；overlay=原图+三层框；plain=无框
                "imageMode": self.image_mode,
                "imageZoom": float(self.image_zoom),
                # === /patch-overlay-image-mode ===
                # === /patch-annotation-overlay ===
            }

    def navigate(self, category_index: int, image_index: int) -> dict[str, Any]:
        with self.lock:
            categories = self._current_categories()
            if not categories:
                raise ValueError("accuracy.json 中没有可浏览的类别")
            self._set_position(category_index, image_index)
            self._persist_state()
            return self.state()

    def mark(self, algo_type: str, index: int, audit_status: int, advance: bool = True) -> dict[str, Any]:
        with self.lock:
            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            if audit_status not in (0, 1, 2, 3):
                raise ValueError(f"auditStatus 无效: {audit_status}")

            matched_algo_type: str | None = None
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or index < 0 or index >= len(images):
                    raise IndexError(f"点位索引无效: {algo_type}/{index}")
                images[index]["auditStatus"] = audit_status
                # === patch-abnormal-scope-only-problem ===
                # 「错」(2)/「对」(1)/未标注 与三状态互斥：判定为错误即自动清空偏移/模糊/遮掩
                if audit_status != 3:
                    images[index].pop("abnormal_type", None)
                # === /patch-abnormal-scope-only-problem ===
                calculate_statistics(stat)
                matched_algo_type = algo_type
                if audit_status in (2, 3):
                    self._ensure_problem_image_record(algo_type, images[index], audit_status)
                else:
                    image_name = str(images[index].get("imageName") or "").strip()
                    if image_name:
                        self.backup_records.pop(f"{algo_type}/{image_name}", None)
                break
            if matched_algo_type is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")
            categories_state = self._current_categories()
            matched_index = next(
                (i for i, category in enumerate(categories_state) if category["algoType"] == matched_algo_type),
                0,
            )
            if advance:
                self._set_position(*self._next_position(matched_index, index, categories_state))
            else:
                self._set_position(matched_index, index)
            self._persist_state()
            return self.state()

    def mark_category_correct(self, algo_type: str) -> dict[str, Any]:
        with self.lock:
            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")

            matched_algo_type: str | None = None
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list):
                    raise ValueError(f"imagesData 不是数组: {algo_type}")
                for item in images:
                    if isinstance(item, dict):
                        item["auditStatus"] = 1
                        item.pop("abnormal_type", None)
                calculate_statistics(stat)
                matched_algo_type = algo_type
                break
            if matched_algo_type is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")
            categories_state = self._current_categories()
            matched_index = next(
                (i for i, category in enumerate(categories_state) if category["algoType"] == matched_algo_type),
                0,
            )
            next_category = matched_index + 1
            if next_category < len(categories_state):
                self._set_position(next_category, 0)
            else:
                self._set_position(matched_index, 0)
            self._persist_state()
            return self.state()

    def mark_same_recognition(self, algo_type: str, recognition: str, audit_status: int) -> dict[str, Any]:
        with self.lock:
            if audit_status not in (1, 2, 3):
                raise ValueError(f"auditStatus 无效: {audit_status}")
            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")

            matched_algo_type: str | None = None
            marked = 0
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list):
                    raise ValueError(f"imagesData 不是数组: {algo_type}")
                for item in images:
                    if not isinstance(item, dict):
                        continue
                    if status_value(item.get("auditStatus")) != 0:
                        continue
                    if str(item.get("recognition") or "") != recognition:
                        continue
                    item["auditStatus"] = audit_status
                    # === patch-abnormal-scope-only-problem ===
                    # 三状态只属于「问题图片」(3)，批量标记为错误时同步清空原因
                    if audit_status != 3:
                        item.pop("abnormal_type", None)
                    # === /patch-abnormal-scope-only-problem ===
                    marked += 1
                    if audit_status in (2, 3):
                        self._ensure_problem_image_record(algo_type, item, audit_status)
                    else:
                        image_name = str(item.get("imageName") or "").strip()
                        if image_name:
                            self.backup_records.pop(f"{algo_type}/{image_name}", None)
                calculate_statistics(stat)
                matched_algo_type = algo_type
                break
            if matched_algo_type is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")
            if marked == 0:
                raise ValueError("当前识别结果类别没有未确认点位")
            categories_state = self._current_categories()
            matched_index = next(
                (i for i, category in enumerate(categories_state) if category["algoType"] == matched_algo_type),
                0,
            )
            self._set_position(matched_index, self.image_index)
            self._persist_state()
            return self.state()

    def search_by_point_name(self, keyword: str) -> dict[str, Any]:
        """按点位搜索，返回跳转后的 state。

        规范化关键词（去空白、tab、全角空格、零宽字符）。
        优先级：pointName > devicePointName > pointCode > imageName。
        同优先级内，从左到右找第一个命中的项。
        """
        with self.lock:
            keyword = _normalize_search_key(keyword)
            if not keyword:
                raise ValueError("搜索关键词不能为空（已去除空白、tab 等字符）")
            categories = self._current_categories()
            if not categories:
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            # === device-point-name-xlsx ===
            # 设备配置清单导入后，按设备点位名称也能搜到。
            self._decorate_device_point_names(categories)
            # === /device-point-name-xlsx ===
            kw_lower = keyword.lower()
            # 各字段分别记录首次命中
            hit_device_name: tuple[int, int, str] | None = None
            hit_point_name: tuple[int, int, str] | None = None
            hit_point_code: tuple[int, int, str] | None = None
            hit_image_name: tuple[int, int, str] | None = None
            for stat_index, category in enumerate(categories):
                images = category.get("images") or []
                for image_index, item in enumerate(images):
                    if not isinstance(item, dict):
                        continue
                    if hit_device_name is None:
                        device_name = str(item.get("devicePointName") or "").strip()
                        if device_name and kw_lower in _normalize_search_key(device_name).lower():
                            hit_device_name = (stat_index, image_index, device_name)
                    if hit_point_name is None:
                        name = str(item.get("pointName") or "").strip()
                        if name and kw_lower in _normalize_search_key(name).lower():
                            hit_point_name = (stat_index, image_index, name)
                    if hit_point_code is None:
                        code = str(item.get("pointCode") or "").strip()
                        if code and kw_lower in _normalize_search_key(code).lower():
                            hit_point_code = (stat_index, image_index, code)
                    if hit_image_name is None:
                        image_name = str(item.get("imageName") or "").strip()
                        if image_name and kw_lower in _normalize_search_key(image_name).lower():
                            hit_image_name = (stat_index, image_index, image_name)
                # 提前退出：全部命中
                if hit_device_name and hit_point_name and hit_point_code and hit_image_name:
                    break
            hit = hit_point_name or hit_device_name or hit_point_code or hit_image_name
            if hit is None:
                raise ValueError(
                    f"未找到点位名称/编码/图片名包含 {keyword!r} 的记录"
                )
            stat_index, image_index, matched_text = hit
            self._set_position(stat_index, image_index)
            self._persist_state()
            result = self.state()
            result["matchedPointName"] = matched_text
            result["matchedCategoryIndex"] = stat_index
            result["matchedImageIndex"] = image_index
            return result


    def update_recognition(self, algo_type: str, index: int, new_recognition: str) -> dict[str, Any]:
        with self.lock:
            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or index < 0 or index >= len(images):
                    raise IndexError(f"点位索引无效: {algo_type}/{index}")
                images[index]["recognition"] = new_recognition
                break
            self._persist_state()
            return self.state()

    def mark_abnormal(
        self,
        algo_type: str,
        index: int,
        abnormal_type: str,
        advance: bool = False,
        audit_status: int | None = None,
    ) -> dict[str, Any]:
        """绑定异常原因；audit_status 非空时同时改写标注状态（点击三种原因=判定为问题图片）。"""
        with self.lock:
            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            if audit_status is not None and audit_status not in (0, 1, 2, 3):
                raise ValueError(f"auditStatus 无效: {audit_status}")
            matched = False
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or index < 0 or index >= len(images):
                    raise IndexError(f"点位索引无效: {algo_type}/{index}")
                item = images[index]
                abnormal_type = str(abnormal_type or "").strip()
                target_status = audit_status
                if target_status is None:
                    target_status = status_value(item.get("auditStatus"))
                # === patch-abnormal-scope-only-problem ===
                # 三状态（偏移/模糊/遮掩）只属于「问题图片」(3)：显式判定为「错」(2) 时不再绑定原因
                if abnormal_type and target_status == 2:
                    abnormal_type = ""
                # === /patch-abnormal-scope-only-problem ===
                if abnormal_type:
                    item["abnormal_type"] = abnormal_type
                else:
                    item.pop("abnormal_type", None)

                if audit_status is not None:
                    # 点击「偏移/模糊/遮掩」直接判定为问题图片（或调用方指定的状态）；
                    # 显式判定「错」(2) 时原因已在上方清空，状态仍按调用方落库
                    item["auditStatus"] = target_status
                if target_status == 3 and abnormal_type:
                    self._ensure_problem_image_record(algo_type, item, target_status)
                calculate_statistics(stat)
                matched = True
                break
            if not matched:
                raise KeyError(f"不存在的 algoType: {algo_type}")

            if advance:
                categories_state = self._current_categories()
                matched_index = next(
                    (i for i, category in enumerate(categories_state) if category["algoType"] == algo_type),
                    0,
                )
                self._set_position(*self._next_position(matched_index, index, categories_state))

            self._persist_state()
            return self.state()

    def infer_image(self, algo_type: str, image_name: str, helpers: Any = None, calibration: Any = None) -> dict[str, Any]:
        with self.lock:
            src = self.image_tree / algo_type / image_name
            if not src.is_file():
                raise ValueError("原图片不存在")
            
            trueno_dir = self.config_path.parent.parent / "trueno3_src-master-0.0.10"
            if not trueno_dir.is_dir():
                trueno_dir = Path(__file__).resolve().parent.parent.parent / "model" / "trueno3_src-master-0.0.10"
            bridge_script = trueno_dir / "portal_bridge.py"
            if not bridge_script.is_file():
                raise ValueError("未找到 trueno3 的 portal_bridge.py")

            import subprocess, sys
            
            temp_dir = self.temp_root / "infer_output" / algo_type
            temp_dir.mkdir(parents=True, exist_ok=True)
            temp_img = temp_dir / image_name
            temp_res = temp_dir / f"{Path(image_name).stem}_result.json"
            
            trueno_python = trueno_dir / "venv" / "bin" / "python"
            if not trueno_python.is_file():
                trueno_python = trueno_dir / "venv" / "Scripts" / "python.exe"
            python_bin = str(trueno_python if trueno_python.is_file() else Path(sys.executable))
            cmd = [
                python_bin, str(bridge_script),
                "--image", str(src),
                "--ability", algo_type,
                "--mode", "auto",
                "--inference-mode", self.trueno_inference_mode,
                "--output", str(temp_img),
                "--result", str(temp_res)
            ]
            if helpers:
                cmd.extend(["--helpers", json.dumps(helpers)])
            if calibration:
                cmd.extend(["--calibration", json.dumps(calibration)])
            
            try:
                subprocess.run(cmd, cwd=str(trueno_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError as e:
                err_msg = e.stderr.decode('utf-8', errors='replace') if e.stderr else str(e)
                raise ValueError(f"模型推理失败: {err_msg}")
            
            if temp_img.is_file():
                out_dir = self.infer_image_root / algo_type
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / image_name
                try:
                    os.replace(temp_img, out_path)
                except OSError:
                    shutil.copy2(temp_img, out_path)
                    try:
                        temp_img.unlink()
                    except OSError:
                        pass
                
                res_data = {}
                if temp_res.is_file():
                    try:
                        res_data = load_json(temp_res)
                        temp_res.unlink()
                    except Exception:
                        pass
                
                try:
                    temp_img.unlink()
                except OSError:
                    pass
                
                detections = res_data.get("detections") if isinstance(res_data, dict) else None
                bbox = None
                if isinstance(detections, list) and len(detections) == 1:
                    bbox = detections[0].get("bbox")
                self.infer_results[(algo_type, image_name)] = {"bbox": bbox, "manual": True}
                self._persist_state()
                return {"ok": True, "result": res_data}
            else:
                raise ValueError("推理引擎未生成输出图片")

    def _orig_images_export_statuses(self) -> tuple[int, ...]:
        """辅助原图包收哪些判定结果：0=只「错」(2)、1=只「问题图片」(3)、2=两者都收。"""
        mode = int(getattr(self, "orig_images_export_mode", ORIG_IMAGES_EXPORT_MODE_DEFAULT))
        statuses = ORIG_IMAGES_EXPORT_MODE_STATUSES.get(mode)
        if statuses is None:
            statuses = ORIG_IMAGES_EXPORT_MODE_STATUSES[ORIG_IMAGES_EXPORT_MODE_DEFAULT]
        return statuses

    def _collect_orig_images_to_export(self) -> list[tuple[str, str, Path]]:
        """按 orig_images_export_mode 收集待导出的原图：[(algoType, imageName, 源文件)]。

        只按 auditStatus 过滤，不再看 abnormal_type，因此偏移/模糊/遮掩这三对象
        标出来的点位在 mode 1/2 下也会进包。
        """
        if not getattr(self, "detail_root", None) or not self.detail_root.is_dir():
            return []
        orig_root = self.detail_root / "orig_images"
        if not orig_root.is_dir():
            return []

        statuses = self._orig_images_export_statuses()
        collected: list[tuple[str, str, Path]] = []
        for stat in self.accuracy.get("data", {}).get("statistic", []):
            algo_type = str(stat.get("algoType") or "").strip()
            for item in stat.get("imagesData", []):
                if not isinstance(item, dict):
                    continue
                if status_value(item.get("auditStatus")) not in statuses:
                    continue
                image_name = str(item.get("imageName") or "").strip()
                if not image_name:
                    continue
                src = orig_root / algo_type / image_name
                if not src.is_file():
                    logging.warning("导出辅助原图缺失: %s", src)
                    continue
                collected.append((algo_type, image_name, src))
        return collected

    def _copy_unmarked_error_orig_images(self, output_dir: Path) -> None:
        """按 orig_images_export_mode 把原始采集图提取到 orig_images 目录。"""
        for algo_type, image_name, src in self._collect_orig_images_to_export():
            dest_dir = output_dir / "orig_images" / algo_type
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / image_name
            try:
                shutil.copy2(src, dest)
            except Exception as exc:
                logging.warning("复制辅助原图失败: %s -> %s (%s)", src, dest, exc)

    def _zip_unmarked_error_orig_images(self, output_dir: Path) -> Path | None:
        """按 orig_images_export_mode 把原始采集图打包成 orig_images-*.zip。"""
        items = self._collect_orig_images_to_export()
        if not items:
            logging.info(
                "辅助原图包: 无匹配点位（orig_images_export_mode=%s），跳过打包",
                self.orig_images_export_mode,
            )
            return None

        logging.info(
            "辅助原图包: 共 %d 张（orig_images_export_mode=%s，收 auditStatus=%s）",
            len(items),
            self.orig_images_export_mode,
            "/".join(str(status) for status in self._orig_images_export_statuses()),
        )

        temp_orig_dir = output_dir / "orig_images_temp"
        if temp_orig_dir.is_dir():
            shutil.rmtree(temp_orig_dir, ignore_errors=True)

        copied = 0
        for algo_type, image_name, src in items:
            dest_dir = temp_orig_dir / algo_type
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / image_name
            try:
                shutil.copy2(src, dest)
                copied += 1
            except Exception as exc:
                logging.warning("复制辅助原图失败: %s -> %s (%s)", src, dest, exc)

        if not copied:
            shutil.rmtree(temp_orig_dir, ignore_errors=True)
            return None

        out_name = self.input_package.stem.replace("未审核", "")
        zip_path = output_dir / f"orig_images-{out_name}.zip"

        import zipfile
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(temp_orig_dir.rglob("*")):
                if path.is_file():
                    zf.write(path, path.relative_to(temp_orig_dir).as_posix())

        shutil.rmtree(temp_orig_dir, ignore_errors=True)
        return zip_path

    def export(self) -> ExportedFiles:
        with self.lock:
            if not all_marked(self.accuracy):
                raise ValueError("仍有未标注点位，不能产出压缩包")
            # === patch-export-refresh-time ===
            # 本次导出批次时间：包内 json、目录名、外层 ZIP 与随后生成的清单共用同一秒，
            # 内存里的 accuracy 也同步刷新，避免清单标题仍是旧采集日期。
            export_moment = datetime.now().replace(microsecond=0)
            refresh_accuracy_timestamps(self.accuracy, export_moment)
            # === /patch-export-refresh-time ===
            if self.annotation_db:
                # detail 包存的是前端显示的结果文本（去「第x个目标:」「x.」前缀），
                # 不是 accuracy.json 的占位值，供下一轮同口径匹配。
                saved = self.annotation_db.upsert_marked_accuracy(
                    self.accuracy,
                    recognition_resolver=(
                        self._history_recognition_value if self.detail_records else None
                    ),
                )
                logging.info("m/h 模式保存标注到 SQLite: %s 条", saved)
            # === patch-export-recognition-from-db ===
            # detail 包：导出前把 recognition 从 ok 占位值换成历史库/detail 的真实结果，
            # 内存同步一份，清单「识别结果」也不会再出现 ok。
            export_recognition = self._export_recognition_resolver()
            if export_recognition is not None:
                overridden = apply_export_recognition(self.accuracy, export_recognition)
                if overridden:
                    logging.info("m 模式导出前覆盖 recognition: %d 条", overridden)
            # === /patch-export-recognition-from-db ===
            self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
                metadata=dict(self.metadata),
                detail_records=self.detail_records,
                box_color=self.calib_box_color,
                moment=export_moment,
                recognition_resolver=export_recognition,
                keep_detail=self.export_keep_detail_zip,
            )
            
            # 生成辅助原图文件夹
            self._copy_unmarked_error_orig_images(self.exported.parent)
            
            # 生成辅助原图压缩包
            orig_images_zip = self._zip_unmarked_error_orig_images(self.exported.parent)
            
            if self.checklist_style == "mode2":
                workbook_path = self._write_mode2_workbook()
            else:
                workbook_path = self._write_problem_images_workbook()
                
            self.exported_checklist = workbook_path
            
            try:
                self.state_path.unlink(missing_ok=True)
            except Exception:
                logging.warning("m 模式导出后清理快照失败: %s", self.state_path)
                
            return ExportedFiles(package=self.exported, checklist=workbook_path, orig_images_zip=orig_images_zip)


class ReviewWorkspace:
    def __init__(
        self,
        rebuild_output_root: Path,
        review_output_root: Path,
        temp_root: Path,
        options: ReviewSessionOptions,
    ) -> None:
        self.rebuild_output_root = rebuild_output_root
        self.review_output_root = review_output_root
        self.temp_root = temp_root
        self.options = options
        self.session: ReviewSession | None = None
        self.exported: ExportedFiles | None = None
        self.source_package: Path | None = None
        self.prepared_package: Path | None = None
        self.lock = threading.RLock()
        self.upload_root = self.temp_root / "uploads"
        self.upload_root.mkdir(parents=True, exist_ok=True)
        # === device-point-name-xlsx ===
        self.device_config_upload: Path | None = None
        # === /device-point-name-xlsx ===

    def _session_kwargs(self) -> dict[str, Any]:
        return self.options.session_kwargs()

    def _cleanup_session(self) -> None:
        if not self.session:
            return
        try:
            self.session.state_path.unlink(missing_ok=True)
        except Exception:
            logging.warning("m 模式清理快照失败: %s", self.session.state_path)
        session_temp = self.session.temp_root
        try:
            if session_temp.resolve().is_relative_to(self.temp_root.resolve()):
                shutil.rmtree(session_temp, ignore_errors=True)
        except Exception:
            logging.warning("m 模式清理临时目录失败: %s", session_temp)
        self.session = None

    def reset(self) -> None:
        with self.lock:
            source_package = self.source_package
            self._cleanup_session()
            self.exported = None
            self.source_package = None
            self.prepared_package = None
            if source_package is not None:
                try:
                    if source_package.resolve().is_relative_to(self.upload_root.resolve()):
                        source_package.unlink(missing_ok=True)
                        if source_package.parent != self.upload_root:
                            shutil.rmtree(source_package.parent, ignore_errors=True)
                except Exception:
                    logging.warning("m 模式清理上传临时文件失败: %s", source_package)
            # === device-point-name-xlsx ===
            device_config_upload = self.device_config_upload
            self.device_config_upload = None
            if device_config_upload is not None:
                try:
                    shutil.rmtree(device_config_upload, ignore_errors=True)
                except Exception:
                    logging.warning("m 模式清理设备配置清单失败: %s", device_config_upload)
            # === /device-point-name-xlsx ===

    def phase(self) -> str:
        if self.exported is not None:
            return "export"
        if self.session is not None:
            return "review"
        return "import"

    def render_root_page(self) -> str:
        with self.lock:
            model_root = self.options.config_path.parent
            theme = _load_authority_theme_palette(model_root)
            if self.exported is not None:
                return _apply_authority_theme(render_export_page(self.exported), theme)
            if self.session is not None:
                return _apply_authority_theme(HTML_PAGE, theme)
            return _apply_authority_theme(IMPORT_HTML_PAGE, theme)

    def state(self) -> dict[str, Any]:
        with self.lock:
            if self.session is None:
                return {"phase": "import", "exported": None}
            payload = self.session.state()
            payload["phase"] = self.phase()
            payload["sourcePackage"] = self.source_package.name if self.source_package else None
            # === device-point-name-xlsx ===
            payload["detailAvailable"] = self.session.detail_zip is not None
            # === /device-point-name-xlsx ===
            if self.exported is not None:
                payload["exported"] = {
                    "package": str(self.exported.package),
                    "checklist": str(self.exported.checklist),
                    "orig_images_zip": str(self.exported.orig_images_zip) if self.exported.orig_images_zip else None,
                }
            return payload

    def import_package_stream(self, filename: str, source: Any, length: int) -> dict[str, Any]:
        if length <= 0:
            raise ValueError("上传文件为空")
        safe_name = safe_upload_filename(filename)
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        upload_dir = self.upload_root / timestamp
        upload_dir.mkdir(parents=True, exist_ok=True)
        uploaded_path = upload_dir / safe_name
        session_temp = self.temp_root / f"session_{timestamp}_{os.getpid()}"
        try:
            with uploaded_path.open("wb") as output:
                remaining = length
                while remaining > 0:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("上传文件读取不完整")
                    output.write(chunk)
                    remaining -= len(chunk)
            prepared_path = prepare_package_for_review(
                uploaded_path,
                self.rebuild_output_root,
                self.options.config_path,
                # === patch-detail-iou ===
                # 已经是完整外层（含 detail）时直接进审核，避免 Y 模式整理丢失 detail。
                force_rebuild=False,
                # === /patch-detail-iou ===
                database_path=self.options.database_path,
            )
            session_temp.mkdir(parents=True, exist_ok=True)
            session = ReviewSession(
                prepared_path,
                self.review_output_root,
                session_temp,
                **self._session_kwargs(),
            )
        except Exception:
            try:
                uploaded_path.unlink(missing_ok=True)
            except Exception:
                logging.warning("m 模式清理上传失败: %s", uploaded_path)
            shutil.rmtree(upload_dir, ignore_errors=True)
            shutil.rmtree(session_temp, ignore_errors=True)
            raise

        with self.lock:
            self.reset()
            self.source_package = uploaded_path
            self.prepared_package = prepared_path
            self.session = session
            logging.info("m 模式导入完成: %s -> %s", uploaded_path, prepared_path)
            return self.state()

    # === device-point-name-xlsx ===
    def import_device_config_stream(
        self, filename: str, source: Any, length: int
    ) -> dict[str, Any]:
        """导入设备配置清单（xlsx）：仅含 detail_*.zip 的包可用。

        解析「设备点位ID → 设备点位名称」映射，并把 xlsx 的变电站名称与压缩包
        站点名一起写日志，便于确认是否选错了包。
        """
        if length <= 0:
            raise ValueError("上传文件为空")
        with self.lock:
            session = self.session
        if session is None:
            raise ValueError("请先导入离线包，再导入设备配置清单")
        if session.detail_zip is None:
            raise ValueError("该离线包不含 detail_*.zip，无需导入设备配置清单")
        original_name = Path(str(filename or "")).name
        original_suffix = Path(original_name).suffix.lower()
        if original_suffix not in DEVICE_CONFIG_SUFFIXES:
            raise ValueError("设备配置清单仅支持 .xlsx / .xlsm 格式")
        stem = sanitize_stem(Path(original_name).stem, "device_config", max_length=100)
        safe_name = f"{stem}{original_suffix}"
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        upload_dir = self.upload_root / f"device_config_{timestamp}"
        upload_dir.mkdir(parents=True, exist_ok=True)
        uploaded_path = upload_dir / safe_name
        try:
            with uploaded_path.open("wb") as output:
                remaining = length
                while remaining > 0:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("上传文件读取不完整")
                    output.write(chunk)
                    remaining -= len(chunk)
            parsed = load_device_config_xlsx(uploaded_path)
            package_path = self.source_package or session.input_package
            package_name = Path(package_path).name
            package_station = str(session.metadata.get("stationName") or "").strip()
            report = evaluate_device_config(
                parsed, package_name, package_station, session.all_point_codes()
            )
            session.apply_device_config(parsed, report)
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise
        with self.lock:
            previous = self.device_config_upload
            self.device_config_upload = upload_dir
        if previous is not None and previous != upload_dir:
            shutil.rmtree(previous, ignore_errors=True)
        self._log_device_config_report(parsed, report, package_name, package_station)
        return {"ok": True, "deviceConfig": report, "state": self.state()}

    def _log_device_config_report(
        self,
        parsed: dict[str, Any],
        report: dict[str, Any],
        package_name: str,
        package_station: str,
    ) -> None:
        """页面导入与门户随包上传共用一套日志口径。"""
        if report["consistent"]:
            logging.info(
                "设备配置清单已导入：变电站名称=%s（明细 %s 行 / 映射 %s 个点位ID）"
                " | 压缩包=%s（站点=%s）| 点位ID命中 %s/%s（%.1f%%）",
                report["stationText"],
                report["rows"],
                len(parsed["pointNames"]),
                package_name,
                package_station or "未知",
                report["pointMatched"],
                report["pointTotal"],
                report["pointRatio"] * 100,
            )
        else:
            logging.warning(
                "设备配置清单与压缩包疑似不是同一个，请返回导入页重选压缩包："
                "变电站名称=%s | 压缩包=%s（站点=%s）| 点位ID命中 %s/%s（%.1f%%）",
                report["stationText"],
                package_name,
                package_station or "未知",
                report["pointMatched"],
                report["pointTotal"],
                report["pointRatio"] * 100,
            )

    def apply_device_config_path(self, config_path: Path) -> dict[str, Any]:
        """门户上传：与压缩包一起提交的设备配置清单，进标注页前直接应用。"""
        with self.lock:
            session = self.session
        if session is None:
            raise ValueError("请先导入离线包，再应用设备配置清单")
        if session.detail_zip is None:
            logging.info("该离线包不含 detail_*.zip，跳过设备配置清单")
            return {"ok": False, "deviceConfig": None}
        config_path = Path(config_path)
        if config_path.suffix.lower() not in DEVICE_CONFIG_SUFFIXES:
            raise ValueError("设备配置清单仅支持 .xlsx / .xlsm 格式")
        parsed = load_device_config_xlsx(config_path)
        package_path = self.source_package or session.input_package
        package_name = Path(package_path).name
        package_station = str(session.metadata.get("stationName") or "").strip()
        report = evaluate_device_config(
            parsed, package_name, package_station, session.all_point_codes()
        )
        session.apply_device_config(parsed, report)
        self._log_device_config_report(parsed, report, package_name, package_station)
        return {"ok": True, "deviceConfig": report}

    def ensure_point_names(self) -> dict[str, Any] | None:
        """进入标注流程前的点位名称体检（只降级提示，不阻断启动）。"""
        with self.lock:
            session = self.session
        if session is None:
            return None
        return session.ensure_point_names()
    # === /device-point-name-xlsx ===

    def load_package(self, package_path: Path) -> None:
        with self.lock:
            self.reset()
            timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
            session_temp = self.temp_root / f"session_{timestamp}_{os.getpid()}"
            session_temp.mkdir(parents=True, exist_ok=True)
            self.source_package = package_path
            self.prepared_package = package_path
            self.session = ReviewSession(
                package_path,
                self.review_output_root,
                session_temp,
                **self._session_kwargs(),
            )
            logging.info("m 模式载入命令行指定包: %s", package_path)

    def export(self) -> ExportedFiles:
        with self.lock:
            if self.session is None:
                raise ValueError("尚未导入离线包")
            exported = self.session.export()
            self.exported = exported
            logging.info("m 模式导出完成: %s", exported.package)
            return exported

    def download_path(self, kind: str) -> Path:
        with self.lock:
            if self.exported is None:
                raise ValueError("尚未导出文件")
            if kind == "package":
                return self.exported.package
            if kind == "checklist":
                return self.exported.checklist
            if kind == "orig_images":
                if not self.exported.orig_images_zip or not self.exported.orig_images_zip.is_file():
                    raise ValueError("无辅助原图包")
                return self.exported.orig_images_zip
            raise ValueError(f"未知下载类型: {kind}")


class ReviewRequestHandler(BaseHTTPRequestHandler):
    server: "ReviewHTTPServer"

    # === patch-client-disconnect ===
    def handle_one_request(self) -> None:
        """浏览器切图时会主动取消尚未完成的图片请求。

        Windows 上表现为 WinError 10053 / 10054（ConnectionAbortedError /
        ConnectionResetError），属于对端正常断开，不是业务错误；这里静默收尾，
        避免 socketserver 为每次切图打印一整段 traceback。
        """
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError) as exc:
            logging.debug(
                "请求未完成，浏览器已断开: %s (%s)",
                getattr(self, "path", ""),
                exc,
            )
            self.close_connection = True
    # === /patch-client-disconnect ===

    def log_message(self, format: str, *args: Any) -> None:
        logging.info("Web %s - %s", self.address_string(), format % args)

    def send_json(self, value: Any, status: int = HTTPStatus.OK) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def send_html(self, value: str, status: int = HTTPStatus.OK) -> None:
        payload = value.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def send_file(self, path: Path, filename: str) -> None:
        if not path.is_file():
            self.send_json({"error": "文件不存在"}, HTTPStatus.NOT_FOUND)
            return
        content_type = {
            ".zip": "application/zip",
            ".txt": "text/plain; charset=utf-8",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }.get(path.suffix.lower(), "application/octet-stream")
        payload_name = quote(filename)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition", f'attachment; filename="{payload_name}"; filename*=UTF-8\'\'{payload_name}')
        self.end_headers()
        with path.open("rb") as file:
            shutil.copyfileobj(file, self.wfile)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self.send_html(self.server.workspace.render_root_page())
            return
        if parsed.path == "/api/state":
            try:
                self.send_json(self.server.workspace.state())
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if parsed.path == "/api/ai/events":
            try:
                query = parse_qs(parsed.query)
                after = int(query.get("after", ["0"])[0] or 0)
                self.send_json(ai_events(after))
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if parsed.path == "/download/package":
            try:
                path = self.server.workspace.download_path("package")
                self.send_file(path, path.name)
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/download/checklist":
            try:
                path = self.server.workspace.download_path("checklist")
                self.send_file(path, path.name)
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/download/orig_images":
            try:
                path = self.server.workspace.download_path("orig_images")
                self.send_file(path, path.name)
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path.startswith("/infer_output/"):
                self.serve_infer_output(parsed.path)
                return
        if parsed.path.startswith("/infer_image/"):
            self.serve_infer_image(parsed.path)
            return
        if parsed.path.startswith("/api/calib_image/"):
            self.serve_calib_image(parsed.path)
            return
        # === patch-annotation-overlay ===
        if parsed.path.startswith("/api/overlay_image/"):
            self.serve_overlay_image(parsed.path)
            return
        # === /patch-annotation-overlay ===
        if parsed.path.startswith("/image/"):
            self.serve_image(parsed.path)
            return
        self.send_json({"error": "未找到资源"}, HTTPStatus.NOT_FOUND)

    # === patch-inference-focus ===
    def serve_infer_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4:
            self.send_json({"error": "推理图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[2])
        image_name = unquote(parts[3])
        if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
            self.send_json({"error": "推理图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        image_path = session.infer_image_path(algo_type, image_name)
        if image_path is None or not image_path.is_file():
            self.send_json({"error": "推理图不存在"}, HTTPStatus.NOT_FOUND)
            return
        content_type = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }.get(image_path.suffix.lower(), "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(image_path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with image_path.open("rb") as image:
            shutil.copyfileobj(image, self.wfile)

    def serve_calib_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 5:
            self.send_json({"error": "标定图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[3])
        image_name = unquote(parts[4])
        if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
            self.send_json({"error": "标定图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        image_path = session.image_tree / algo_type / image_name
        if not image_path.is_file():
            self.send_json({"error": "图片不存在"}, HTTPStatus.NOT_FOUND)
            return
        
        record = session._lookup_detail_record(algo_type, image_name)
        pts = _detail_raw_points(record, algo_type) if record else None
        
        import cv2
        import numpy as np
        img = cv2.imread(str(image_path))
        if img is None:
            # 中文路径 cv2.imread 会失败，回退 PIL 读取
            try:
                from PIL import Image as PILImage
                with PILImage.open(image_path) as pil_img:
                    img = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
            except Exception as exc:
                logging.warning("标定图读取失败: %s (%s)", image_path, exc)
                img = None
        if img is None:
            self.send_json({"error": "无法读取图片"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
            
        if pts:
            polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
            box_bgr = parse_box_bgr(getattr(session, "calib_box_color", DEFAULT_BOX_COLOR))
            box_thickness = int(getattr(session, "calib_box_thickness", 2) or 2)
            cv2.polylines(img, [polygon], isClosed=True, color=box_bgr, thickness=box_thickness)
            
        _, buffer = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        payload = buffer.tobytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def serve_overlay_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 5:
            self.send_json({"error": "识别框图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[3])
        image_name = unquote(parts[4])
        if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
            self.send_json({"error": "识别框图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        # patch-overlay-image-mode: ?mode=default|overlay|plain；?plain=1 仍兼容
        plain = False
        mode = None
        try:
            from urllib.parse import parse_qs, urlparse

            query = parse_qs(urlparse(self.path).query)
            plain = str((query.get("plain") or ["0"])[0]).lower() in ("1", "true", "yes", "on")
            mode = str((query.get("mode") or [""])[0]).strip().lower() or None
        except Exception:
            plain = False
            mode = None
        payload = session.render_overlay(algo_type, image_name, plain, mode)
        if payload is None:
            self.send_json({"error": "图片不存在"}, HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def serve_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4:
            self.send_json({"error": "图片路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[2])
        image_name = unquote(parts[3])
        if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
            self.send_json({"error": "图片路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        image_path = session.image_tree / algo_type / image_name
        if not image_path.is_file():
            self.send_json({"error": "图片不存在"}, HTTPStatus.NOT_FOUND)
            return
        content_type = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }.get(image_path.suffix.lower(), "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(image_path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with image_path.open("rb") as image:
            shutil.copyfileobj(image, self.wfile)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        try:
            if parsed.path == "/api/import":
                filename = parse_qs(parsed.query).get("filename", ["offline_package.zip"])[0]
                result = self.server.workspace.import_package_stream(filename, self.rfile, length)
                self.send_json({
                    "package": result.get("package"),
                    "phase": result.get("phase", "review"),
                    "sourcePackage": result.get("sourcePackage"),
                    "detailAvailable": bool(result.get("detailAvailable")),
                    "stationName": (result.get("metadata") or {}).get("stationName") or "",
                })
                return
            if parsed.path == "/api/device-config":
                filename = parse_qs(parsed.query).get("filename", ["device_config.xlsx"])[0]
                result = self.server.workspace.import_device_config_stream(
                    filename, self.rfile, length
                )
                self.send_json(result)
                return
            if parsed.path == "/api/reset":
                self.server.workspace.reset()
                self.send_json({"ok": True, "phase": "import"})
                return
            if parsed.path == "/mcp":
                import ipaddress

                client_ip = ""
                try:
                    client_ip = ipaddress.ip_address(self.client_address[0])
                except (ValueError, IndexError):
                    pass
                if not client_ip or not client_ip.is_loopback:
                    self.send_json(
                        {"error": "AI MCP 接口仅允许本机访问"}, HTTPStatus.FORBIDDEN
                    )
                    return
                body = self.rfile.read(length)
                payload = json.loads(body.decode("utf-8")) if body else {}
                if not isinstance(payload, dict):
                    self.send_json({"error": "MCP 请求必须是 JSON 对象"}, HTTPStatus.BAD_REQUEST)
                    return
                self.send_json(handle_mcp_request(self.server.workspace, payload))
                return
            if parsed.path == "/api/replace-image":
                session = self.server.workspace.session
                if session is None:
                    raise ValueError("尚未导入离线包")
                query = parse_qs(parsed.query)
                algo_type = query.get("algoType", [""])[0]
                image_name = query.get("imageName", [""])[0]
                if length <= 0:
                    raise ValueError("上传图片为空")
                if length > 50 * 1024 * 1024:
                    raise ValueError("图片不能超过 50 MB")
                payload = self.rfile.read(length)
                result = session.replace_image(algo_type, image_name, payload)
                self.send_json(result)
                return
            body = self.rfile.read(length)
            payload = json.loads(body.decode("utf-8")) if body else {}
            session = self.server.workspace.session
            if parsed.path == "/api/update-metadata":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.update_metadata(
                    str(payload.get("field") or ""),
                    str(payload.get("value") or ""),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/mark":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.mark(
                    str(payload.get("algoType") or ""),
                    int(payload.get("index")),
                    int(payload.get("auditStatus")),
                    bool(payload.get("advance", True)),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/navigate":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.navigate(
                    int(payload.get("categoryIndex")),
                    int(payload.get("imageIndex")),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/search":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.search_by_point_name(
                    str(payload.get("keyword") or "")
                )
                self.send_json(result)
                return
            if parsed.path == "/api/mark-category-correct":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.mark_category_correct(
                    str(payload.get("algoType") or ""),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/update-recognition":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.update_recognition(
                    str(payload.get("algoType") or ""),
                    int(payload.get("index")),
                    str(payload.get("recognition") or ""),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/infer-image":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.infer_image(
                    str(payload.get("algoType") or ""),
                    str(payload.get("imageName") or ""),
                    helpers=payload.get("helpers"),
                    calibration=payload.get("calibration"),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/mark-recognition":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.mark_same_recognition(
                    str(payload.get("algoType") or ""),
                    str(payload.get("recognition") or ""),
                    int(payload.get("auditStatus")),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/mark-abnormal":
                if session is None:
                    raise ValueError("尚未导入离线包")
                raw_status = payload.get("auditStatus")
                result = session.mark_abnormal(
                    str(payload.get("algoType") or ""),
                    int(payload.get("index")),
                    str(payload.get("abnormalType") or ""),
                    bool(payload.get("advance", False)),
                    None if raw_status is None else int(raw_status),
                )
                self.send_json(result)
                return
            if parsed.path == "/api/export":
                output = self.server.workspace.export()
                self.send_json({"package": str(output.package), "checklist": str(output.checklist)})
                if self.server.workspace.options.exit_after_export:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self.send_json({"error": "未找到接口"}, HTTPStatus.NOT_FOUND)
        except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            logging.exception("Web 请求失败")
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


class ReviewHTTPServer(ThreadingHTTPServer):
    # Each m-mode process must own its port independently on Windows.
    allow_reuse_address = False

    def __init__(self, address: tuple[str, int], workspace: ReviewWorkspace) -> None:
        super().__init__(address, ReviewRequestHandler)
        self.workspace = workspace

    # === patch-client-disconnect ===
    def handle_error(self, request: Any, client_address: Any) -> None:
        """连接被对端关闭时不打印 traceback（切图、关页面、刷新都会触发）。"""
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionError, TimeoutError)):
            logging.debug("浏览器已断开连接: %s (%s)", client_address, error)
            return
        super().handle_error(request, client_address)
    # === /patch-client-disconnect ===


def create_review_server(host: str, preferred_port: int, workspace: ReviewWorkspace) -> ReviewHTTPServer:
    if preferred_port == 0:
        return ReviewHTTPServer((host, 0), workspace)
    if preferred_port < 0 or preferred_port > 65535:
        raise ValueError(f"端口号无效: {preferred_port}")

    last_error: OSError | None = None
    unavailable_errors = {errno.EADDRINUSE, errno.EACCES, 10013, 10048}
    for port in range(preferred_port, 65536):
        try:
            server = ReviewHTTPServer((host, port), workspace)
        except OSError as exc:
            if exc.errno not in unavailable_errors and getattr(exc, "winerror", None) not in unavailable_errors:
                raise
            last_error = exc
            logging.info("m 模式端口不可用，尝试下一个端口: %s", port)
            continue
        if port != preferred_port:
            logging.info("m 模式改用空闲端口: %s", port)
        return server

    raise OSError(f"从端口 {preferred_port} 开始没有找到空闲端口") from last_error


def local_lan_ip() -> str | None:
    candidates: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            append_lan_candidate(candidates, sock.getsockname()[0])
    except OSError:
        pass

    for hostname in {socket.gethostname(), socket.getfqdn()}:
        if not hostname:
            continue
        try:
            addresses = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_DGRAM)
        except OSError:
            continue
        for address in addresses:
            append_lan_candidate(candidates, address[4][0])

    for candidate in candidates:
        if ipaddress.ip_address(candidate).is_private:
            return candidate
    return candidates[0] if candidates else None


def usable_lan_ipv4(value: str | None) -> bool:
    if not value:
        return False
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (
        ip.version == 4
        and not ip.is_loopback
        and not ip.is_unspecified
        and not ip.is_link_local
        and not ip.is_multicast
    )


def append_lan_candidate(candidates: list[str], value: str | None) -> None:
    if usable_lan_ipv4(value) and value not in candidates:
        candidates.append(value)


def allow_windows_firewall_port(port: int) -> None:
    if os.name != "nt":
        return
    rule_name = f"AlgorithmWeb Offline Review {port}"
    try:
        subprocess.run(
            [
                "netsh",
                "advfirewall",
                "firewall",
                "delete",
                "rule",
                f"name={rule_name}",
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        result = subprocess.run(
            [
                "netsh",
                "advfirewall",
                "firewall",
                "add",
                "rule",
                f"name={rule_name}",
                "dir=in",
                "action=allow",
                "protocol=TCP",
                f"localport={port}",
                "profile=any",
                "remoteip=localsubnet",
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        logging.warning("Windows 防火墙规则创建失败，局域网访问可能受阻: %s", exc)
        return
    if result.returncode == 0:
        logging.info("已放行 Windows 防火墙局域网端口: %s", port)
    else:
        detail = (result.stdout or "").strip().replace("\r", " ").replace("\n", " ")
        logging.warning("Windows 防火墙规则创建失败，局域网访问可能受阻: %s", detail or result.returncode)


def raise_process_priority() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        handle = kernel32.GetCurrentProcess()
        above_normal_priority_class = 0x00008000
        if not kernel32.SetPriorityClass(handle, above_normal_priority_class):
            logging.warning("m 模式提升进程优先级失败: Windows error %s", ctypes.get_last_error())
            return
        logging.info("m 模式进程优先级已提升为 Above normal")
    except Exception as exc:
        logging.warning("m 模式提升进程优先级失败: %s", exc)


def run_interactive_mode(
    package: Path | None,
    output_dir: Path,
    newwrap_dir: Path,
    config_path: Path,
    host: str,
    port: int,
    no_browser: bool,
    interaction_mode: str = "lan",
    database_path: Path | None = None,
    state_dir: Path | None = None,
    source_package: Path | None = None,
    device_config_path: Path | None = None,
) -> int:
    from tempfile import TemporaryDirectory

    save_problem_images = load_save_problem_images(config_path)
    recognition_red_keywords = load_yaml_list(config_path, RECOGNITION_RED_KEY)
    point_name_red_keywords = load_yaml_list(config_path, POINT_NAME_RED_KEY)
    point_name_end_open, point_name_end_characters, point_name_end_character_color = load_point_name_end_config(config_path)
    default_zoom = load_default_zoom(config_path)
    auto_click_times_ms = load_yaml_int_list(config_path, AUTO_CLICK_TIMES_KEY, [1000, 2000, 3000])
    show_auto_click = load_yaml_yes(config_path, SHOW_AUTO_CLICK_KEY)
    show_mark_all_correct = load_yaml_yes(config_path, SHOW_MARK_ALL_CORRECT_KEY)
    show_mark_same_recognition = load_yaml_yes(config_path, SHOW_MARK_SAME_RECOGNITION_KEY)
    # 默认 yes：保持原有的「异常点位二次确认 + 3s 冷却」；显式写 no 才改为点击即导出
    export_confirm_abnormal = load_yaml_bool(config_path, EXPORT_CONFIRM_ABNORMAL_KEY, True)
    # 默认 no：detail_*.zip 只是录入辅助，导出包不再默认带出
    export_keep_detail_zip = load_yaml_bool(config_path, EXPORT_KEEP_DETAIL_ZIP_KEY, False)
    if export_keep_detail_zip:
        logging.info("导出将保留 detail_*.zip（export_keep_detail_zip=yes）")
    else:
        logging.info("导出不保留 detail_*.zip（export_keep_detail_zip 未开启）")
    orig_images_export_mode = load_orig_images_export_mode(config_path)
    web_hotkeys = load_web_hotkeys(config_path)
    newkeywords = load_yaml_list(config_path, NEW_KEYWORDS_KEY, keep_empty=True)
    default_wrong_keywords = load_yaml_list(config_path, DEFAULT_WRONG_KEY)
    default_problem_keywords = load_yaml_list(config_path, DEFAULT_PROBLEM_KEY)
    extra_xlsx_recognition_enabled = load_yaml_bool(config_path, EXTRA_XLSX_RECOGNITION_ENABLED_KEY, False)
    extra_xlsx_recognition_keywords = load_yaml_list(config_path, EXTRA_XLSX_RECOGNITION_KEY, keep_empty=True)
    show_algorithm_normal = load_yaml_bool(config_path, SHOW_ALGORITHM_NORMAL_KEY, False)
    checklist_image_width_enabled = load_yaml_bool(config_path, CHECKLIST_IMAGE_WIDTH_ENABLED_KEY, False)
    show_algorithm_diff_in_report = load_yaml_bool(
        config_path, SHOW_ALGORITHM_DIFF_IN_REPORT_KEY, False
    )
    try:
        recognition_edit_show_chars = int(load_yaml_scalar(config_path, 'recognition_edit_show_chars', '5'))
    except ValueError:
        recognition_edit_show_chars = 5
    direct_problem_images = load_yaml_list(config_path, 'direct_execution_of_the_problem_image')
    direct_errors = load_yaml_list(config_path, 'direct_execution_of_the_error')
    trueno_inference_mode = load_yaml_scalar(config_path, 'trueno_inference_mode', 'local')
    solution_rules = load_solution_rules(config_path)
    solution_options = load_solution_options(config_path)
    responsible_rules = load_responsible_rules(config_path)
    algo_type_labels = load_algo_type_labels(config_path)
    recheck_wrong_and_problem = load_authority_recheck_wrong_problem(
        Path(__file__).resolve().parent
    )
    review_snapshot_enabled = load_authority_review_snapshot_enabled(
        Path(__file__).resolve().parent
    )
    ref_panel_width = load_authority_ref_panel_width(
        Path(__file__).resolve().parent
    )
    draw_calib_by_default = load_draw_calib_by_default(config_path)
    abnormal_hotkey = load_authority_abnormal_hotkey(Path(__file__).resolve().parent)
    abnormal_type_hotkeys = load_authority_abnormal_type_hotkeys(Path(__file__).resolve().parent)
    auto_offset_threshold = load_authority_auto_offset_threshold(Path(__file__).resolve().parent)
    checklist_style = load_yaml_scalar(config_path, "checklist_style", "classic").strip() or "classic"
    mode2_box_color = load_yaml_scalar(config_path, "mode2_box_color", "blue").strip() or "blue"
    try:
        mode2_box_thickness = int(load_yaml_scalar(config_path, "mode2_box_thickness", "3").strip())
    except ValueError:
        mode2_box_thickness = 3
    calib_box_color = load_yaml_scalar(config_path, "calib_box_color", DEFAULT_BOX_COLOR).strip() or DEFAULT_BOX_COLOR
    try:
        calib_box_thickness = int(load_yaml_scalar(config_path, "calib_box_thickness", "2").strip())
    except ValueError:
        calib_box_thickness = 2
    raise_process_priority()
    if state_dir is not None and review_snapshot_enabled:
        try:
            state_dir = Path(state_dir)
            state_dir.mkdir(parents=True, exist_ok=True)
            prune_expired_states(state_dir)
        except OSError as exc:
            logging.warning("m 模式准备快照目录失败: %s", exc)
            state_dir = None
    if interaction_mode == "local":
        package_path = choose_local_package(output_dir, package)
        server_host = "127.0.0.1"
        force_rebuild = False
    elif interaction_mode == "lan":
        if package is not None:
            package_candidate = package.expanduser().resolve()
            package_path = find_input_package(output_dir, package_candidate) if package_candidate.is_dir() else package_candidate
        else:
            package_path = None
        server_host = host
        force_rebuild = False
    else:
        raise ValueError(f"invalid m interaction mode: {interaction_mode}")
    if package_path is None:
        logging.info("m 模式启动导入页，等待上传离线包")
    else:
        logging.info("m 模式读取离线包: %s", package_path)
    options = ReviewSessionOptions(
        config_path=config_path,
        database_path=database_path,
        state_dir=state_dir,
        source_package=source_package,
        save_problem_images=save_problem_images,
        show_algorithm_diff_in_report=show_algorithm_diff_in_report,
        recognition_edit_show_chars=recognition_edit_show_chars,
        direct_problem_images=direct_problem_images,
        direct_errors=direct_errors,
        trueno_inference_mode=trueno_inference_mode,
        ref_panel_width=ref_panel_width,
        draw_calib_by_default=draw_calib_by_default,
        abnormal_hotkey=abnormal_hotkey,
        auto_offset_threshold=auto_offset_threshold,
        checklist_style=checklist_style,
        mode2_box_color=mode2_box_color,
        mode2_box_thickness=mode2_box_thickness,
        calib_box_color=calib_box_color,
        calib_box_thickness=calib_box_thickness,
        recognition_red_keywords=recognition_red_keywords,
        point_name_red_keywords=point_name_red_keywords,
        point_name_end_open=point_name_end_open,
        point_name_end_characters=point_name_end_characters,
        point_name_end_character_color=point_name_end_character_color,
        default_zoom=default_zoom,
        auto_click_times_ms=auto_click_times_ms,
        show_auto_click=show_auto_click,
        show_mark_all_correct=show_mark_all_correct,
        show_mark_same_recognition=show_mark_same_recognition,
        exit_after_export=True,
        export_confirm_abnormal=export_confirm_abnormal,
        export_keep_detail_zip=export_keep_detail_zip,
        orig_images_export_mode=orig_images_export_mode,
        abnormal_hotkey_offset=abnormal_type_hotkeys["offset"],
        abnormal_hotkey_blur=abnormal_type_hotkeys["blur"],
        abnormal_hotkey_occlusion=abnormal_type_hotkeys["occlusion"],
        abnormal_hotkey_mistake=abnormal_type_hotkeys["mistake"],
        clear_status_hotkey=abnormal_type_hotkeys["clear"],
        recheck_wrong_and_problem=recheck_wrong_and_problem,
        review_snapshot_enabled=review_snapshot_enabled,
        web_hotkeys=web_hotkeys,
        newkeywords=newkeywords,
        default_wrong_keywords=default_wrong_keywords,
        default_problem_keywords=default_problem_keywords,
        extra_xlsx_recognition_enabled=extra_xlsx_recognition_enabled,
        extra_xlsx_recognition_keywords=extra_xlsx_recognition_keywords,
        show_algorithm_normal=show_algorithm_normal,
        checklist_image_width_enabled=checklist_image_width_enabled,
        algo_type_labels=algo_type_labels,
        solution_rules=solution_rules,
        solution_options=solution_options,
        responsible_rules=responsible_rules,
    )
    with TemporaryDirectory(prefix="review_package_") as temp_name:
        workspace = ReviewWorkspace(
            output_dir,
            newwrap_dir,
            Path(temp_name),
            options,
        )
        if package_path is not None:
            workspace.load_package(
                prepare_package_for_review(
                    package_path,
                    output_dir,
                    config_path,
                    force_rebuild=force_rebuild,
                    database_path=database_path,
                )
            )
            # 门户随压缩包一并上传的设备配置清单：直接应用，缺字段/不匹配只记日志不阻断
            applied_device_config = False
            if device_config_path is not None:
                try:
                    workspace.apply_device_config_path(Path(device_config_path))
                    applied_device_config = True
                except Exception as exc:
                    logging.warning("设备配置清单应用失败（%s）：%s", device_config_path, exc)
            # 兼容分支：没随包上传时，在压缩包同目录/上级目录找「电力设备配置*.xlsx」，
            # 多个候选逐个尝试，都不行也不阻断（后续按点位编码/图片名降级）
            if not applied_device_config:
                try:
                    candidates = discover_device_config_candidates(
                        Path(package_path), [Path(output_dir)]
                    )
                except Exception as exc:
                    candidates = []
                    logging.warning("扫描随包设备配置清单失败（忽略）：%s", exc)
                for candidate in candidates:
                    try:
                        workspace.apply_device_config_path(candidate)
                        applied_device_config = True
                        logging.info("已自动发现并应用设备配置清单: %s", candidate)
                        break
                    except Exception as exc:
                        logging.warning(
                            "设备配置清单候选不可用（%s）：%s", candidate, exc
                        )
            # 点位名称体检：只降级提示（accuracy.pointName → 设备配置清单 → 点位编码 → 图片名），
            # 不再因 pointName 缺失而中断整个标注流程
            try:
                report = workspace.ensure_point_names()
                if report:
                    logging.info(
                        "点位名称体检：level=%s total=%s empty=%s mapped=%s code=%s filename=%s missing=%s",
                        report.get("level"),
                        report.get("total"),
                        report.get("empty"),
                        report.get("mapped"),
                        report.get("code"),
                        report.get("filename"),
                        report.get("missing"),
                    )
            except Exception as exc:
                logging.warning("点位名称体检异常（忽略，继续启动）：%s", exc)
        server = create_review_server(server_host, port, workspace)
        browser_host = "127.0.0.1" if server_host in ("", "0.0.0.0", "::") else server_host
        local_url = f"http://{browser_host}:{server.server_port}/"
        lan_requested = interaction_mode == "lan" and server_host in ("", "0.0.0.0", "::")
        lan_ip = local_lan_ip() if lan_requested else None
        lan_url = f"http://{lan_ip}:{server.server_port}/" if lan_ip else None
        if lan_requested and not lan_url:
            workspace._cleanup_session()
            server.server_close()
            raise RuntimeError("无法检测服务主机局域网 IPv4，已拒绝启动不可供局域网访问的审核地址")
        if lan_requested:
            allow_windows_firewall_port(server.server_port)
        url = lan_url or local_url
        logging.info("m 模式 Web 已启动: %s", url)
        print(f"m 模式 Web: {url}")
        if lan_url:
            logging.info("m 模式局域网访问: %s", lan_url)
            print(f"局域网访问: {lan_url}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            logging.info("m 模式 Web 手动停止")
            print("\nm 模式 Web 已停止")
        finally:
            exported = workspace.exported
            workspace._cleanup_session()
            server.server_close()
        if exported:
            logging.info("m 模式结束，输出: %s", exported.package)
    return 0


def write_reviewed_package_checklist(
    package: Path,
    output_dir: Path,
    config_path: Path,
) -> Path:
    from tempfile import TemporaryDirectory

    solution_rules = load_solution_rules(config_path)
    solution_options = load_solution_options(config_path)
    responsible_rules = load_responsible_rules(config_path)
    newkeywords = load_yaml_list(config_path, NEW_KEYWORDS_KEY, keep_empty=True)
    extra_xlsx_recognition_enabled = load_yaml_bool(config_path, EXTRA_XLSX_RECOGNITION_ENABLED_KEY, False)
    extra_xlsx_recognition_keywords = load_yaml_list(config_path, EXTRA_XLSX_RECOGNITION_KEY, keep_empty=True)
    show_algorithm_normal = load_yaml_bool(config_path, SHOW_ALGORITHM_NORMAL_KEY, False)
    checklist_image_width_enabled = load_yaml_bool(config_path, CHECKLIST_IMAGE_WIDTH_ENABLED_KEY, False)
    show_algorithm_diff_in_report = load_yaml_bool(
        config_path, SHOW_ALGORITHM_DIFF_IN_REPORT_KEY, False
    )
    point_name_red_keywords = load_yaml_list(config_path, POINT_NAME_RED_KEY)
    algo_type_labels = load_algo_type_labels(config_path)
    with TemporaryDirectory(prefix="reviewed_checklist_") as temp_name:
        session = ReviewSession(
            package,
            output_dir,
            Path(temp_name),
            config_path=config_path,
            save_problem_images=True,
            recognition_red_keywords=[],
            point_name_red_keywords=point_name_red_keywords,
            point_name_end_open=False,
            point_name_end_characters=0,
            point_name_end_character_color="",
            default_zoom=1.0,
            auto_click_times_ms=[1000],
            show_auto_click=False,
            show_mark_all_correct=False,
            show_mark_same_recognition=False,
            exit_after_export=False,
            web_hotkeys=DEFAULT_WEB_HOTKEYS.copy(),
            newkeywords=newkeywords,
            default_wrong_keywords=[],
            default_problem_keywords=[],
            extra_xlsx_recognition_enabled=extra_xlsx_recognition_enabled,
            extra_xlsx_recognition_keywords=extra_xlsx_recognition_keywords,
            show_algorithm_normal=show_algorithm_normal,
            checklist_image_width_enabled=checklist_image_width_enabled,
            algo_type_labels=algo_type_labels,
            solution_rules=solution_rules,
            solution_options=solution_options,
            responsible_rules=responsible_rules,
            show_algorithm_diff_in_report=show_algorithm_diff_in_report,
        )
        workbook_path = session._write_problem_images_workbook()
        session._write_newkeywords_report(
            report_path=workbook_path.with_suffix(".txt"),
            ensure_exists=True,
        )
        try:
            session.state_path.unlink(missing_ok=True)
        except Exception:
            logging.warning("清单生成后清理快照失败: %s", session.state_path)
        return workbook_path
