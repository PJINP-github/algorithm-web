# -*- coding: utf-8 -*-
"""Offline_Package_Organization 审核页三栏工作台 + 标定 + 推理 + 类别过滤 + 问题图片跳转。

本次修复：
1. 点标定的前端 UI 改为极小圆点（4px），不再使用气泡遮挡图像，数值改为悬浮显示。
2. 后端渲染到图像上的点改为半径 2px 的小圆，缩小文字，避免过度遮挡算法框。
"""
from __future__ import annotations

import shutil
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
INTERACTIVE = MODEL / "interactive_mode.py"
EXPORT_CFG = MODEL / "export_algorithm_config.py"
ENGINE = ROOT / "model" / "trueno3_src-master-0.0.10" / "local_inference" / "engine.py"
BRIDGE = ROOT / "model" / "trueno3_src-master-0.0.10" / "portal_bridge.py"
AUTHORITY = ROOT / "model" / "authority.yaml"
BACKUP = ROOT / "tools" / "upload" / f".backup-review-workbench-{datetime.now():%Y%m%d-%H%M%S}"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="")


def backup(path: Path) -> None:
    target = BACKUP / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)


def apply_patches(path: Path, patches: list[tuple]) -> None:
    text = read_text(path)
    original = text
    for patch in patches:
        if len(patch) != 3:
            print(f"[ERROR] {path.name}: 补丁格式错误，长度 {len(patch)}，已跳过")
            continue
        label, old, new = patch
        if isinstance(old, re.Pattern):
            if new in text:
                print(f"[SKIP] {path.name} :: {label}")
                continue
            new_text, count = old.subn(new, text, count=1)
            if count == 0:
                print(f"[WARN] {path.name} :: {label}: regex 命中 0 次，跳过")
                continue
            text = new_text
            print(f"[OK] {path.name} :: {label}")
        else:
            if new in text:
                print(f"[SKIP] {path.name} :: {label}")
                continue
            count = text.count(old)
            if count != 1:
                print(f"[WARN] {path.name} :: {label}: old 命中 {count} 次，跳过")
                continue
            text = text.replace(old, new, 1)
            print(f"[OK] {path.name} :: {label}")
    if text != original:
        backup(path)
        write_text(path, text)


