#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-annotation-overlay.py

标注页三框渲染（仅对含 detail_*.zip 的离线包生效）：
1. 小识别框（黄色细线）+ 右上角识别结果（黄色文字）
2. 推理结果大框（青色）
3. 标定框（蓝色虚线）

后端在导入包时把所有识别框渲染进内存缓存，渲染完成前不得进入标注页操作。
不含 detail_*.zip 的包行为完全不变。

用法：
    python patch-annotation-overlay.py --dry-run   # 只校验锚点
    python patch-annotation-overlay.py             # 写入并备份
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
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"


# ---------------------------------------------------------------- 后端：渲染
P_BACKEND_RENDER = '''# === patch-annotation-overlay ===
# 标注页三框：小识别框(黄) / 推理结果大框(青) / 标定框(蓝虚线)。
# 仅在包内含 detail_*.zip 时启用；无 detail 的包不走到这里。
OVERLAY_SMALL_COLOR = (255, 214, 10)
OVERLAY_OUTER_COLOR = (0, 232, 255)
OVERLAY_CALIB_COLOR = (36, 148, 255)
OVERLAY_SMALL_WIDTH = 2
OVERLAY_OUTER_WIDTH = 3
OVERLAY_CALIB_WIDTH = 3
OVERLAY_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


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
    return _detail_log_boxes(record)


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
) -> bytes:
    """把三框画到原图上并返回 JPEG 字节；record 为空时只返回底图。"""
    import io as _io

    from PIL import Image as PILImage, ImageDraw, ImageFont

    with PILImage.open(base_path) as source:
        image = source.convert("RGB")
    width, height = image.size
    draw = ImageDraw.Draw(image, "RGBA")

    if isinstance(record, dict):
        polygon = _detail_raw_points(record, algo_type)
        if polygon:
            points = [(int(point[0]), int(point[1])) for point in polygon if len(point) >= 2]
            for index in range(len(points)):
                _overlay_dashed_line(
                    draw, points[index], points[(index + 1) % len(points)],
                    OVERLAY_CALIB_COLOR, OVERLAY_CALIB_WIDTH,
                )

        outer = _detail_outer_rect(record)
        if outer:
            x1, y1 = max(1, int(outer[0])), max(1, int(outer[1]))
            x2, y2 = min(width - 2, int(outer[2])), min(height - 2, int(outer[3]))
            if x2 > x1 and y2 > y1:
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_OUTER_COLOR,
                               width=OVERLAY_OUTER_WIDTH)

        boxes = _detail_instance_boxes(record)
        if boxes:
            font_size = max(16, min(30, int(round(width / 70))))
            font = None
            for candidate in OVERLAY_FONT_CANDIDATES:
                try:
                    font = ImageFont.truetype(candidate, font_size)
                    break
                except (OSError, ValueError):
                    continue
            cjk_ready = font is not None
            if font is None:
                font = ImageFont.load_default()
            for item in boxes:
                x1, y1, x2, y2 = item["box"]
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(width - 1, x2), min(height - 1, y2)
                if x2 <= x1 or y2 <= y1:
                    continue
                draw.rectangle([x1, y1, x2, y2], outline=OVERLAY_SMALL_COLOR,
                               width=OVERLAY_SMALL_WIDTH)
                text = f'{item["name"]} {item["conf"]:.3f}' if cjk_ready else f'{item["conf"]:.3f}'
                text_width = draw.textlength(text, font=font)
                text_x, text_y = x2, y1 - 6
                if text_y - font_size < 0:
                    text_y = y1 + font_size
                if text_x - text_width < 2:
                    text_x = text_width + 4
                draw.text((text_x, text_y), text, font=font, fill=OVERLAY_SMALL_COLOR,
                          anchor="rs", stroke_width=3, stroke_fill=(0, 0, 0))

    buffer = _io.BytesIO()
    image.save(buffer, format="JPEG", quality=92, subsampling=0)
    return buffer.getvalue()


'''


