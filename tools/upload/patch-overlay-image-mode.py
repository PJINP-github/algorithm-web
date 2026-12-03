#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-image-mode.py

给标注页主图加「模式」，并把新默认模式定为 default。

模式（写在各 config-*.yaml 的 Annotation_Image_Mode）：

  default —— 底图用 image_result_*.zip 的平台渲染图（OpenCV 已画好推理框），
             先按倍数「适当放大」，再叠加黄色小目标框（序号+状态+置信度）。
             平台图本身带推理结果框，所以不再重复画青色大框/蓝色标定框。
  overlay —— 保留上一版行为：底图用 detail 包内原图，叠加
             小目标框(黄) / 推理大框(青) / 标定框(蓝虚线) 三层。
  plain   —— 同 default 底图，但不画任何识别框。

改动：
  1. 模块级：OVERLAY_MODES / _overlay_normalize_mode / _overlay_image_size
  2. render_overlay_image(..., mode, scale, max_width)：先放大底图，再按比例画框；
     default 模式只画黄色小框
  3. ReviewSession.__init__：从 config 读 Annotation_Image_Mode / _Zoom / _Max_Width
  4. render_overlay(..., mode=None)：按模式选底图（default→image/，overlay→orig_images），
     缓存键带上模式与倍数
  5. state() 下发 imageMode / imageZoom，前端 app 记住
  6. serve_overlay_image 支持 ?mode=default|overlay|plain（?plain=1 仍兼容）
  7. 前端：主图 URL 带 mode；右上按钮改为模式轮换 默认→原图三框→无框
  8. config-1/2/3.yaml 写入三个配置项（默认 default / 1.5x / 上限 2880）

用法：
    python patch-overlay-image-mode.py --dry-run
    python patch-overlay-image-mode.py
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

CONFIG_BLOCK = """
# === patch-overlay-image-mode ===
# 标注页主图模式（仅对含 detail_*.zip 的离线包生效）：
#   default —— 底图用 image_result_*.zip 的平台渲染图，放大后叠加黄色小目标框
#   overlay —— 底图用 detail 包内原图，叠加小目标框 + 推理大框 + 标定框（默认）
#   plain   —— 同 default 底图，但不画任何识别框
Annotation_Image_Mode: overlay
# default 模式的放大倍数（1 = 不放大）；底图与框一起放大，坐标不变形。
Annotation_Image_Zoom: 1.5
# default 模式输出图的最大宽度（像素），用于控制内存占用与图片体积。
Annotation_Image_Max_Width: 2880
# === /patch-overlay-image-mode ===
"""