# ============================================================
# 1) interactive_mode.py (前端)
# ============================================================
interactive_patches = [
    # --- 1.1 CSS: 隐藏多余的“标定”按钮 ---
    (
        "css-hide-calibrate-button",
        """    .notice.error { border-color: var(--red); }""",
        """    .notice.error { border-color: var(--red); }
    #calibrateButton { display: none !important; }"""
    ),
    # --- 1.2 CSS: 修复容器相对定位 ---
    (
        "css-image-viewport-relative",
        """    .image-viewport {
      display: flex;
      min-height: 0;""",
        """    .image-viewport {
      display: flex;
      position: relative;
      min-height: 0;"""
    ),
    # --- 1.3 CSS: 三栏兼容 ---
    (
        "css-workspace-3col-240",
        """      grid-template-columns: 200px minmax(0, 1fr) var(--ref-width, 240px);""",
        """      grid-template-columns: 200px minmax(0, 1fr) var(--ref-width, 120px);"""
    ),
    (
        "css-workspace-3col-original",
        """      grid-template-columns: minmax(150px, 14%) minmax(0, 86%);""",
        """      grid-template-columns: 200px minmax(0, 1fr) var(--ref-width, 120px);"""
    ),
    (
        "css-compact-workspace-240",
        """  grid-template-columns: 132px minmax(0, 1fr) var(--ref-width, 240px) !important;""",
        """  grid-template-columns: 132px minmax(0, 1fr) var(--ref-width, 120px) !important;"""
    ),
    (
        "css-compact-workspace-original",
        """  grid-template-columns: 132px minmax(0, 1fr) !important;""",
        """  grid-template-columns: 132px minmax(0, 1fr) var(--ref-width, 120px) !important;"""
    ),
    # --- 1.4 搜索行下间距 ---
    (
        "css-search-row-gap",
        """    .search-row {
      display: flex;
      gap: 6px;
      margin-bottom: 8px;
    }""",
        """    .search-row {
      display: flex;
      gap: 6px;
      margin-bottom: 16px;
    }"""
    ),
    # --- 1.5 新增 CSS 块（小圆点样式） ---
    (
        "css-new-blocks-regex",
        re.compile(r"    @media \(max-width: 1100px\) \{"),
        """    .ref-panel {
      position: relative;
      border: 1px solid var(--line);
      background: var(--panel);
      min-width: 100px;
      overflow: hidden;
    }
    .ref-resize {
      position: absolute;
      left: -3px;
      top: 0;
      bottom: 0;
      width: 6px;
      cursor: col-resize;
      z-index: 5;
    }
    .ref-resize:hover { background: var(--blue); opacity: 0.35; }
    .infer-row { display: flex; margin: 6px 0 8px; }
    .infer-row button { flex: 1; }
    .box-overlay {
      position: absolute;
      border: 2px solid #f7d774;
      background: rgba(247, 215, 116, 0.08);
      pointer-events: none;
      z-index: 3;
    }
    .box-preview {
      position: absolute;
      border: 2px dashed #57d38c;
      background: rgba(87, 211, 140, 0.1);
      pointer-events: none;
      z-index: 4;
      display: none;
    }
    .point-overlay {
      position: absolute;
      width: 4px;
      height: 4px;
      border-radius: 50%;
      background: #7dd3fc;
      border: 1px solid rgba(255,255,255,0.8);
      transform: translate(-50%, -50%);
      pointer-events: none;
      z-index: 4;
      box-shadow: 0 0 2px rgba(0,0,0,0.5);
    }
    .calibration-point-item {
      display: flex;
      align-items: center;
      gap: 4px;
      background: #2b3a4a;
      padding: 2px 4px;
      border-radius: 2px;
    }
    .calibration-point-item input {
      width: 44px;
      height: 20px;
      font-size: 10px;
      border: 1px solid var(--line);
      background: var(--panel-strong);
      color: var(--text);
      padding: 0 3px;
    }
    .calibration-box-list {
      display: grid;
      gap: 3px;
      max-height: 80px;
      overflow-y: auto;
      font-size: 10px;
      margin-top: 4px;
    }
    .calibration-header {
      display: flex !important;
      flex-wrap: nowrap !important;
      gap: 2px !important;
      width: 100% !important;
    }
    .calibration-header button {
      flex: 1 1 0 !important;
      padding: 0 2px !important;
      font-size: 10px !important;
      min-height: 20px !important;
      white-space: nowrap !important;
      overflow: visible !important;
    }
    @media (max-width: 1100px) {"""
    ),
    # --- 1.6 workspace 加右栏 ---
    (
        "html-ref-panel",
        """        <div id="imageViewport" class="image-viewport">
          <img id="mainImage" alt="点位图片">
          <div id="emptyImage" class="empty" hidden>图片不存在</div>
        </div>
      </section>
    </section>
    <footer class="bottombar">""",
        """        <div id="imageViewport" class="image-viewport">
          <img id="mainImage" alt="点位图片">
          <div id="emptyImage" class="empty" hidden>图片不存在</div>
        </div>
      </section>
      <aside class="ref-panel" id="refPanel">
        <div class="ref-resize" id="refResize" title="拖拽调整宽度"></div>
      </aside>
    </section>
    <footer class="bottombar">"""
    ),
    # --- 1.7 兼容移除标定按钮 ---
    (
        "html-remove-calibrate-button-original",
        """          <button id="calibrateButton" class="label small-btn" type="button" style="margin-left: auto;">标定</button>
          <button id="inferButton" class="label small-btn" type="button">模型推理</button>
        </div>""",
        """          <button id="inferButton" class="label small-btn" type="button">模型推理</button>
        </div>"""
    ),
    (
        "html-remove-calibrate-button-patched",
        """        <div class="calibration-actions">
          <button id="calibrateButton" class="label small-btn" type="button">标定</button>
        </div>
        <div class="infer-row">
          <button id="inferButton" class="label small-btn" type="button">模型推理</button>
        </div>""",
        """        <div class="infer-row">
          <button id="inferButton" class="label small-btn" type="button">模型推理</button>
        </div>"""
    ),
    (
        "html-remove-calibrate-button-raw",
        """          <button id="calibrateButton" class="label small-btn" type="button" style="margin-left: auto;">标定</button>""",
        """"""
    ),
    # --- 1.8 标定面板常显 ---
    (
        "html-calibration-panel-remove-hidden",
        """        <div id="calibrationPanel" class="calibration-panel" hidden>""",
        """        <div id="calibrationPanel" class="calibration-panel">"""
    ),
    (
        "html-calibration-panel",
        """          <div class="calibration-header">
            <button id="startPointCalibrate" class="label small-btn" type="button" style="flex:1;">点标定</button>
            <button id="clearCalibrate" class="label small-btn" type="button" style="flex:1;">清空</button>
          </div>
          <div id="calibrationPointList" class="calibration-point-list"></div>""",
        """          <div class="calibration-header">
            <button id="startPointCalibrate" class="label small-btn" type="button" style="flex:1;">点标定</button>
            <button id="boxCalibrateToggle" class="label small-btn" type="button" style="flex:1;">框标定</button>
            <button id="clearCalibrate" class="label small-btn" type="button" style="flex:1;">清空</button>
          </div>
          <div id="calibrationPointList" class="calibration-point-list"></div>
          <div id="calibrationBoxList" class="calibration-box-list"></div>"""
    ),
    # --- 1.9 bottombar 按钮 ---
    (
        "html-problem-button",
        """      <button id="wrongMarkedButton" title="跳到当前类别已标注为错的图片" hidden>跳到标注为错:0/0</button>""",
        """      <button id="wrongMarkedButton" title="跳到当前类别已标注为错的图片" hidden>跳到标注为错:0/0</button>
      <button id="problemMarkedButton" title="跳到当前类别已标注为问题图片的点位" hidden>跳到问题图片:0/0</button>"""
    ),
    # --- 1.10 JS 状态及初始化 ---
    (
        "js-app-state",
        """      calibrateMode: false,
      calibrationPoints: []
    };""",
        """      calibrateMode: false,
      boxCalibrateMode: false,
      calibrationPoints: [],
      calibrationBoxes: [],
      calibrations: {},
      currentCalibKey: "",
      boxDrag: null
    };"""
    ),
    (
        "js-app-state-v2",
        """      boxCalibrateMode: false,
      calibrationPoints: [],
      calibrationBoxes: []
    };""",
        """      boxCalibrateMode: false,
      calibrationPoints: [],
      calibrationBoxes: [],
      calibrations: {},
      currentCalibKey: "",
      boxDrag: null
    };"""
    ),
    (
        "js-app-state-init-drag",
        re.compile(r"      calibrations: \{\},\n      currentCalibKey: \"\"\n    \};"),
        """      calibrations: {},
      currentCalibKey: "",
      boxDrag: null
    };"""
    ),
    (
        "js-apply-state-fallback",
        """    function applyState(state) {
      app.categories = state.categories || [];""",
        """    function applyState(state) {
      app.calibrations = app.calibrations || {};
      app.categories = state.categories || [];"""
    ),
    (
        "js-render-problem-button",
        """      $("wrongMarkedButton").textContent = `跳到标注为错:${wrongMarked.display}/${wrongMarked.total}`;""",
        """      $("wrongMarkedButton").textContent = `跳到标注为错:${wrongMarked.display}/${wrongMarked.total}`;
      const problemMarked = problemMarkedState(category, app.imageIndex);
      $("problemMarkedButton").hidden = problemMarked.total === 0;
      $("problemMarkedButton").disabled = app.saving || problemMarked.total === 0;
      $("problemMarkedButton").textContent = `跳到问题图片:${problemMarked.display}/${problemMarked.total}`;"""
    ),
    (
        "js-render-no-item",
        """        $("wrongMarkedButton").hidden = true;""",
        """        $("wrongMarkedButton").hidden = true;
        $("problemMarkedButton").hidden = true;"""
    ),
    (
        "js-problem-state",
        """    function firstSameRecognitionIndex(category, item) {""",
        """    function problemMarkedIndices(category) {
      if (!category) return [];
      return category.images
        .map((item, index) => (statusValue(item.auditStatus) === 3 ? index : -1))
        .filter(index => index >= 0);
    }
    function problemMarkedState(category, imageIndex) {
      const indices = problemMarkedIndices(category);
      const total = indices.length;
      if (!total) return { total: 0, display: 0, targetIndex: -1 };
      const currentPosition = indices.indexOf(imageIndex);
      if (currentPosition >= 0) {
        return {
          total,
          display: currentPosition + 1,
          targetIndex: indices[(currentPosition + 1) % total],
        };
      }
      const nextPosition = indices.findIndex(index => index > imageIndex);
      const targetPosition = nextPosition >= 0 ? nextPosition : 0;
      return { total, display: targetPosition + 1, targetIndex: indices[targetPosition] };
    }
    function firstSameRecognitionIndex(category, item) {"""
    ),
    (
        "js-problem-button-event",
        """    $("sameRecognitionUnmarkedButton").addEventListener("click", () => {""",
        """    $("problemMarkedButton").addEventListener("click", () => {
      const state = problemMarkedState(currentCategory(), app.imageIndex);
      if (state.targetIndex >= 0) {
        goTo(app.categoryIndex, state.targetIndex).catch(error => showNotice(error.message, true));
      }
    });
    $("sameRecognitionUnmarkedButton").addEventListener("click", () => {"""
    ),
    # --- 1.11 切换图片自动绑定独立标定信息 ---
    (
        "js-render-bind-calib-regex",
        re.compile(r"      const vk = viewKey\(category, item\);"),
        """      const vk = viewKey(category, item);
      app.calibrations = app.calibrations || {};
      if (app.currentCalibKey !== vk) {
          app.currentCalibKey = vk;
          if (!app.calibrations[vk]) {
              app.calibrations[vk] = { points: [], boxes: [] };
          }
          app.calibrationPoints = app.calibrations[vk].points;
          app.calibrationBoxes = app.calibrations[vk].boxes;
          renderCalibrationPoints();
          renderCalibrationBoxes();
          renderPointOverlays();
          renderBoxOverlays();
      }"""
    ),
    # --- 1.12 点列表带 input + 框列表 ---
    (
        "js-render-points-with-input",
        """    function renderCalibrationPoints() {
        const list = $("calibrationPointList");
        if (!list) return;
        list.innerHTML = app.calibrationPoints.map((p, i) => 
            `<div class="calibration-point-item">${i+1}: (${p.x}, ${p.y})</div>`
        ).join("");
    }""",
        """    function renderCalibrationPoints() {
        const list = $("calibrationPointList");
        if (!list) return;
        list.innerHTML = app.calibrationPoints.map((p, i) => {
            const value = p.value === undefined || p.value === null || p.value === "" ? (i + 1) : p.value;
            return `<div class="calibration-point-item">
              <span>${i + 1}</span>
              <input type="number" step="any" value="${String(value).replace(/"/g, "&quot;")}" data-index="${i}" class="calibration-value-input" title="点数值">
            </div>`;
        }).join("");
        list.querySelectorAll(".calibration-value-input").forEach(input => {
            input.addEventListener("change", event => {
                const idx = Number(event.target.dataset.index);
                const raw = event.target.value.trim();
                if (!app.calibrationPoints[idx]) return;
                if (raw === "") {
                    delete app.calibrationPoints[idx].value;
                } else {
                    const num = Number(raw);
                    app.calibrationPoints[idx].value = Number.isFinite(num) ? num : raw;
                }
            });
        });
    }
    function renderCalibrationBoxes() {
        const list = $("calibrationBoxList");
        if (!list) return;
        list.innerHTML = app.calibrationBoxes.map((b, i) =>
            `<div class="calibration-point-item">框${i + 1}: (${b.x1},${b.y1})-(${b.x2},${b.y2})</div>`
        ).join("");
        renderBoxOverlays();
    }"""
    ),
    # --- 1.13 强制覆盖 setCalibrationMode 与 5 秒倒计时逻辑 ---
    (
        "js-box-calibration-regex",
        re.compile(r"    function setCalibrationMode\(mode\) \{[\s\S]*?    \}\);"),
        """    let boxCalibrateTimeout = null;
    function setCalibrationMode(mode) {
        app.calibrateMode = mode === "point";
        app.boxCalibrateMode = mode === "box";
        $("startPointCalibrate").classList.toggle("active", app.calibrateMode);
        $("boxCalibrateToggle").classList.toggle("active", app.boxCalibrateMode);
        const img = $("mainImage");
        if (img) img.style.cursor = (app.calibrateMode || app.boxCalibrateMode) ? "crosshair" : "default";
        
        if (boxCalibrateTimeout) {
            clearTimeout(boxCalibrateTimeout);
            boxCalibrateTimeout = null;
        }
        if (app.boxCalibrateMode) {
            boxCalibrateTimeout = setTimeout(() => {
                if (app.boxCalibrateMode && !app.boxDrag) {
                    setCalibrationMode("");
                    showNotice("画框超时，已恢复拖拽");
                }
            }, 5000);
        }
    }
    $("startPointCalibrate").addEventListener("click", () => {
        setCalibrationMode(app.calibrateMode ? "" : "point");
        if (app.calibrateMode) showNotice("点击图片进行标定点，再次点击按钮结束标定");
    });
    $("boxCalibrateToggle").addEventListener("click", () => {
        setCalibrationMode(app.boxCalibrateMode ? "" : "box");
        if (app.boxCalibrateMode) showNotice("请拖拽画框（5秒内未操作将自动退出）");
    });
    $("clearCalibrate").addEventListener("click", () => {
        if (app.calibrationPoints) app.calibrationPoints.length = 0;
        if (app.calibrationBoxes) app.calibrationBoxes.length = 0;
        renderCalibrationPoints();
        renderCalibrationBoxes();
        renderPointOverlays();
        renderBoxOverlays();
    });"""
    ),
    # --- 1.14 强制覆盖 setupBoxCalibration 交互逻辑 ---
    (
        "js-setup-box-calibration-regex",
        re.compile(r"    \(function setupBoxCalibration\(\) \{[\s\S]*?\}\)\(\);"),
        """    (function setupBoxCalibration() {
        const viewport = $("imageViewport");
        const img = $("mainImage");
        viewport.addEventListener("mousedown", event => {
            if (!app.boxCalibrateMode || event.button !== 0) return;
            const r = imageContentRect(img);
            if (!r) return;
            const sx = Math.max(0, Math.min(img.naturalWidth, (event.clientX - r.left) / r.width * img.naturalWidth));
            const sy = Math.max(0, Math.min(img.naturalHeight, (event.clientY - r.top) / r.height * img.naturalHeight));
            app.boxDrag = { sx, sy, clientX: event.clientX, clientY: event.clientY, startX: event.clientX, startY: event.clientY };
            if (boxCalibrateTimeout) {
                clearTimeout(boxCalibrateTimeout);
                boxCalibrateTimeout = null;
            }
            event.preventDefault();
            event.stopPropagation();
        }, true);
        document.addEventListener("mousemove", event => {
            if (!app.boxDrag) return;
            app.boxDrag.clientX = event.clientX;
            app.boxDrag.clientY = event.clientY;
            const vr = viewport.getBoundingClientRect();
            let preview = document.getElementById("boxPreview");
            if (!preview) {
                preview = document.createElement("div");
                preview.id = "boxPreview";
                preview.className = "box-preview";
                viewport.appendChild(preview);
            }
            preview.style.display = "block";
            preview.style.left = (Math.min(event.clientX, app.boxDrag.startX) - vr.left) + "px";
            preview.style.top = (Math.min(event.clientY, app.boxDrag.startY) - vr.top) + "px";
            preview.style.width = Math.abs(event.clientX - app.boxDrag.startX) + "px";
            preview.style.height = Math.abs(event.clientY - app.boxDrag.startY) + "px";
            event.preventDefault();
            event.stopPropagation();
        }, true);
        document.addEventListener("mouseup", event => {
            if (!app.boxDrag) return;
            const r = imageContentRect(img);
            if (r) {
                const ex = Math.max(0, Math.min(img.naturalWidth, (event.clientX - r.left) / r.width * img.naturalWidth));
                const ey = Math.max(0, Math.min(img.naturalHeight, (event.clientY - r.top) / r.height * img.naturalHeight));
                const x1 = Math.round(Math.max(0, Math.min(app.boxDrag.sx, ex)));
                const y1 = Math.round(Math.max(0, Math.min(app.boxDrag.sy, ey)));
                const x2 = Math.round(Math.min(img.naturalWidth, Math.max(app.boxDrag.sx, ex)));
                const y2 = Math.round(Math.min(img.naturalHeight, Math.max(app.boxDrag.sy, ey)));
                if (x2 - x1 >= 2 && y2 - y1 >= 2) {
                    if (app.calibrationBoxes) {
                        app.calibrationBoxes.length = 0; // 全局唯一，替换旧框
                    }
                    app.calibrationBoxes.push({ x1, y1, x2, y2 });
                    renderCalibrationBoxes();
                }
            }
            app.boxDrag = null;
            const preview = document.getElementById("boxPreview");
            if (preview) preview.style.display = "none";
            setCalibrationMode(""); // 画框完成，退出模式，恢复拖动
        }, true);
    })();"""
    ),
    # --- 1.15 渲染点的前端展示改为 4px 无字小圆点，悬浮显示值 ---
    (
        "js-box-calibration-helpers",
        """    $("mainImage").addEventListener("click", e => {""",
        """    function imageContentRect(img) {
        if (!img || img.hidden || !img.naturalWidth || !img.naturalHeight) return null;
        const rect = img.getBoundingClientRect();
        const naturalRatio = img.naturalWidth / img.naturalHeight;
        const rectRatio = rect.width / rect.height;
        let left = rect.left, top = rect.top, width = rect.width, height = rect.height;
        if (naturalRatio > rectRatio) {
            height = rect.width / naturalRatio;
            top = rect.top + (rect.height - height) / 2;
        } else {
            width = rect.height * naturalRatio;
            left = rect.left + (rect.width - width) / 2;
        }
        return { left, top, width, height };
    }
    function renderPointOverlays() {
        const container = $("imageViewport");
        if (!container) return;
        container.querySelectorAll(".point-overlay").forEach(el => el.remove());
        const img = $("mainImage");
        const r = imageContentRect(img);
        if (!r) return;
        const vr = container.getBoundingClientRect();
        app.calibrationPoints.forEach((p, i) => {
            const el = document.createElement("div");
            el.className = "point-overlay";
            const value = p.value === undefined || p.value === null || p.value === "" ? (i + 1) : p.value;
            el.title = `点 ${i + 1}: ${value}`;
            el.style.left = (r.left + p.x / img.naturalWidth * r.width - vr.left) + "px";
            el.style.top = (r.top + p.y / img.naturalHeight * r.height - vr.top) + "px";
            container.appendChild(el);
        });
    }
    function renderBoxOverlays() {
        const container = $("imageViewport");
        if (!container) return;
        container.querySelectorAll(".box-overlay").forEach(el => el.remove());
        const img = $("mainImage");
        const r = imageContentRect(img);
        if (!r) return;
        const vr = container.getBoundingClientRect();
        app.calibrationBoxes.forEach(b => {
            const el = document.createElement("div");
            el.className = "box-overlay";
            const x1 = r.left + b.x1 / img.naturalWidth * r.width - vr.left;
            const y1 = r.top + b.y1 / img.naturalHeight * r.height - vr.top;
            const x2 = r.left + b.x2 / img.naturalWidth * r.width - vr.left;
            const y2 = r.top + b.y2 / img.naturalHeight * r.height - vr.top;
            el.style.left = x1 + "px";
            el.style.top = y1 + "px";
            el.style.width = (x2 - x1) + "px";
            el.style.height = (y2 - y1) + "px";
            container.appendChild(el);
        });
    }
    window.addEventListener("resize", () => {
      renderPointOverlays();
      renderBoxOverlays();
    });
    $("mainImage").addEventListener("click", e => {"""
    ),
    # --- 1.16 修复点标定 ---
    (
        "js-fix-point-click-patched",
        """    $("mainImage").addEventListener("click", e => {
        if (!app.calibrateMode) return;
        const img = e.target;
        const rect = img.getBoundingClientRect();
        const scaleX = img.naturalWidth / rect.width;
        const scaleY = img.naturalHeight / rect.height;
        const x = Math.round((e.clientX - rect.left) * scaleX);
        const y = Math.round((e.clientY - rect.top) * scaleY);
        const idx = app.calibrationPoints.length;
        app.calibrationPoints.push({x, y, stage: 3, value: idx + 1});
        renderCalibrationPoints();
        renderPointOverlays();
    });""",
        """    $("mainImage").addEventListener("click", e => {
        if (!app.calibrateMode) return;
        const r = imageContentRect(e.target);
        if (!r) return;
        const x = Math.round((e.clientX - r.left) / r.width * e.target.naturalWidth);
        const y = Math.round((e.clientY - r.top) / r.height * e.target.naturalHeight);
        const idx = app.calibrationPoints.length;
        app.calibrationPoints.push({x, y, stage: 3, value: idx + 1});
        renderCalibrationPoints();
        renderPointOverlays();
    });"""
    ),
    (
        "js-fix-point-click-original",
        """    $("mainImage").addEventListener("click", e => {
        if (!app.calibrateMode) return;
        const img = e.target;
        const rect = img.getBoundingClientRect();
        const scaleX = img.naturalWidth / rect.width;
        const scaleY = img.naturalHeight / rect.height;
        const x = Math.round((e.clientX - rect.left) * scaleX);
        const y = Math.round((e.clientY - rect.top) * scaleY);
        app.calibrationPoints.push({x, y});
        renderCalibrationPoints();
    });""",
        """    $("mainImage").addEventListener("click", e => {
        if (!app.calibrateMode) return;
        const r = imageContentRect(e.target);
        if (!r) return;
        const x = Math.round((e.clientX - r.left) / r.width * e.target.naturalWidth);
        const y = Math.round((e.clientY - r.top) / r.height * e.target.naturalHeight);
        const idx = app.calibrationPoints.length;
        app.calibrationPoints.push({x, y, stage: 3, value: idx + 1});
        renderCalibrationPoints();
        renderPointOverlays();
    });"""
    ),
    # --- 1.17 防止拖拽画布与标定冲突 ---
    (
        "js-fix-pan-drag",
        """      viewport.addEventListener("mousedown", event => {
        if (event.button !== 0) return;
        const key = currentViewKey();""",
        """      viewport.addEventListener("mousedown", event => {
        if (event.button !== 0 || app.calibrateMode || app.boxCalibrateMode) return;
        const key = currentViewKey();"""
    ),
    (
        "js-overlay-on-view",
        """      if (state) {
        applyViewState(state);
      }
    });""",
        """      if (state) {
        applyViewState(state);
        renderBoxOverlays();
        renderPointOverlays();
      }
    });"""
    ),
    # --- 1.18 推理请求构造 ---
    (
        "js-infer-button-request",
        """        const helpers = app.calibrationPoints.length > 0 ? { points: app.calibrationPoints } : null;
        const response = await fetch("/api/infer-image", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            imageName: item.imageName,
            helpers: helpers
          })
        });""",
        """        const points = app.calibrationPoints.map(p => ({ ...p }));
        const helpers = points.length > 0 ? { points } : null;
        const calibration = app.calibrationBoxes.map(b => [b.x1, b.y1, b.x2, b.y2]);
        const response = await fetch("/api/infer-image", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            imageName: item.imageName,
            helpers: helpers,
            calibration: calibration.length > 0 ? calibration : null
          })
        });"""
    ),
    # --- 1.19 推理结果展示 ---
    (
        "js-infer-button-result-original",
        """        // 直接刷新前端图片显示（因为后端已经覆盖了原图）
        const image = $("mainImage");
        if (image) {
            const base = image.src.split("?")[0];
            image.src = `${base}?t=${Date.now()}`;
        }
        if (result.result) {
            $("algoResultText").textContent = JSON.stringify(result.result, null, 2);
        } else {
            $("algoResultText").textContent = "推理成功，无详细数据。";
        }
        showNotice("推理完成，已自动替换当前点位原图");""",
        """        const r = result.result || {};
        const desc = String(r.desc || "");
        const cats = (r.categories || []).map(c => c.display_name || c.class_name || "").filter(Boolean);
        let infoText = desc || (cats.length ? cats.join(" / ") : "推理完成，无识别结果");
        if (app.calibrationPoints.length > 0 || app.calibrationBoxes.length > 0) {
            infoText += `\\n(已应用标定: ${app.calibrationPoints.length} 个点, ${app.calibrationBoxes.length} 个框)`;
        }
        $("algoResultText").textContent = infoText;
        const stateResp = await fetch("/api/state");
        const stateJson = await stateResp.json();
        if (stateResp.ok) applyState(stateJson);
        const image = $("mainImage");
        if (image && !image.hidden) {
            const base = image.src.split("?")[0];
            image.src = `${base}?t=${Date.now()}`;
        }
        showNotice("推理完成");"""
    ),
    (
        "js-infer-button-result-v2",
        re.compile(r"        const r = result\.result \|\| \{\};[\s\S]*?        showNotice\(\"推理完成\"\);"),
        """        const r = result.result || {};
        const desc = String(r.desc || "");
        const cats = (r.categories || []).map(c => c.display_name || c.class_name || "").filter(Boolean);
        let infoText = desc || (cats.length ? cats.join(" / ") : "推理完成，无识别结果");
        if (app.calibrationPoints.length > 0 || app.calibrationBoxes.length > 0) {
            infoText += `\\n(已应用标定: ${app.calibrationPoints.length} 个点, ${app.calibrationBoxes.length} 个框)`;
        }
        $("algoResultText").textContent = infoText;
        const stateResp = await fetch("/api/state");
        const stateJson = await stateResp.json();
        if (stateResp.ok) applyState(stateJson);
        const image = $("mainImage");
        if (image && !image.hidden) {
            const base = image.src.split("?")[0];
            image.src = `${base}?t=${Date.now()}`;
        }
        showNotice("推理完成");"""
    ),
    # --- 1.20 右栏拖拽时重绘 ---
    (
        "js-ref-resize-original",
        """    fetch("/api/state")
      .then(response => response.json().then(result => {""",
        """    (function setupRefResize() {
      let resizing = false;
      const handle = $("refResize");
      if (!handle) return;
      handle.addEventListener("mousedown", event => {
        if (event.button !== 0) return;
        resizing = true;
        event.preventDefault();
        document.body.style.userSelect = "none";
      });
      document.addEventListener("mousemove", event => {
        if (!resizing) return;
        const width = Math.max(100, Math.min(600, window.innerWidth - event.clientX));
        document.documentElement.style.setProperty("--ref-width", width + "px");
        renderPointOverlays();
        renderBoxOverlays();
      });
      document.addEventListener("mouseup", () => {
        if (!resizing) return;
        resizing = false;
        document.body.style.userSelect = "";
      });
    })();
    fetch("/api/state")
      .then(response => response.json().then(result => {"""
    ),
    # --- 1.21 兜底移除标定按钮事件 ---
    (
        "js-remove-calibrate-button-event",
        """    $("calibrateButton").addEventListener("click", () => {
        const panel = $("calibrationPanel");
        panel.hidden = !panel.hidden;
    });""",
        """    /* 标定按钮已移除，面板常驻显示 */"""
    ),
    (
        "js-apply-ref-width",
        """      app.exitAfterExport = state.exitAfterExport === true;""",
        """      app.exitAfterExport = state.exitAfterExport === true;
      const refPanelWidth = Number(state.refPanelWidth || 120);
      if (refPanelWidth >= 80) {
        document.documentElement.style.setProperty("--ref-width", refPanelWidth + "px");
      }"""
    ),
    # --- 1.22 后端：过滤、索引、参数传递等兼容 ---
    (
        "py-build-state-filter",
        """        detected = correct + inaccuracy
        total = len(normalized_images)
        categories.append({""",
        """        detected = correct + inaccuracy
        total = len(normalized_images)
        if not normalized_images:
            continue
        categories.append({"""
    ),
    (
        "py-decorate-inference",
        """                info = self.infer_results.get(key)
                if info:
                    item["inferred"] = True
                    item["bbox"] = info["bbox"]
                else:
                    item["inferred"] = False""",
        """                info = self.infer_results.get(key)
                if info:
                    item["inferred"] = True
                    if info.get("bbox"):
                        item["bbox"] = info["bbox"]
                    else:
                        item.pop("bbox", None)
                else:
                    item["inferred"] = False"""
    ),
    (
        "py-infer-image-path",
        """    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:
        key = (algo_type, image_name)
        if key not in self.infer_results:
            return None
        return self.infer_image_root / algo_type / image_name""",
        """    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:
        path = self.infer_image_root / algo_type / image_name
        if path.is_file():
            return path
        return None"""
    ),
    (
        "py-infer-image-signature",
        """    def infer_image(self, algo_type: str, image_name: str, helpers: Any = None) -> dict[str, Any]:""",
        """    def infer_image(self, algo_type: str, image_name: str, helpers: Any = None, calibration: Any = None) -> dict[str, Any]:"""
    ),
    (
        "py-infer-image-request",
        """            if helpers:
                cmd.extend(["--helpers", json.dumps(helpers)])""",
        """            if helpers:
                cmd.extend(["--helpers", json.dumps(helpers)])
            if calibration:
                cmd.extend(["--calibration", json.dumps(calibration)])"""
    ),
    (
        "py-infer-image-output",
        """                payload = temp_img.read_bytes()
                # 复用 replace_image 逻辑，会自动备份旧图、覆盖目标图片并持久化状态
                self.replace_image(algo_type, image_name, payload)""",
        """                out_dir = self.infer_image_root / algo_type
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / image_name
                try:
                    os.replace(temp_img, out_path)
                except OSError:
                    shutil.copy2(temp_img, out_path)
                    try:
                        temp_img.unlink()
                    except OSError:
                        pass"""
    ),
    (
        "py-infer-image-track",
        """                return {"ok": True, "result": res_data}""",
        """                detections = res_data.get("detections") if isinstance(res_data, dict) else None
                bbox = None
                if isinstance(detections, list) and len(detections) == 1:
                    bbox = detections[0].get("bbox")
                self.infer_results[(algo_type, image_name)] = {"bbox": bbox, "manual": True}
                self._persist_state()
                return {"ok": True, "result": res_data}"""
    ),
    (
        "py-route-calibration",
        """                result = session.infer_image(
                    str(payload.get("algoType") or ""),
                    str(payload.get("imageName") or ""),
                    helpers=payload.get("helpers")
                )""",
        """                result = session.infer_image(
                    str(payload.get("algoType") or ""),
                    str(payload.get("imageName") or ""),
                    helpers=payload.get("helpers"),
                    calibration=payload.get("calibration"),
                )"""
    ),
    (
        "py-mark-index",
        """            matched_index: int | None = None
            for stat_index, stat in enumerate(categories):
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or index < 0 or index >= len(images):
                    raise IndexError(f"点位索引无效: {algo_type}/{index}")
                images[index]["auditStatus"] = audit_status
                calculate_statistics(stat)
                matched_index = stat_index
                if audit_status in (2, 3):
                    self._ensure_problem_image_record(algo_type, images[index], audit_status)
                else:
                    image_name = str(images[index].get("imageName") or "").strip()
                    if image_name:
                        self.backup_records.pop(f"{algo_type}/{image_name}", None)
                break
            if matched_index is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")

            if advance:
                categories_state = self._current_categories()
                self._set_position(*self._next_position(matched_index, index, categories_state))
            else:
                self._set_position(matched_index, index)""",
        """            matched_algo_type: str | None = None
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or index < 0 or index >= len(images):
                    raise IndexError(f"点位索引无效: {algo_type}/{index}")
                images[index]["auditStatus"] = audit_status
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
                self._set_position(matched_index, index)"""
    ),
    (
        "py-mark-category-index",
        """            matched_index: int | None = None
            for stat_index, stat in enumerate(categories):
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list):
                    raise ValueError(f"imagesData 不是数组: {algo_type}")
                for item in images:
                    if isinstance(item, dict):
                        item["auditStatus"] = 1
                calculate_statistics(stat)
                matched_index = stat_index
                break
            if matched_index is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")

            categories_state = self._current_categories()
            next_category = matched_index + 1
            if next_category < len(categories_state):
                self._set_position(next_category, 0)
            else:
                self._set_position(matched_index, 0)""",
        """            matched_algo_type: str | None = None
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != algo_type:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list):
                    raise ValueError(f"imagesData 不是数组: {algo_type}")
                for item in images:
                    if isinstance(item, dict):
                        item["auditStatus"] = 1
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
                self._set_position(matched_index, 0)"""
    ),
    (
        "py-mark-recognition-index",
        """            matched_index: int | None = None
            marked = 0
            for stat_index, stat in enumerate(categories):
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
                    marked += 1
                    if audit_status in (2, 3):
                        self._ensure_problem_image_record(algo_type, item, audit_status)
                    else:
                        image_name = str(item.get("imageName") or "").strip()
                        if image_name:
                            self.backup_records.pop(f"{algo_type}/{image_name}", None)
                calculate_statistics(stat)
                matched_index = stat_index
                break
            if matched_index is None:
                raise KeyError(f"不存在的 algoType: {algo_type}")
            if marked == 0:
                raise ValueError("当前识别结果类别没有未确认点位")

            self._set_position(matched_index, self.image_index)""",
        """            matched_algo_type: str | None = None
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
            self._set_position(matched_index, self.image_index)"""
    ),
    (
        "py-search-filtered",
        """            categories = self.accuracy.get("data", {}).get("statistic")
            if not isinstance(categories, list):
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            kw_lower = keyword.lower()
            # 三个字段分别记录首次命中
            hit_point_name: tuple[int, int, str] | None = None
            hit_point_code: tuple[int, int, str] | None = None
            hit_image_name: tuple[int, int, str] | None = None
            for stat_index, stat in enumerate(categories):
                if not isinstance(stat, dict):
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list):
                    continue
                for image_index, item in enumerate(images):""",
        """            categories = self._current_categories()
            if not categories:
                raise ValueError("accuracy.json 缺少 data.statistic 数组")
            kw_lower = keyword.lower()
            # 三个字段分别记录首次命中
            hit_point_name: tuple[int, int, str] | None = None
            hit_point_code: tuple[int, int, str] | None = None
            hit_image_name: tuple[int, int, str] | None = None
            for stat_index, category in enumerate(categories):
                images = category.get("images") or []
                for image_index, item in enumerate(images):"""
    ),
    (
        "py-load-authority-ref-panel-width",
        """    value = block.get("review_snapshot_enabled")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("y", "yes", "true", "1")
    return False""",
        """    value = block.get("review_snapshot_enabled")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("y", "yes", "true", "1")
    return False


def load_authority_ref_panel_width(model_root: Path) -> int:
    \"\"\"从 model/authority.yaml 读取 Offline_Review.ref_panel_width。默认 120。\"\"\"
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
        return 120"""
    ),
    (
        "py-options-ref-width",
        """    trueno_inference_mode: str = "local"

    def session_kwargs(self) -> dict[str, Any]:""",
        """    trueno_inference_mode: str = "local"
    ref_panel_width: int = 120

    def session_kwargs(self) -> dict[str, Any]:"""
    ),
    (
        "py-session-kwargs-ref-width",
        """            "trueno_inference_mode": self.trueno_inference_mode,
        }""",
        """            "trueno_inference_mode": self.trueno_inference_mode,
            "ref_panel_width": self.ref_panel_width,
        }"""
    ),
    (
        "py-review-session-signature",
        """        trueno_inference_mode: str = "local",
    ) -> None:
        self.input_package = input_package""",
        """        trueno_inference_mode: str = "local",
        ref_panel_width: int = 120,
    ) -> None:
        self.input_package = input_package"""
    ),
    (
        "py-review-session-save",
        """        self.trueno_inference_mode = trueno_inference_mode
        self.output_root = output_root""",
        """        self.trueno_inference_mode = trueno_inference_mode
        self.ref_panel_width = ref_panel_width
        self.output_root = output_root"""
    ),
    (
        "py-state-ref-width",
        """                "webHotkeys": self.web_hotkeys,
            }""",
        """                "webHotkeys": self.web_hotkeys,
                "refPanelWidth": self.ref_panel_width,
            }"""
    ),
    (
        "py-run-read-ref-width",
        """    review_snapshot_enabled = load_authority_review_snapshot_enabled(
        Path(__file__).resolve().parent
    )""",
        """    review_snapshot_enabled = load_authority_review_snapshot_enabled(
        Path(__file__).resolve().parent
    )
    ref_panel_width = load_authority_ref_panel_width(
        Path(__file__).resolve().parent
    )"""
    ),
    (
        "py-run-pass-ref-width",
        """        trueno_inference_mode=trueno_inference_mode,
        recognition_red_keywords=recognition_red_keywords,""",
        """        trueno_inference_mode=trueno_inference_mode,
        ref_panel_width=ref_panel_width,
        recognition_red_keywords=recognition_red_keywords,"""
    ),
]