# ---------------------------------------------------------------- 后端：会话
P_SESSION_INIT = '''        # === /patch-detail-iou ===
        # === patch-annotation-overlay ===
        # 含 detail_*.zip 的包：先把所有识别框渲染进内存缓存，完成后再放行标注。
        self.overlay_cache: dict[str, bytes] = {}
        self.overlay_done = 0
        self.overlay_total = 0
        self.overlay_ready = self.detail_zip is None
        self.overlay_lock = threading.Lock()
        if self.detail_zip is not None:
            try:
                self._warm_overlay_cache()
            except Exception as exc:  # 预热失败降级为按需渲染，不阻断标注
                logging.warning("识别框预渲染失败，改为按需渲染: %s", exc)
                self.overlay_ready = True
        # === /patch-annotation-overlay ===
        self.metadata = self._load_metadata()
'''


P_SESSION_METHODS = '''    # === patch-annotation-overlay ===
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
        for algo_type, image_name in targets:
            self.render_overlay(algo_type, image_name)
            self.overlay_done += 1
        self.overlay_ready = True
        logging.info("识别框预渲染完成: %d 张", self.overlay_total)

    def render_overlay(self, algo_type: str, image_name: str) -> bytes | None:
        """返回带三框的图片字节；命中缓存直接返回。"""
        key = f"{algo_type}/{image_name}"
        with self.overlay_lock:
            cached = self.overlay_cache.get(key)
        if cached is not None:
            return cached

        base: Path | None = None
        if self.detail_root is not None:
            candidate = self.detail_root / "orig_images" / algo_type / image_name
            if candidate.is_file():
                base = candidate
        if base is None:
            candidate = self.image_tree / algo_type / image_name
            if candidate.is_file():
                base = candidate
        if base is None:
            return None

        record = self._lookup_detail_record(algo_type, image_name)
        payload = render_overlay_image(base, record, algo_type)
        with self.overlay_lock:
            self.overlay_cache[key] = payload
        return payload
    # === /patch-annotation-overlay ===

'''


P_STATE_FIELDS = '''                "detailRawAvailable": bool(
                    self.detail_root is not None
                    and (self.detail_root / "orig_images").is_dir()
                ),
                # === patch-annotation-overlay ===
                # 含 detail_*.zip 的包：识别框渲染未完成前，前端禁止进入标注操作
                "overlayEnabled": self.detail_zip is not None,
                "overlayReady": bool(self.overlay_ready),
                "overlayDone": int(self.overlay_done),
                "overlayTotal": int(self.overlay_total),
                # === /patch-annotation-overlay ===
            }
'''


P_ROUTE = '''        if parsed.path.startswith("/api/calib_image/"):
            self.serve_calib_image(parsed.path)
            return
        # === patch-annotation-overlay ===
        if parsed.path.startswith("/api/overlay_image/"):
            self.serve_overlay_image(parsed.path)
            return
        # === /patch-annotation-overlay ===
'''


P_SERVE = '''    def serve_overlay_image(self, path: str) -> None:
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
        payload = session.render_overlay(algo_type, image_name)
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
'''


# ---------------------------------------------------------------- 前端
P_JS_HELPERS = '''    const $ = (id) => document.getElementById(id);

    // === patch-annotation-overlay ===
    // 含 detail_*.zip 的包：识别框未渲染完时用全屏遮罩挡住所有标注操作。
    function ensureOverlayMask() {
      let mask = $("overlayMask");
      if (mask) return mask;
      mask = document.createElement("div");
      mask.id = "overlayMask";
      mask.style.cssText = [
        "position:fixed", "inset:0", "z-index:9999", "display:none",
        "flex-direction:column", "align-items:center", "justify-content:center",
        "gap:14px", "background:rgba(0,0,0,.62)", "color:#fff", "font-size:15px"
      ].join(";");
      mask.innerHTML = [
        '<div style="width:34px;height:34px;border:3px solid rgba(255,255,255,.28);',
        'border-top-color:#ffd60a;border-radius:50%;animation:overlaySpin 1s linear infinite"></div>',
        '<div id="overlayMaskText">正在渲染识别框...</div>',
        '<style>@keyframes overlaySpin{to{transform:rotate(360deg)}}</style>'
      ].join("");
      document.body.appendChild(mask);
      return mask;
    }

    function syncOverlayMask() {
      const mask = ensureOverlayMask();
      const waiting = app.overlayEnabled === true && app.overlayReady !== true;
      mask.style.display = waiting ? "flex" : "none";
      if (!waiting) return;
      const text = $("overlayMaskText");
      if (text) {
        text.textContent = app.overlayTotal > 0
          ? `正在渲染识别框 ${app.overlayDone}/${app.overlayTotal}...`
          : "正在渲染识别框...";
      }
      if (!app.overlayPolling) {
        app.overlayPolling = setInterval(async () => {
          try {
            const response = await fetch("/api/state");
            const state = await response.json();
            app.overlayReady = state.overlayReady === true;
            app.overlayDone = Number(state.overlayDone || 0);
            app.overlayTotal = Number(state.overlayTotal || 0);
          } catch (error) {
            return;
          }
          syncOverlayMask();
          if (app.overlayReady) {
            clearInterval(app.overlayPolling);
            app.overlayPolling = null;
            if (currentCategory()) render();
          }
        }, 800);
      }
    }
    // === /patch-annotation-overlay ===
'''


