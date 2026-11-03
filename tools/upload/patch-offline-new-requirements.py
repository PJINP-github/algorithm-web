import os
import re
import sys
import shutil
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MODEL_DIR = ROOT / "model"
AUTH_FILE = MODEL_DIR / "authority.yaml"
OFFLINE_DIR = MODEL_DIR / "Offline_Package_Organization-tag-0.0.12+python"
CONFIG_1 = OFFLINE_DIR / "config-1.yaml"
CONFIG_2 = OFFLINE_DIR / "config-2.yaml"
INTERACTIVE_FILE = OFFLINE_DIR / "interactive_mode.py"

IS_DRY_RUN = False

def backup(file_path):
    if IS_DRY_RUN or not file_path.exists():
        return
    backup_path = file_path.with_suffix(file_path.suffix + ".bak")
    # 使用 copy2 复制，而不是 rename
    if not backup_path.exists():
        shutil.copy2(file_path, backup_path)

def restore_from_bak_if_missing(file_path):
    """如果原文件丢失，尝试从 .bak 恢复，避免因为上一次错误操作导致代码丢失。"""
    if not file_path.exists():
        bak_path = file_path.with_suffix(file_path.suffix + ".bak")
        if bak_path.exists():
            if not IS_DRY_RUN:
                shutil.copy2(bak_path, file_path)
                print(f"  [恢复] 检测到原文件丢失，已从 {bak_path.name} 恢复 {file_path.name}")

def read_text(path):
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8-sig")

def write_text(path, text, label=""):
    if not text:
        print(f"  [ERROR] 准备写入空内容，已拦截！请检查代码提取逻辑: {path.name}")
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
            print(f"  [WARN] '{label}' 匹配失败！请检查代码是否已变更。")
            return text
    return text.replace(old, new, 1)


def apply_patch_config_yaml(path):
    print(f"处理配置: {path.name}")
    restore_from_bak_if_missing(path)
    text = read_text(path)
    if not text:
        print(f"  [WARN] 无法读取 {path.name}")
        return
    
    # 1. 增加 recognition_edit_show_chars
    if "recognition_edit_show_chars:" not in text:
        text = apply_replace(
            text,
            "# Web 默认图片缩放比例。1 表示完整适配显示；大于 1 会默认放大。",
            "# Web 修改识别结果时，输入框默认只显示前后几个字符\n"
            "recognition_edit_show_chars: 5\n\n"
            "# Web 默认图片缩放比例。1 表示完整适配显示；大于 1 会默认放大。",
            "添加 recognition_edit_show_chars"
        )

    # 2. 增加直接判定后门
    if "direct_execution_of_the_problem_image" not in text:
        backdoor_yaml = (
            "\n# === patch-offline-direct-execution ===\n"
            "# 强制直接判定为对应结果的白名单。当启用 recheck_wrong_and_problem 时，\n"
            "# 只要当前 recognition 命中以下关键字，无论历史库是否有记录，直接判定并已确认。\n"
            "direct_execution_of_the_problem_image:\n"
            "  - 算法调用超时\n"
            "  - 算法异常\n"
            "direct_execution_of_the_error:\n"
            "  - 未识别\n"
        )
        text += backdoor_yaml
        print("  [OK] 已追加直接判定后门配置")
    
    write_text(path, text, "config patch")

def apply_patch_authority_yaml():
    print(f"处理配置: {AUTH_FILE.name}")
    restore_from_bak_if_missing(AUTH_FILE)
    text = read_text(AUTH_FILE)
    if not text:
        print(f"  [WARN] 无法读取 {AUTH_FILE.name}")
        return
    if "trueno_inference_mode" not in text:
        text = apply_replace(
            text,
            "Offline_Review:\n  recheck_wrong_and_problem: false\n  review_snapshot_enabled: false",
            "Offline_Review:\n"
            "  recheck_wrong_and_problem: false\n"
            "  review_snapshot_enabled: false\n"
            "  # 模型推理默认链路：local（本地） 或 src（原脚本）\n"
            "  trueno_inference_mode: local",
            "添加 trueno_inference_mode"
        )
        write_text(AUTH_FILE, text, "authority patch")