PATCHES = [
    {
        "label": "模块级：模式常量与缩放辅助函数",
        "expect": 1,
        "skip_if": "OVERLAY_MODE_DEFAULT = ",
        "old": (
            "def _detail_instance_boxes(record: dict[str, Any]) -> list[dict[str, Any]]:\n"
            '    """模型推理的逐个小目标框。\n'
        ),
        "new": (
            "# === patch-overlay-image-mode ===\n"
            "# config-*.yaml 的 Annotation_Image_Mode：标注页主图怎么出图。\n"
            "#   default —— 底图取 image_result_*.zip 的平台渲染图（OpenCV 已画好推理框），\n"
            "#              先适当放大，再叠加黄色小目标框（序号+状态+置信度）\n"
            "#   overlay —— 底图取 detail 包内原图，叠加小目标框/推理大框/标定框三层\n"
            "#   plain   —— 同 default 底图，但不画任何识别框\n"
            'OVERLAY_MODES = ("default", "overlay", "plain")\n'
            'OVERLAY_MODE_DEFAULT = "overlay"\n'
            'OVERLAY_MODE_ALIASES = {\n'
            '    "platform": "default",\n'
            '    "result": "default",\n'
            '    "orig": "overlay",\n'
            '    "raw": "plain",\n'
            "}\n"
            "OVERLAY_ZOOM_DEFAULT = 1.5\n"
            "OVERLAY_MAX_WIDTH_DEFAULT = 2880\n"
            "\n"
            "\n"
            "def _overlay_normalize_mode(value: Any) -> str:\n"
            "    text = str(value or \"\").strip().lower()\n"
            "    text = OVERLAY_MODE_ALIASES.get(text, text)\n"
            "    return text if text in OVERLAY_MODES else OVERLAY_MODE_DEFAULT\n"
            "\n"
            "\n"
            "def _overlay_image_size(path: Path) -> tuple[int, int]:\n"
            '    """只读文件头取尺寸，避免为算缩放把整张图完整解码两遍。"""\n'
            "    try:\n"
            "        from PIL import Image as PILImage\n"
            "\n"
            "        with PILImage.open(path) as source:\n"
            "            return source.size\n"
            "    except Exception:\n"
            "        return (0, 0)\n"
            "\n"
            "\n"
            "# === /patch-overlay-image-mode ===\n"
            "def _detail_instance_boxes(record: dict[str, Any]) -> list[dict[str, Any]]:\n"
            '    """模型推理的逐个小目标框。\n'
        ),
    },
    {
        "label": "render_overlay_image：先放大底图再画框（支持 mode）",
        "expect": 1,
        "skip_if": "mode: str = \"overlay\",\n    scale: float = 1.0,",
        "old": (
            "def render_overlay_image(\n"
            "    base_path: Path,\n"
            "    record: dict[str, Any] | None,\n"
            "    algo_type: str,\n"
            ") -> bytes:\n"
            '    """把三框画到原图上并返回 JPEG 字节；record 为空时只返回底图。"""\n'
            "    import io as _io\n"
            "\n"
            "    from PIL import Image as PILImage, ImageDraw, ImageFont\n"
            "\n"
            "    with PILImage.open(base_path) as source:\n"
            '        image = source.convert("RGB")\n'
            "    width, height = image.size\n"
            '    draw = ImageDraw.Draw(image, "RGBA")\n'
            "\n"
            "    if isinstance(record, dict):\n"
            "        polygon = _detail_raw_points(record, algo_type)\n"
            "        if polygon:\n"
        ),
        "new": (
            "def render_overlay_image(\n"
            "    base_path: Path,\n"
            "    record: dict[str, Any] | None,\n"
            "    algo_type: str,\n"
            '    mode: str = "overlay",\n'
            "    scale: float = 1.0,\n"
            "    max_width: int = 0,\n"
            ") -> bytes:\n"
            '    """按模式把识别框画到底图上，返回 JPEG 字节。\n'
            "\n"
            "    mode=default：底图是 image_result 平台渲染图，先放大 scale 倍，只画黄色小框；\n"
            "    mode=overlay：底图是 detail 原图，画小框/大框/标定框三层；\n"
            "    record 为空时只返回（可能已放大的）底图。\n"
            '    """\n'
            "    import io as _io\n"
            "\n"
            "    from PIL import Image as PILImage, ImageDraw, ImageFont\n"
            "\n"
            "    mode = _overlay_normalize_mode(mode)\n"
            "    with PILImage.open(base_path) as source:\n"
            '        image = source.convert("RGB")\n'
            "    source_width, source_height = image.size\n"
            '    factor = float(scale) if mode == "default" else 1.0\n'
            "    if factor <= 0:\n"
            "        factor = 1.0\n"
            "    if max_width and source_width and source_width * factor > max_width:\n"
            "        factor = max_width / source_width\n"
            "    if abs(factor - 1.0) > 1e-6 and source_width and source_height:\n"
            "        image = image.resize(\n"
            "            (\n"
            "                max(1, int(round(source_width * factor))),\n"
            "                max(1, int(round(source_height * factor))),\n"
            "            ),\n"
            "            PILImage.LANCZOS,\n"
            "        )\n"
            "    width, height = image.size\n"
            "    factor = width / source_width if source_width else 1.0\n"
            '    draw = ImageDraw.Draw(image, "RGBA")\n'
            "\n"
            "    if isinstance(record, dict):\n"
            "        polygon = _detail_raw_points(record, algo_type)\n"
            '        if polygon and mode == "overlay":\n'
        ),
    },
    {
        "label": "标定框坐标随缩放倍数换算",
        "expect": 1,
        "skip_if": "int(round(point[0] * factor))",
        "old": (
            "            points = [(int(point[0]), int(point[1])) for point in polygon if len(point) >= 2]\n"
        ),
        "new": (
            "            points = [\n"
            "                (int(round(point[0] * factor)), int(round(point[1] * factor)))\n"
            "                for point in polygon\n"
            "                if len(point) >= 2\n"
            "            ]\n"
        ),
    },
    {
        "label": "推理大框仅 overlay 模式绘制并随缩放换算",
        "expect": 1,
        "skip_if": "if outer and mode == \"overlay\":",
        "old": (
            "        outer = _detail_outer_rect(record)\n"
            "        if outer:\n"
            "            x1, y1 = max(1, int(outer[0])), max(1, int(outer[1]))\n"
            "            x2, y2 = min(width - 2, int(outer[2])), min(height - 2, int(outer[3]))\n"
        ),
        "new": (
            "        outer = _detail_outer_rect(record)\n"
            '        if outer and mode == "overlay":\n'
            "            x1 = max(1, int(round(outer[0] * factor)))\n"
            "            y1 = max(1, int(round(outer[1] * factor)))\n"
            "            x2 = min(width - 2, int(round(outer[2] * factor)))\n"
            "            y2 = min(height - 2, int(round(outer[3] * factor)))\n"
        ),
    },
    {
        "label": "标签字号上限放宽（放大后保持视觉比例）",
        "expect": 1,
        "skip_if": "min(64, int(round(width / 70)))",
        "old": "            font_size = max(16, min(30, int(round(width / 70))))\n",
        "new": "            font_size = max(16, min(64, int(round(width / 70))))\n",
    },
    {
        "label": "小目标框坐标随缩放倍数换算",
        "expect": 1,
        "skip_if": "bx1, by1, bx2, by2 = item[\"box\"]",
        "old": (
            '                x1, y1, x2, y2 = item["box"]\n'
            "                x1, y1 = max(0, x1), max(0, y1)\n"
            "                x2, y2 = min(width - 1, x2), min(height - 1, y2)\n"
        ),
        "new": (
            '                bx1, by1, bx2, by2 = item["box"]\n'
            "                x1 = max(0, int(round(bx1 * factor)))\n"
            "                y1 = max(0, int(round(by1 * factor)))\n"
            "                x2 = min(width - 1, int(round(bx2 * factor)))\n"
            "                y2 = min(height - 1, int(round(by2 * factor)))\n"
        ),
    },
    {
        "label": "ReviewSession.__init__：读 config 的模式与放大倍数",
        "expect": 1,
        "skip_if": "self.image_mode = _overlay_normalize_mode(",
        "old": (
            "        self.overlay_ready = self.detail_zip is None\n"
            "        self.overlay_lock = threading.Lock()\n"
        ),
        "new": (
            "        self.overlay_ready = self.detail_zip is None\n"
            "        self.overlay_lock = threading.Lock()\n"
            "        # === patch-overlay-image-mode ===\n"
            "        # 主图模式与放大倍数（config-*.yaml）；default 用 image_result 平台图。\n"
            "        self.image_mode = _overlay_normalize_mode(\n"
            '            load_yaml_scalar(self.config_path, "Annotation_Image_Mode", OVERLAY_MODE_DEFAULT)\n'
            "        )\n"
            "        try:\n"
            "            self.image_zoom = float(\n"
            '                load_yaml_scalar(self.config_path, "Annotation_Image_Zoom", str(OVERLAY_ZOOM_DEFAULT))\n'
            "            )\n"
            "        except (TypeError, ValueError):\n"
            "            self.image_zoom = OVERLAY_ZOOM_DEFAULT\n"
            "        if self.image_zoom <= 0:\n"
            "            self.image_zoom = 1.0\n"
            "        try:\n"
            "            self.image_max_width = int(\n"
            "                float(\n"
            "                    load_yaml_scalar(\n"
            '                        self.config_path, "Annotation_Image_Max_Width", str(OVERLAY_MAX_WIDTH_DEFAULT)\n'
            "                    )\n"
            "                )\n"
            "            )\n"
            "        except (TypeError, ValueError):\n"
            "            self.image_max_width = OVERLAY_MAX_WIDTH_DEFAULT\n"
            "        logging.info(\n"
            '            "识别框图模式: %s（放大 %.2fx，宽度上限 %d）",\n'
            "            self.image_mode,\n"
            "            self.image_zoom,\n"
            "            self.image_max_width,\n"
            "        )\n"
            "        # === /patch-overlay-image-mode ===\n"
        ),
    },
    {
        "label": "render_overlay：按模式选底图与缩放并缓存",
        "expect": 1,
        "skip_if": "active = _overlay_normalize_mode(",
        "old": (
            "    def render_overlay(self, algo_type: str, image_name: str, plain: bool = False) -> bytes | None:\n"
            '        """返回带三框的图片字节；plain=True 返回同一底图但不画框。"""\n'
            '        key = f"{algo_type}/{image_name}" + ("|plain" if plain else "")\n'
            "        with self.overlay_lock:\n"
            "            cached = self.overlay_cache.get(key)\n"
            "        if cached is not None:\n"
            "            return cached\n"
            "\n"
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        base: Path | None = None\n"
            "        # patch-overlay-calib-conflict: plain 也要用 orig_images 原图（无框版），\n"
            "        # 只有「查不到记录」时才退回平台渲染图，避免出现干净图无标注的退化。\n"
            "        if self.detail_root is not None and (plain or record is not None):\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            candidate = self.image_tree / algo_type / image_name\n"
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        payload = render_overlay_image(base, None if plain else record, algo_type)\n"
            "        with self.overlay_lock:\n"
            "            self.overlay_cache[key] = payload\n"
            "        return payload\n"
        ),
        "new": (
            "    def render_overlay(\n"
            "        self,\n"
            "        algo_type: str,\n"
            "        image_name: str,\n"
            "        plain: bool = False,\n"
            "        mode: str | None = None,\n"
            "    ) -> bytes | None:\n"
            '        """按模式返回主图字节。\n'
            "\n"
            "        mode=None 用 config 的 Annotation_Image_Mode；plain=True 等价 mode=plain。\n"
            "        default 用 image_result 平台图放大后只画黄框；overlay 用 detail 原图画三层框。\n"
            '        """\n'
            "        active = _overlay_normalize_mode(\n"
            "            mode if mode is not None else getattr(self, \"image_mode\", OVERLAY_MODE_DEFAULT)\n"
            "        )\n"
            '        if plain:\n'
            '            active = "plain"\n'
            "        zoom = float(getattr(self, \"image_zoom\", OVERLAY_ZOOM_DEFAULT) or 1.0)\n"
            "        max_width = int(getattr(self, \"image_max_width\", OVERLAY_MAX_WIDTH_DEFAULT) or 0)\n"
            '        key = f"{algo_type}/{image_name}|{active}|{zoom:.3f}|{max_width}"\n'
            "\n"
            "        with self.overlay_lock:\n"
            "            cached = self.overlay_cache.get(key)\n"
            "        if cached is not None:\n"
            "            return cached\n"
            "\n"
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        platform_image = self.image_tree / algo_type / image_name\n"
            "        orig_image: Path | None = None\n"
            "        if self.detail_root is not None:\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                orig_image = candidate\n"
            "\n"
            "        # default/plain 用 image_result 的平台渲染图（OpenCV 已画好推理框），\n"
            "        # overlay 用 detail 包内原图；缺哪个退回另一个，都不存在就返回 None。\n"
            '        if active == "overlay":\n'
            "            ordered = [orig_image, platform_image]\n"
            "        else:\n"
            "            ordered = [platform_image, orig_image]\n"
            "        base = next((path for path in ordered if path is not None and path.is_file()), None)\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        scale = 1.0\n"
            '        if active == "default":\n'
            "            # 框坐标与 orig_images 同一坐标系：底图尺寸不一致时先归一到同一坐标系，\n"
            "            # 再乘配置的放大倍数，最后按输出宽度上限收敛。\n"
            "            if orig_image is not None and base != orig_image:\n"
            "                base_width = _overlay_image_size(base)[0]\n"
            "                ref_width = _overlay_image_size(orig_image)[0]\n"
            "                ratio = (ref_width / base_width) if base_width else 1.0\n"
            "                scale = zoom * ratio if ratio > 0 else zoom\n"
            "            else:\n"
            "                scale = zoom\n"
            "            if max_width:\n"
            "                base_width = _overlay_image_size(base)[0]\n"
            "                if base_width and base_width * scale > max_width:\n"
            "                    scale = max_width / base_width\n"
            "\n"
            "        payload = render_overlay_image(\n"
            "            base,\n"
            '            None if active == "plain" else record,\n'
            "            algo_type,\n"
            "            mode=active,\n"
            "            scale=scale,\n"
            "            max_width=max_width,\n"
            "        )\n"
            "        with self.overlay_lock:\n"
            "            self.overlay_cache[key] = payload\n"
            "        return payload\n"
        ),
    },
    {
        "label": "state：下发主图模式与放大倍数",
        "expect": 1,
        "skip_if": '"imageMode": self.image_mode,',
        "old": (
            '                "overlayDone": int(self.overlay_done),\n'
            '                "overlayTotal": int(self.overlay_total),\n'
            "                # === /patch-annotation-overlay ===\n"
        ),
        "new": (
            '                "overlayDone": int(self.overlay_done),\n'
            '                "overlayTotal": int(self.overlay_total),\n'
            "                # === patch-overlay-image-mode ===\n"
            "                # default=平台渲染图放大+黄框；overlay=原图+三层框；plain=无框\n"
            '                "imageMode": self.image_mode,\n'
            '                "imageZoom": float(self.image_zoom),\n'
            "                # === /patch-overlay-image-mode ===\n"
            "                # === /patch-annotation-overlay ===\n"
        ),
    },
    {
        "label": "serve_overlay_image：支持 ?mode= 参数",
        "expect": 1,
        "skip_if": 'str((query.get("mode") or [""])[0]).strip().lower() or None',
        "old": (
            "        # patch-overlay-calib-conflict: ?plain=1 返回同一底图但不画框\n"
            "        plain = False\n"
            "        try:\n"
            "            from urllib.parse import parse_qs, urlparse\n"
            "\n"
            "            query = parse_qs(urlparse(self.path).query)\n"
            '            plain = str((query.get("plain") or ["0"])[0]).lower() in ("1", "true", "yes", "on")\n'
            "        except Exception:\n"
            "            plain = False\n"
            "        payload = session.render_overlay(algo_type, image_name, plain)\n"
        ),
        "new": (
            "        # patch-overlay-image-mode: ?mode=default|overlay|plain；?plain=1 仍兼容\n"
            "        plain = False\n"
            "        mode = None\n"
            "        try:\n"
            "            from urllib.parse import parse_qs, urlparse\n"
            "\n"
            "            query = parse_qs(urlparse(self.path).query)\n"
            '            plain = str((query.get("plain") or ["0"])[0]).lower() in ("1", "true", "yes", "on")\n'
            '            mode = str((query.get("mode") or [""])[0]).strip().lower() or None\n'
            "        except Exception:\n"
            "            plain = False\n"
            "            mode = None\n"
            "        payload = session.render_overlay(algo_type, image_name, plain, mode)\n"
        ),
    },
    {
        "label": "前端 app：overlayPlain → imageMode",
        "expect": 1,
        "skip_if": "imageMode: \"default\",",
        "old": (
            "      // patch-overlay-calib-conflict: 「隐藏识别框」开关（true=取无框图）\n"
            "      overlayPlain: false,\n"
        ),
        "new": (
            "      // patch-overlay-image-mode: 主图模式 default/overlay/plain（初值来自 state）\n"
            '      imageMode: "default",\n'
        ),
    },
    {
        "label": "applyState：读 imageMode",
        "expect": 1,
        "skip_if": "app.imageMode = String(state.imageMode",
        "old": (
            "      app.overlayTotal = Number(state.overlayTotal || 0);\n"
            "      syncOverlayMask();\n"
        ),
        "new": (
            "      app.overlayTotal = Number(state.overlayTotal || 0);\n"
            "      // patch-overlay-image-mode: 主图模式由 config 的 Annotation_Image_Mode 决定\n"
            '      app.imageMode = String(state.imageMode || "default");\n'
            "      app.imageZoom = Number(state.imageZoom || 1);\n"
            "      syncOverlayMask();\n"
        ),
    },
    {
        "label": "前端：模式轮换表与文案",
        "expect": 1,
        "skip_if": "OVERLAY_MODE_CYCLE",
        "old": "    function render() {\n",
        "new": (
            "    // === patch-overlay-image-mode ===\n"
            "    // 主图模式轮换：default（平台图+放大+黄框）→ overlay（原图+三层框）→ plain（无框）\n"
            "    const OVERLAY_MODE_CYCLE = [\"default\", \"overlay\", \"plain\"];\n"
            "    const OVERLAY_MODE_TEXT = {\n"
            '      default: "主图：默认",\n'
            '      overlay: "主图：原图三框",\n'
            '      plain: "主图：无框",\n'
            "    };\n"
            "    function overlayModeLabel(mode) {\n"
            "      return OVERLAY_MODE_TEXT[mode] || OVERLAY_MODE_TEXT.default;\n"
            "    }\n"
            "    // === /patch-overlay-image-mode ===\n"
            "    function render() {\n"
        ),
    },
    {
        "label": "前端 render：主图 URL 带 mode",
        "expect": 1,
        "skip_if": "baseSrc = `${overlayUrl}?mode=",
        "old": (
            "      if (overlayOn) {\n"
            "         baseSrc = app.overlayPlain === true ? `${overlayUrl}?plain=1` : overlayUrl;\n"
            "      }\n"
        ),
        "new": (
            "      if (overlayOn) {\n"
            "         baseSrc = `${overlayUrl}?mode=${encodeURIComponent(app.imageMode || \"default\")}`;\n"
            "      }\n"
        ),
    },
    {
        "label": "前端按钮：文案按当前模式显示",
        "expect": 1,
        "skip_if": "btn.textContent = overlayModeLabel(app.imageMode);",
        "old": (
            "          if (app.overlayEnabled === true && app.overlayReady === true) {\n"
            '            btn.dataset.mode = "overlay";\n'
            '            btn.textContent = app.overlayPlain === true ? "显示识别框" : "隐藏识别框";\n'
            "          } else {\n"
        ),
        "new": (
            "          if (app.overlayEnabled === true && app.overlayReady === true) {\n"
            '            btn.dataset.mode = "overlay";\n'
            "            btn.textContent = overlayModeLabel(app.imageMode);\n"
            "          } else {\n"
        ),
    },
    {
        "label": "前端按钮：点击轮换三种模式",
        "expect": 1,
        "skip_if": "const at = OVERLAY_MODE_CYCLE.indexOf(app.imageMode);",
        "old": (
            '      if (btn.dataset.mode === "overlay") {\n'
            "        app.overlayPlain = app.overlayPlain !== true;\n"
            '        btn.textContent = app.overlayPlain ? "显示识别框" : "隐藏识别框";\n'
            "        const base = `/api/overlay_image/${encodeURIComponent(category.algoType)}/"
            "${encodeURIComponent(item.imageName)}`;\n"
            "        const next = app.overlayPlain ? `${base}?plain=1` : base;\n"
            "        image.dataset.baseSrc = next;\n"
            '        image.src = `${next}${next.indexOf("?") >= 0 ? "&" : "?"}t=${Date.now()}`;\n'
            "        return;\n"
            "      }\n"
        ),
        "new": (
            '      if (btn.dataset.mode === "overlay") {\n'
            "        const at = OVERLAY_MODE_CYCLE.indexOf(app.imageMode);\n"
            "        app.imageMode = OVERLAY_MODE_CYCLE[(at + 1) % OVERLAY_MODE_CYCLE.length];\n"
            "        btn.textContent = overlayModeLabel(app.imageMode);\n"
            "        const base = `/api/overlay_image/${encodeURIComponent(category.algoType)}/"
            "${encodeURIComponent(item.imageName)}`;\n"
            "        const next = `${base}?mode=${encodeURIComponent(app.imageMode)}`;\n"
            "        image.dataset.baseSrc = next;\n"
            '        image.src = `${next}&t=${Date.now()}`;\n'
            "        return;\n"
            "      }\n"
        ),
    },
    {
        "label": "前端：按钮文案（plain 实为平台渲染图，非「无框」）",
        "expect": 1,
        "skip_if": 'default: "主图：平台+黄框",',
        "old": (
            "    const OVERLAY_MODE_TEXT = {\n"
            '      default: "主图：默认",\n'
            '      overlay: "主图：原图三框",\n'
            '      plain: "主图：无框",\n'
            "    };\n"
        ),
        "new": (
            "    const OVERLAY_MODE_TEXT = {\n"
            '      default: "主图：平台+黄框",\n'
            '      overlay: "主图：原图三框",\n'
            '      plain: "主图：平台图",\n'
            "    };\n"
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
    """行级宽松匹配（忽略行尾空白），返回字符区间。"""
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
    print(f"\n[FILE] {path}")
    if not path.is_file():
        print("[ERROR] 文件不存在")
        return 1
    text, has_bom, has_crlf = read_raw(path)
    applied = skipped = errors = 0
    for patch in patches:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        applied += 1
    if errors:
        return 1
    if applied:
        pending.append((path, text, has_bom, has_crlf))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="标注页主图模式（default/overlay/plain）")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    pending: list = []
    errors = apply_patches(INTERACTIVE, PATCHES, args.dry_run, pending)

    config_patch = [
        {
            "label": "config: 写入 Annotation_Image_Mode / Zoom / Max_Width",
            "expect": 1,
            "skip_if": "Annotation_Image_Mode:",
            "old": "# === /patch-draw-calib-default ===\n",
            "new": "# === /patch-draw-calib-default ===\n" + CONFIG_BLOCK,
        }
    ]
    for config_path in CONFIGS:
        errors += apply_patches(config_path, config_patch, args.dry_run, pending)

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
