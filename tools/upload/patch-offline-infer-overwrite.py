import os
import re
import sys
import shutil
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OFFLINE_DIR = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
INTERACTIVE_FILE = OFFLINE_DIR / "interactive_mode.py"

IS_DRY_RUN = False

def backup(file_path):
    if IS_DRY_RUN or not file_path.exists():
        return
    backup_path = file_path.with_suffix(file_path.suffix + ".bak3")
    if not backup_path.exists():
        shutil.copy2(file_path, backup_path)

def read_text(path):
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8-sig")

def write_text(path, text, label=""):
    if not text:
        print(f"  [ERROR] 准备写入空内容，已拦截！")
        return
    if IS_DRY_RUN:
        print(f"  [Dry-Run] 准备写入文件: {path.relative_to(ROOT)} ({label})")
    else:
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"  [OK] 已写入文件: {path.relative_to(ROOT)} ({label})")

def apply_replace(text, old, new, label, allow_missing=False):
    if old not in text:
        if allow_missing:
            print(f"  [Skip] '{label}' 目标不存在，可能已处理。")
            return text
        else:
            print(f"  [WARN] '{label}' 匹配失败！")
            return text
    return text.replace(old, new, 1)

def apply_patch():
    print(f"处理文件: {INTERACTIVE_FILE.name}")
    text = read_text(INTERACTIVE_FILE)
    if not text:
        return

    # ================= 1. 后端 infer_image 修改 =================
    old_infer_def = '''    def infer_image(self, algo_type: str, image_name: str) -> dict[str, Any]:'''
    new_infer_def = '''    def infer_image(self, algo_type: str, image_name: str, helpers: Any = None) -> dict[str, Any]:'''
    text = apply_replace(text, old_infer_def, new_infer_def, "修改 infer_image 签名")

    old_cmd_list = '''            cmd = [
                sys.executable, str(bridge_script),
                "--image", str(src),
                "--ability", algo_type,
                "--mode", "auto",
                "--inference-mode", self.trueno_inference_mode,
                "--output", str(temp_img),
                "--result", str(temp_res)
            ]'''
    new_cmd_list = '''            cmd = [
                sys.executable, str(bridge_script),
                "--image", str(src),
                "--ability", algo_type,
                "--mode", "auto",
                "--inference-mode", self.trueno_inference_mode,
                "--output", str(temp_img),
                "--result", str(temp_res)
            ]
            if helpers:
                cmd.extend(["--helpers", json.dumps(helpers)])'''
    text = apply_replace(text, old_cmd_list, new_cmd_list, "透传 helpers 参数")

    old_cmd = '''            if temp_img.is_file():
                payload = temp_img.read_bytes()
                # 复用 replace_image 逻辑，会自动备份旧图、覆盖目标图片并持久化状态
                self.replace_image(algo_type, image_name, payload)
                # 清理临时文件
                try:
                    temp_img.unlink()
                    if temp_res.is_file():
                        temp_res.unlink()
                except OSError:
                    pass
                return {"ok": True}
            else:
                raise ValueError("推理引擎未生成输出图片")'''
    new_cmd = '''            if temp_img.is_file():
                payload = temp_img.read_bytes()
                # 复用 replace_image 逻辑，会自动备份旧图、覆盖目标图片并持久化状态
                self.replace_image(algo_type, image_name, payload)
                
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
                
                return {"ok": True, "result": res_data}
            else:
                raise ValueError("推理引擎未生成输出图片")'''
    text = apply_replace(text, old_cmd, new_cmd, "读取并返回 result 数据")

    old_api = '''                result = session.infer_image(
                    str(payload.get("algoType") or ""),
                    str(payload.get("imageName") or ""),
                )'''
    new_api = '''                result = session.infer_image(
                    str(payload.get("algoType") or ""),
                    str(payload.get("imageName") or ""),
                    helpers=payload.get("helpers")
                )'''
    text = apply_replace(text, old_api, new_api, "API 路由提取 helpers")

    # ================= 2. HTML 布局修改 =================
    old_html = '''          <button id="inferButton" class="label" type="button" style="margin-left: auto;">模型推理</button>'''
    new_html = '''          <button id="calibrateButton" class="label small-btn" type="button" style="margin-left: auto;">标定</button>
          <button id="inferButton" class="label small-btn" type="button">模型推理</button>'''
    text = apply_replace(text, old_html, new_html, "替换按钮栏")

    old_html2 = '''        </div>
        <div class="status-actions">'''
    new_html2 = '''        </div>
        <div id="calibrationPanel" class="calibration-panel" hidden>
          <div class="calibration-header">
            <button id="startPointCalibrate" class="label small-btn" type="button" style="flex:1;">点标定</button>
            <button id="clearCalibrate" class="label small-btn" type="button" style="flex:1;">清空</button>
          </div>
          <div id="calibrationPointList" class="calibration-point-list"></div>
          <div style="font-size:11px; color:var(--muted); margin-top:4px;">算法结果</div>
          <div id="algoResultText" class="algo-result-text">等待推理...</div>
        </div>
        <div class="status-actions">'''
    text = apply_replace(text, old_html2, new_html2, "插入标定面板")

    # ================= 3. CSS 样式修改 =================
    old_css = '''    .summary-chip {
      min-width: 92px;'''
    new_css = '''    .summary-chip {
      min-width: 110px;'''
    text = apply_replace(text, old_css, new_css, "加宽统计数据栏")

    old_css2 = '''    .search-row {'''
    new_css2 = '''    .small-btn {
      font-size: 11px;
      padding: 2px 6px;
      min-height: 24px;
    }
    .calibration-panel {
      border: 1px solid var(--line);
      background: var(--panel-strong);
      padding: 6px;
      margin-bottom: 6px;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .calibration-header {
      display: flex;
      gap: 4px;
    }
    .calibration-point-list {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 4px;
      max-height: 100px;
      overflow-y: auto;
      font-size: 10px;
    }
    .calibration-point-item {
      background: #2b3a4a;
      padding: 2px 4px;
      border-radius: 2px;
      text-align: center;
    }
    .algo-result-text {
      background: #141c24;
      color: #f7e7a6;
      padding: 4px;
      font-size: 10px;
      max-height: 120px;
      overflow-y: auto;
      white-space: pre-wrap;
    }
    .search-row {'''
    text = apply_replace(text, old_css2, new_css2, "插入标定面板 CSS")

    # ================= 4. JS 逻辑修改 =================
    old_js_init = '''      saving: false,
      noticeTimer: null
    };'''
    new_js_init = '''      saving: false,
      noticeTimer: null,
      calibrateMode: false,
      calibrationPoints: []
    };'''
    text = apply_replace(text, old_js_init, new_js_init, "增加标定状态变量")

    old_summary = '''      const counts = {
        1: category.correct ?? category.images.filter(item => item.auditStatus === 1).length,
        2: category.inaccuracy ?? category.images.filter(item => item.auditStatus === 2).length,
        3: category.blur ?? category.images.filter(item => item.auditStatus === 3).length
      };
      $("statusSummary").innerHTML = `
        <div class="summary-chip status-1"><strong>对</strong><span>${counts[1]}</span></div>
        <div class="summary-chip status-2"><strong>错</strong><span>${counts[2]}</span></div>
        <div class="summary-chip status-3"><strong>问题</strong><span>${counts[3]}</span></div>
      `;'''
    new_summary = '''      const counts = {
        1: category.correct ?? category.images.filter(item => item.auditStatus === 1).length,
        2: category.inaccuracy ?? category.images.filter(item => item.auditStatus === 2).length,
        3: category.blur ?? category.images.filter(item => item.auditStatus === 3).length
      };
      const totalMarked = counts[1] + counts[2] + counts[3];
      const accuracy = totalMarked > 0 ? ((counts[1] / totalMarked) * 100).toFixed(1) : "0.0";
      
      $("statusSummary").innerHTML = `
        <div class="summary-chip status-1" title="已确认: ${counts[1]}"><strong>整体准确率</strong><span>${accuracy}%</span></div>
        <div class="summary-chip status-2"><strong>错误数量</strong><span>${counts[2]}</span></div>
        <div class="summary-chip status-3"><strong>问题图片</strong><span>${counts[3]}</span></div>
      `;'''
    text = apply_replace(text, old_summary, new_summary, "修改顶部统计数据计算")

    old_infer_js = '''      try {
        const response = await fetch("/api/infer-image", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            imageName: item.imageName
          })
        });'''
    new_infer_js = '''      try {
        const helpers = app.calibrationPoints.length > 0 ? { points: app.calibrationPoints } : null;
        const response = await fetch("/api/infer-image", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            imageName: item.imageName,
            helpers: helpers
          })
        });'''
    text = apply_replace(text, old_infer_js, new_infer_js, "推理请求添加 helpers")

    old_infer_after = '''        // 直接刷新前端图片显示（因为后端已经覆盖了原图）
        const image = $("mainImage");
        if (image) {
            const base = image.src.split("?")[0];
            image.src = `${base}?t=${Date.now()}`;
        }
        showNotice("推理完成，已自动替换当前点位原图");'''
    new_infer_after = '''        // 直接刷新前端图片显示（因为后端已经覆盖了原图）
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
        showNotice("推理完成，已自动替换当前点位原图");'''
    text = apply_replace(text, old_infer_after, new_infer_after, "显示算法结果")

    old_error_event = '''    $("mainImage").addEventListener("error", () => {'''
    new_events = '''    $("calibrateButton").addEventListener("click", () => {
        const panel = $("calibrationPanel");
        panel.hidden = !panel.hidden;
    });

    $("startPointCalibrate").addEventListener("click", () => {
        app.calibrateMode = !app.calibrateMode;
        $("startPointCalibrate").classList.toggle("active", app.calibrateMode);
        $("mainImage").style.cursor = app.calibrateMode ? "crosshair" : "default";
        if (app.calibrateMode) showNotice("点击图片进行标定点，再次点击按钮结束标定");
    });

    $("clearCalibrate").addEventListener("click", () => {
        app.calibrationPoints = [];
        renderCalibrationPoints();
    });

    $("mainImage").addEventListener("click", e => {
        if (!app.calibrateMode) return;
        const img = e.target;
        const rect = img.getBoundingClientRect();
        const scaleX = img.naturalWidth / rect.width;
        const scaleY = img.naturalHeight / rect.height;
        const x = Math.round((e.clientX - rect.left) * scaleX);
        const y = Math.round((e.clientY - rect.top) * scaleY);
        app.calibrationPoints.push({x, y});
        renderCalibrationPoints();
    });

    function renderCalibrationPoints() {
        const list = $("calibrationPointList");
        if (!list) return;
        list.innerHTML = app.calibrationPoints.map((p, i) => 
            `<div class="calibration-point-item">${i+1}: (${p.x}, ${p.y})</div>`
        ).join("");
    }

    $("mainImage").addEventListener("error", () => {'''
    text = apply_replace(text, old_error_event, new_events, "添加标定事件交互")

    write_text(INTERACTIVE_FILE, text, "interactive patch")

def main():
    global IS_DRY_RUN
    parser = argparse.ArgumentParser(description="Add Calibration and Infer UI")
    parser.add_argument("--dry-run", action="store_true", help="Only check if patches can be applied")
    args = parser.parse_args()
    
    IS_DRY_RUN = args.dry_run
    if IS_DRY_RUN:
        print(">>> Dry-Run 模式：只检查替换匹配情况，不实际修改文件。 <<<")
    
    print(f"Root: {ROOT}")
    
    if not IS_DRY_RUN:
        backup(INTERACTIVE_FILE)
    
    apply_patch()
    
    if IS_DRY_RUN:
        print("\n>>> Dry-Run 检查完成。如无 WARN 或错误，可去掉 --dry-run 正式执行。 <<<")
    else:
        print("\n>>> 补丁全部应用成功。 <<<")

if __name__ == "__main__":
    main()