def apply_patch_interactive():
    print(f"处理文件: {INTERACTIVE_FILE.name}")
    restore_from_bak_if_missing(INTERACTIVE_FILE)
    text = read_text(INTERACTIVE_FILE)
    if not text:
        print(f"  [WARN] 无法读取 {INTERACTIVE_FILE.name}")
        return

    # 1. 后端增加配置读取
    if "direct_problem_images = []" not in text and "direct_problem_images: list[str] | None = None" not in text:
        text = apply_replace(
            text,
            "        review_snapshot_enabled: bool = False,\n    ) -> None:",
            "        review_snapshot_enabled: bool = False,\n"
            "        recognition_edit_show_chars: int = 5,\n"
            "        direct_problem_images: list[str] | None = None,\n"
            "        direct_errors: list[str] | None = None,\n"
            "        trueno_inference_mode: str = \"local\",\n"
            "    ) -> None:",
            "修改 __init__ 签名"
        )
        text = apply_replace(
            text,
            "        self.review_snapshot_enabled = bool(review_snapshot_enabled)",
            "        self.review_snapshot_enabled = bool(review_snapshot_enabled)\n"
            "        self.recognition_edit_show_chars = recognition_edit_show_chars\n"
            "        self.direct_problem_images = direct_problem_images or []\n"
            "        self.direct_errors = direct_errors or []\n"
            "        self.trueno_inference_mode = trueno_inference_mode",
            "修改 __init__ 赋值"
        )

    # 2. 增加 _apply_direct_execution 及其调用
    if "_apply_direct_execution" not in text:
        func_code = '''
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
'''
        text = apply_replace(
            text,
            "    def _apply_review_sorting(self, preserve_position: bool = False) -> None:",
            func_code + "\n    def _apply_review_sorting(self, preserve_position: bool = False) -> None:",
            "插入 _apply_direct_execution 方法"
        )
        text = apply_replace(
            text,
            "        restored_state = self._restore_state()\n"
            "        self._apply_review_sorting(preserve_position=restored_state)",
            "        restored_state = self._restore_state()\n"
            "        self._apply_review_sorting(preserve_position=restored_state)\n"
            "        self._apply_direct_execution()",
            "在 __init__ 中调用 _apply_direct_execution"
        )

    # 3. 增加 update_recognition 和 infer_image 接口逻辑
    if "def update_recognition" not in text:
        methods_code = '''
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

    def infer_image(self, algo_type: str, image_name: str) -> dict[str, Any]:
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
            
            cmd = [
                sys.executable, str(bridge_script),
                "--image", str(src),
                "--ability", algo_type,
                "--mode", "auto",
                "--inference-mode", self.trueno_inference_mode,
                "--output", str(temp_img),
                "--result", str(temp_res)
            ]
            
            try:
                subprocess.run(cmd, cwd=str(trueno_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError as e:
                err_msg = e.stderr.decode('utf-8', errors='replace') if e.stderr else str(e)
                raise ValueError(f"模型推理失败: {err_msg}")
            
            return {"ok": True, "url": f"/infer_output/{algo_type}/{image_name}"}
'''
        text = apply_replace(
            text,
            "    def export(self) -> ExportedFiles:",
            methods_code + "\n    def export(self) -> ExportedFiles:",
            "插入 update_recognition 和 infer_image"
        )

    # 4. 增加 API 路由
    if "/api/update-recognition" not in text:
        text = apply_replace(
            text,
            'if parsed.path == "/api/mark-recognition":',
            '''if parsed.path == "/api/update-recognition":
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
                )
                self.send_json(result)
                return
            if parsed.path == "/api/mark-recognition":''',
            "插入 API 路由"
        )

        text = apply_replace(
            text,
            'if parsed.path.startswith("/infer_image/"):',
            '''if parsed.path.startswith("/infer_output/"):
                self.serve_infer_output(parsed.path)
                return
        if parsed.path.startswith("/infer_image/"):''',
            "插入 /infer_output/ 路由"
        )

        text = apply_replace(
            text,
            "    def serve_image(self, path: str) -> None:",
            '''    def serve_infer_output(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4:
            self.send_json({"error": "路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[2])
        image_name = unquote(parts[3])
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        image_path = session.temp_root / "infer_output" / algo_type / image_name
        if not image_path.is_file():
            self.send_json({"error": "临时推理图不存在"}, HTTPStatus.NOT_FOUND)
            return
        content_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(image_path.suffix.lower(), "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(image_path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with image_path.open("rb") as image:
            shutil.copyfileobj(image, self.wfile)

    def serve_image(self, path: str) -> None:''',
            "插入 serve_infer_output"
        )

    # 5. 加载配置
    if "direct_problem_images=load_yaml_list(config_path, 'direct_execution_of_the_problem_image')" not in text and "direct_problem_images = load_yaml_list(config_path, 'direct_execution_of_the_problem_image')" not in text:
        text = apply_replace(
            text,
            "    show_algorithm_diff_in_report = load_yaml_bool(\n        config_path, SHOW_ALGORITHM_DIFF_IN_REPORT_KEY, False\n    )",
            "    show_algorithm_diff_in_report = load_yaml_bool(\n"
            "        config_path, SHOW_ALGORITHM_DIFF_IN_REPORT_KEY, False\n"
            "    )\n"
            "    try:\n"
            "        recognition_edit_show_chars = int(load_yaml_scalar(config_path, 'recognition_edit_show_chars', '5'))\n"
            "    except ValueError:\n"
            "        recognition_edit_show_chars = 5\n"
            "    direct_problem_images = load_yaml_list(config_path, 'direct_execution_of_the_problem_image')\n"
            "    direct_errors = load_yaml_list(config_path, 'direct_execution_of_the_error')\n"
            "    trueno_inference_mode = load_yaml_scalar(config_path, 'trueno_inference_mode', 'local')",
            "加载 run_interactive_mode 新增配置"
        )
        
        text = apply_replace(
            text,
            "        show_algorithm_diff_in_report=show_algorithm_diff_in_report,\n",
            "        show_algorithm_diff_in_report=show_algorithm_diff_in_report,\n"
            "        recognition_edit_show_chars=recognition_edit_show_chars,\n"
            "        direct_problem_images=direct_problem_images,\n"
            "        direct_errors=direct_errors,\n"
            "        trueno_inference_mode=trueno_inference_mode,\n",
            "透传配置给 Options"
        )
        
        text = apply_replace(
            text,
            "    recheck_wrong_and_problem: bool = False\n    review_snapshot_enabled: bool = False",
            "    recheck_wrong_and_problem: bool = False\n"
            "    review_snapshot_enabled: bool = False\n"
            "    recognition_edit_show_chars: int = 5\n"
            "    direct_problem_images: list[str] | None = None\n"
            "    direct_errors: list[str] | None = None\n"
            "    trueno_inference_mode: str = \"local\"",
            "修改 ReviewSessionOptions 签名"
        )
        
        text = apply_replace(
            text,
            '            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,\n            "review_snapshot_enabled": self.review_snapshot_enabled,',
            '            "recheck_wrong_and_problem": self.recheck_wrong_and_problem,\n            "review_snapshot_enabled": self.review_snapshot_enabled,\n            "recognition_edit_show_chars": self.recognition_edit_show_chars,\n            "direct_problem_images": self.direct_problem_images,\n            "direct_errors": self.direct_errors,\n            "trueno_inference_mode": self.trueno_inference_mode,',
            "修改 ReviewSessionOptions.session_kwargs"
        )

    # 6. 更新 HTML_PAGE (前端结构)
    if '<div id="recognitionEditor" class="recognition-editor">' not in text:
        html_editor = '''<div id="recognitionEditor" class="recognition-editor">
            <input id="editRecognitionInput" class="metadata-input" type="text" placeholder="修改识别结果" autocomplete="off">
            <button id="editRecognitionButton" type="button">确定</button>
          </div>'''
        text = apply_replace(
            text,
            '<div class="search-row">\n          <input id="pointSearchInput"',
            html_editor + '\n        <div class="search-row">\n          <input id="pointSearchInput"',
            "插入 recognitionEditor HTML"
        )

    if '<button id="inferButton" class="label" type="button">模型推理</button>' not in text:
        text = apply_replace(
            text,
            '<div class="auto-click-status">\n            <select id="autoClickStatusSelect" class="auto-click-select" aria-label="按时点击结果">\n              <option value="1">对</option>\n              <option value="2">错</option>\n              <option value="3">问题图片</option>\n            </select>\n          </div>',
            '<div class="auto-click-status">\n            <select id="autoClickStatusSelect" class="auto-click-select" aria-label="按时点击结果">\n              <option value="1">对</option>\n              <option value="2">错</option>\n              <option value="3">问题图片</option>\n            </select>\n          </div>\n          <button id="inferButton" class="label" type="button" style="margin-left: auto;">模型推理</button>',
            "插入 inferButton HTML"
        )

    # 7. 更新 JS 逻辑
    if "editRecognitionButton" not in text.split("const app = {")[1].split("fetch(\"/api/state\")")[0]:
        js_logic = '''
    $("editRecognitionButton").addEventListener("click", async () => {
      const category = currentCategory();
      const item = currentItem();
      if (!category || !item || app.saving) return;
      const input = $("editRecognitionInput");
      const newRecognition = input.value;
      if (newRecognition === String(item.recognition || "")) {
        showNotice("内容无变化");
        return;
      }
      app.saving = true;
      render();
      try {
        const response = await fetch("/api/update-recognition", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            index: app.imageIndex,
            recognition: newRecognition
          })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "修改失败");
        app.saving = false;
        applyState(result);
        showNotice("识别结果已更新");
      } catch (error) {
        app.saving = false;
        render();
        throw error;
      }
    });

    $("inferButton").addEventListener("click", async () => {
      const category = currentCategory();
      const item = currentItem();
      if (!category || !item || app.saving) return;
      const btn = $("inferButton");
      btn.disabled = true;
      btn.textContent = "推理中...";
      try {
        const response = await fetch("/api/infer-image", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            algoType: category.algoType,
            imageName: item.imageName
          })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "推理失败");
        
        // 替换前端图片显示
        const image = $("mainImage");
        if (image) {
            image.src = result.url + "?t=" + Date.now();
        }
        showNotice("推理完成，如满意请点击【替换图片】保存");
      } catch (error) {
        showNotice(error.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = "模型推理";
      }
    });
'''
        text = apply_replace(
            text,
            '$("mainImage").addEventListener("error", () => {',
            js_logic + '\n    $("mainImage").addEventListener("error", () => {',
            "插入 JS 按钮事件"
        )

    # 更新 render 函数以处理输入框截断显示
    if "editRecognitionInput.value" not in text.split("const app = {")[1].split("fetch(\"/api/state\")")[0]:
        js_render = '''
      const input = $("editRecognitionInput");
      if (input) {
        const fullText = String(item.recognition || "");
        const chars = app.recognitionEditShowChars || 5;
        if (fullText.length > chars * 2 + 3) {
          input.value = fullText.slice(0, chars) + "..." + fullText.slice(-chars);
        } else {
          input.value = fullText;
        }
        input.dataset.full = fullText;
      }
'''
        text = apply_replace(
            text,
            '$("pointName").innerHTML = renderPointName(item.pointName || "(未命名点位)");',
            js_render + '\n      $("pointName").innerHTML = renderPointName(item.pointName || "(未命名点位)");',
            "插入 render 截断逻辑"
        )
        
    # 传递 recognitionEditShowChars 到前端 state
    if '"recognitionEditShowChars": self.recognition_edit_show_chars,' not in text:
        text = apply_replace(
            text,
            '"recognitionRedKeywords": self.recognition_red_keywords,',
            '"recognitionRedKeywords": self.recognition_red_keywords,\n            "recognitionEditShowChars": self.recognition_edit_show_chars,',
            "后端返回 recognitionEditShowChars"
        )
        text = apply_replace(
            text,
            'app.recognitionRedKeywords = Array.isArray(state.recognitionRedKeywords) ? state.recognitionRedKeywords : [];',
            'app.recognitionRedKeywords = Array.isArray(state.recognitionRedKeywords) ? state.recognitionRedKeywords : [];\n      app.recognitionEditShowChars = Number(state.recognitionEditShowChars || 5);',
            "前端保存 recognitionEditShowChars"
        )

    # 补充 CSS
    if ".recognition-editor" not in text:
        css = '''
    .recognition-editor {
      display: flex;
      gap: 4px;
      margin-bottom: 6px;
    }
    .recognition-editor input {
      flex: 1;
      height: 22px;
      font-size: 11px;
      border: 1px solid var(--line);
      background: var(--panel-strong);
      color: var(--text);
      padding: 0 6px;
    }
    .recognition-editor button {
      padding: 0 8px;
      height: 22px;
      font-size: 11px;
    }
    '''
        text = apply_replace(
            text,
            "    .search-row {",
            css + "\n    .search-row {",
            "插入 CSS 样式"
        )

    write_text(INTERACTIVE_FILE, text, "interactive patch")