# ============================================================
# 2) authority.yaml
# ============================================================
authority_patches = [
    (
        "auth-add-ref-panel-width",
        """Offline_Review:
  recheck_wrong_and_problem: false
  review_snapshot_enabled: false
  # 模型推理默认链路：local（本地） 或 src（原脚本）
  trueno_inference_mode: local""",
        """Offline_Review:
  recheck_wrong_and_problem: false
  review_snapshot_enabled: false
  # 模型推理默认链路：local（本地） 或 src（原脚本）
  trueno_inference_mode: local
  # 右侧参考与预览区默认宽度（像素），可拖拽调整（100~600）
  ref_panel_width: 120"""
    ),
]


# ============================================================
# 3) export_algorithm_config.py
# ============================================================
export_patches = [
    (
        "export-filter-empty-algo",
        """def extract_algo_types(accuracy):
    result = []
    seen = set()
    stats = accuracy.get('data', {}).get('statistic') or []
    if not isinstance(stats, list):
        return result
    for stat in stats:
        if not isinstance(stat, dict):
            continue
        algo = str(stat.get('algoType') or '').strip()
        if algo and algo not in seen:
            result.append(algo)
            seen.add(algo)
    return result""",
        """def extract_algo_types(accuracy):
    result = []
    seen = set()
    stats = accuracy.get('data', {}).get('statistic') or []
    if not isinstance(stats, list):
        return result
    for stat in stats:
        if not isinstance(stat, dict):
            continue
        images = stat.get('imagesData') or []
        if not isinstance(images, list) or not images:
            continue
        algo = str(stat.get('algoType') or '').strip()
        if algo and algo not in seen:
            result.append(algo)
            seen.add(algo)
    return result"""
    ),
]