P_APP_DEFAULTS = '''      drawCalibByDefault: false,
      // === patch-annotation-overlay ===
      overlayEnabled: false,
      overlayReady: true,
      overlayDone: 0,
      overlayTotal: 0,
      overlayPolling: null,
      // === /patch-annotation-overlay ===
'''


P_APPLY_STATE = '''      app.detailAvailable = state.detailAvailable === true;
      app.detailRawAvailable = state.detailRawAvailable === true;
      // === patch-annotation-overlay ===
      app.overlayEnabled = state.overlayEnabled === true;
      app.overlayReady = state.overlayReady !== false;
      app.overlayDone = Number(state.overlayDone || 0);
      app.overlayTotal = Number(state.overlayTotal || 0);
      syncOverlayMask();
      // === /patch-annotation-overlay ===
'''


P_RENDER_SRC = '''      const btn = $("toggleCalibButton");
      if (btn && !btn.hidden && btn.dataset.mode === "calib") {
         baseSrc = `/api/calib_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;
      }
      // === patch-annotation-overlay ===
      // 含 detail_*.zip 的包：默认主图改用服务端预渲染的三框图（小框/大框/标定框）。
      // 用户显式切到「绘制标定框」时仍以标定图优先。
      if (app.overlayEnabled && app.overlayReady && (!btn || btn.hidden || btn.dataset.mode !== "calib")) {
         baseSrc = `/api/overlay_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;
      }
      // === /patch-annotation-overlay ===
'''


P_KEYDOWN = '''    document.addEventListener("keydown", event => {
      // === patch-annotation-overlay ===
      // 识别框未渲染完：标注快捷键一律不响应
      if (app.overlayEnabled === true && app.overlayReady !== true) return;
      // === /patch-annotation-overlay ===
      const tagName = event.target?.tagName;
      if (tagName === "INPUT" || tagName === "SELECT" || tagName === "TEXTAREA" || app.saving) return;
'''


P_START_BUTTON = '''    startButton.addEventListener("click", async () => {
      // === patch-annotation-overlay ===
      // 含 detail_*.zip 的包：识别框全部渲染完才允许进入标注页。
      if (app.overlayEnabled && !app.overlayReady) {
        const label = startButton.textContent;
        startButton.disabled = true;
        let failures = 0;
        while (app.overlayEnabled && !app.overlayReady && failures < 30) {
          startButton.textContent = app.overlayTotal > 0
            ? `渲染识别框 ${app.overlayDone}/${app.overlayTotal}...`
            : "准备识别框...";
          await new Promise(resolve => setTimeout(resolve, 500));
          try {
            const response = await fetch("/api/state");
            const state = await response.json();
            app.overlayReady = state.overlayReady === true;
            app.overlayDone = Number(state.overlayDone || 0);
            app.overlayTotal = Number(state.overlayTotal || 0);
          } catch (error) {
            failures += 1;
          }
        }
        startButton.disabled = false;
        startButton.textContent = label;
      }
      // === /patch-annotation-overlay ===
      window.location.href = "/";
    });
'''