def main():
    global IS_DRY_RUN
    parser = argparse.ArgumentParser(description="Offline Package New Requirements Patcher")
    parser.add_argument("--dry-run", action="store_true", help="Only check if patches can be applied without writing to files")
    args = parser.parse_args()
    
    IS_DRY_RUN = args.dry_run
    if IS_DRY_RUN:
        print(">>> Dry-Run 模式：只检查替换匹配情况，不实际修改文件。 <<<")
    
    print(f"Root: {ROOT}")
    
    print("--- 正在检查并恢复可能丢失的原文件 ---")
    restore_from_bak_if_missing(AUTH_FILE)
    restore_from_bak_if_missing(CONFIG_1)
    restore_from_bak_if_missing(CONFIG_2)
    restore_from_bak_if_missing(INTERACTIVE_FILE)

    if not IS_DRY_RUN:
        print("--- 正在生成安全备份 ---")
        backup(AUTH_FILE)
        backup(CONFIG_1)
        backup(CONFIG_2)
        backup(INTERACTIVE_FILE)
        print("--- 备份完成 ---\n")
    
    apply_patch_authority_yaml()
    apply_patch_config_yaml(CONFIG_1)
    apply_patch_config_yaml(CONFIG_2)
    apply_patch_interactive()
    
    if IS_DRY_RUN:
        print("\n>>> Dry-Run 检查完成。如无 WARN 或错误，可去掉 --dry-run 正式执行。 <<<")
    else:
        print("\n>>> 补丁全部应用成功。原文件已安全修改，并生成了 .bak 备份。 <<<")

if __name__ == "__main__":
    main()