# ============================================================
# 4) local_inference/engine.py (后端最终图渲染)
# ============================================================
engine_patches = [
    (
        "engine-draw-calibration-enable",
        """        return image
        canvas = image""",
        """        canvas = image"""
    ),
    (
        "engine-annotate-point-value",
        """        for point in points or []:
            px, py = int(point["x"]), int(point["y"])
            self._cv2.drawMarker(
                canvas,
                (px, py),
                (0, 80, 255),
                markerType=self._cv2.MARKER_CROSS,
                markerSize=18,
                thickness=2,
            )
            self._cv2.putText(
                canvas,
                str(point["id"]),
                (px + 8, max(18, py - 8)),
                self._cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (0, 80, 255),
                2,
                self._cv2.LINE_AA,
            )
        return canvas""",
        """        for point in points or []:
            px, py = int(point["x"]), int(point["y"])
            self._cv2.circle(canvas, (px, py), 2, (0, 80, 255), -1)
            self._cv2.circle(canvas, (px, py), 3, (255, 255, 255), 1)
            label = str(point.get("value", point["id"]))
            self._cv2.putText(
                canvas,
                label,
                (px + 6, max(18, py - 6)),
                self._cv2.FONT_HERSHEY_SIMPLEX,
                0.4,
                (0, 80, 255),
                1,
                self._cv2.LINE_AA,
            )
        canvas = self._draw_calibration_overlay(canvas, calibration)
        return canvas"""
    ),
    (
        "engine-normalise-calibration",
        """            first = value[0]
            if not isinstance(first, (list, tuple, dict)) and len(value) == 4:
                x1, y1, x2, y2 = [int(round(float(item))) for item in value]
                value = [
                    [min(x1, x2), min(y1, y2)],
                    [max(x1, x2), min(y1, y2)],
                    [max(x1, x2), max(y1, y2)],
                    [min(x1, x2), max(y1, y2)],
                ]
            multiple = isinstance(first, dict) or (
                isinstance(first, (list, tuple))
                and bool(first)
                and isinstance(first[0], (list, tuple))
            )
            candidates = value if multiple else [value]""",
        """            if not isinstance(value, list) or not value:
                return []
            if len(value) == 4 and all(isinstance(v, (int, float)) for v in value):
                x1, y1, x2, y2 = [int(round(float(item))) for item in value]
                value = [[
                    [min(x1, x2), min(y1, y2)],
                    [max(x1, x2), min(y1, y2)],
                    [max(x1, x2), max(y1, y2)],
                    [min(x1, x2), max(y1, y2)],
                ]]
            elif all(isinstance(v, (list, tuple)) and len(v) == 4 and all(isinstance(i, (int, float)) for i in v) for v in value):
                new_value = []
                for item in value:
                    x1, y1, x2, y2 = [int(round(float(i))) for i in item]
                    new_value.append([
                        [min(x1, x2), min(y1, y2)],
                        [max(x1, x2), min(y1, y2)],
                        [max(x1, x2), max(y1, y2)],
                        [min(x1, x2), max(y1, y2)],
                    ])
                value = new_value
            
            multiple = len(value) > 0 and isinstance(value[0], list) and len(value[0]) > 0 and isinstance(value[0][0], (list, tuple, dict))
            candidates = value if multiple else [value]"""
    ),
]