PATCHES = [
    {
        "label": "后端 · 三框渲染函数",
        "func": None,
        "expect": 1,
        "skip_if": "def _detail_instance_boxes(",
        "old": "def _detail_result_polygons(record: dict[str, Any]) -> list[Any]:\n",
        "new": P_BACKEND_RENDER + "def _detail_result_polygons(record: dict[str, Any]) -> list[Any]:\n",
    },
    {
        "label": "后端 · 会话初始化 + 预热",
        "func": None,
        "expect": 1,
        "old": "        # === /patch-detail-iou ===\n        self.metadata = self._load_metadata()\n",
        "new": P_SESSION_INIT,
    },
    {
        "label": "后端 · 预热与渲染方法",
        "func": None,
        "expect": 1,
        "skip_if": "def _warm_overlay_cache(",
        "old": "    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:\n",
        "new": P_SESSION_METHODS + "    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:\n",
    },
    {
        "label": "后端 · state 暴露渲染进度",
        "func": None,
        "expect": 1,
        "old": '                "detailRawAvailable": bool(\n'
               '                    self.detail_root is not None\n'
               '                    and (self.detail_root / "orig_images").is_dir()\n'
               '                ),\n'
               '            }\n',
        "new": P_STATE_FIELDS,
    },
    {
        "label": "后端 · 新增 overlay 路由",
        "func": None,
        "expect": 1,
        "old": '        if parsed.path.startswith("/api/calib_image/"):\n'
               '            self.serve_calib_image(parsed.path)\n'
               '            return\n',
        "new": P_ROUTE,
    },
    {
        "label": "后端 · serve_overlay_image",
        "func": None,
        "expect": 1,
        "skip_if": "def serve_overlay_image(",
        "old": "    def serve_image(self, path: str) -> None:\n",
        "new": P_SERVE,
    },
    {
        "label": "前端 · 遮罩与轮询",
        "func": None,
        "expect": 1,
        "old": '    const $ = (id) => document.getElementById(id);\n',
        "new": P_JS_HELPERS,
    },
    {
        "label": "前端 · app 默认字段",
        "func": None,
        "expect": 1,
        "skip_if": "overlayEnabled: false,",
        "old": "      drawCalibByDefault: false,\n",
        "new": P_APP_DEFAULTS,
    },
    {
        "label": "前端 · applyState 读取进度",
        "func": None,
        "expect": 1,
        "skip_if": "app.overlayEnabled = state.overlayEnabled === true;",
        "old": '      app.detailAvailable = state.detailAvailable === true;\n'
               '      app.detailRawAvailable = state.detailRawAvailable === true;\n',
        "new": P_APPLY_STATE,
    },
    {
        "label": "前端 · 主图改用三框图",
        "func": None,
        "expect": 1,
        "old": '      const btn = $("toggleCalibButton");\n'
               '      if (btn && !btn.hidden && btn.dataset.mode === "calib") {\n'
               '         baseSrc = `/api/calib_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;\n'
               '      }\n',
        "new": P_RENDER_SRC,
    },
    {
        "label": "前端 · 快捷键拦截",
        "func": None,
        "expect": 1,
        "old": '    document.addEventListener("keydown", event => {\n'
               '      const tagName = event.target?.tagName;\n'
               '      if (tagName === "INPUT" || tagName === "SELECT" || tagName === "TEXTAREA" || app.saving) return;\n',
        "new": P_KEYDOWN,
    },
    {
        "label": "前端 · 进入标注页前等待渲染",
        "func": None,
        "expect": 1,
        "old": '    startButton.addEventListener("click", () => {\n'
               '      window.location.href = "/";\n'
               '    });\n',
        "new": P_START_BUTTON,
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


def main() -> int:
    parser = argparse.ArgumentParser(description="标注页三框渲染补丁")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    applied = skipped = errors = 0
    for patch in PATCHES:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        sentinel = patch["new"].strip().splitlines()[-1].strip()
        if sentinel and sentinel in text and patch["old"].strip() not in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        if find_matches(text, patch["new"]):
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        applied += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁锚点不匹配，未写入")
        return 1
    if applied == 0:
        print("[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("[DRY] 全部匹配通过，未写入")
        return 0

    backup(INTERACTIVE)
    write_raw(INTERACTIVE, text, has_bom, has_crlf)
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