# ============================================================
# 5) portal_bridge.py
# ============================================================
bridge_patches = [
    (
        "bridge-fix-calibration-parsing",
        """            def normalise_polygon(item: Any) -> list[list[int]]:
                if isinstance(item, dict):
                    item = item.get("points", [])
                if (
                    isinstance(item, list)
                    and len(item) == 4
                    and all(not isinstance(point, (list, tuple, dict)) for point in item)
                ):
                    item = [[item[0], item[1]], [item[2], item[1]],
                            [item[2], item[3]], [item[0], item[3]]]
                if not isinstance(item, list):
                    return []
                points = []
                for point in item:
                    if isinstance(point, (list, tuple)) and len(point) >= 2:
                        points.append([max(0, int(point[0])), max(0, int(point[1]))])
                return points if len(points) >= 4 else []

            first = raw[0]
            candidates = [raw] if (
                isinstance(first, (list, tuple))
                and len(first) >= 2
                and not isinstance(first[0], (list, tuple, dict))
            ) else raw
            return [
                polygon
                for polygon in (normalise_polygon(item) for item in candidates)
                if polygon
            ]""",
        """            def normalise_polygon(item: Any) -> list[list[int]]:
                if isinstance(item, dict):
                    item = item.get("points", [])
                if not isinstance(item, list):
                    return []
                if len(item) == 4 and all(isinstance(v, (int, float)) for v in item):
                    item = [
                        [item[0], item[1]], [item[2], item[1]],
                        [item[2], item[3]], [item[0], item[3]]
                    ]
                points = []
                for point in item:
                    if isinstance(point, (list, tuple)) and len(point) >= 2:
                        points.append([max(0, int(point[0])), max(0, int(point[1]))])
                return points if len(points) >= 4 else []

            if len(raw) == 4 and all(isinstance(v, (int, float)) for v in raw):
                candidates = [raw]
            else:
                candidates = raw

            return [
                polygon
                for polygon in (normalise_polygon(item) for item in candidates)
                if polygon
            ]"""
    ),
]


def main() -> int:
    for path, patches in [
        (INTERACTIVE, interactive_patches),
        (EXPORT_CFG, export_patches),
        (ENGINE, engine_patches),
        (BRIDGE, bridge_patches),
        (AUTHORITY, authority_patches),
    ]:
        if not path.is_file():
            print(f"[ERROR] 文件不存在: {path}")
            return 1
        apply_patches(path, patches)
    print(f"\n备份目录: {BACKUP}")
    print("完成。请运行 cargo check，并人工验证审核页。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())