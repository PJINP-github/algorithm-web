#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Patch: metadata editor for offline review page.

Adds three input fields (projectSN / stationSN / stationName) to the review
sidebar, saves each field on blur, and injects the new values into both
accuracy.json and image.json when exporting the reviewed package.

Idempotent: re-running is safe.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path


def find_project_root(start: Path) -> Path:
    current = start.resolve()
    for parent in [current, *current.parents]:
        if (parent / "Cargo.toml").is_file() and (parent / "model").is_dir():
            return parent
    raise SystemExit(f"cannot locate project root (need Cargo.toml + model/): {start}")


ROOT = find_project_root(Path(__file__).resolve().parent)
TARGET = (
    ROOT
    / "model"
    / "Offline_Package_Organization-tag-0.0.12+python"
    / "interactive_mode.py"
)


def backup_target(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = ROOT / "tools" / "upload" / f".backup-metadata-editor-{stamp}"
    rel = path.relative_to(ROOT)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(path.read_bytes())
    print(f"[BACKUP] {rel}")
    return backup_root


def read_text(path: Path) -> tuple[str, str, bytes]:
    raw = path.read_bytes()
    bom = b""
    if raw.startswith(b"\xef\xbb\xbf"):
        bom = b"\xef\xbb\xbf"
        raw = raw[3:]
    if b"\r\n" in raw:
        newline = "\r\n"
        raw = raw.replace(b"\r\n", b"\n")
    else:
        newline = "\n"
    return raw.decode("utf-8"), newline, bom


def write_text(path: Path, text: str, newline: str, bom: bytes) -> None:
    data = (
        text.replace("\n", newline).encode("utf-8")
        if newline != "\n"
        else text.encode("utf-8")
    )
    if bom:
        data = bom + data
    path.write_bytes(data)


def normalize_block(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n")


def apply_patches(path: Path, patches: list[tuple[str, str, str]]) -> int:
    text, newline, bom = read_text(path)
    applied = 0
    for label, old_raw, new_raw in patches:
        old = normalize_block(old_raw)
        new = normalize_block(new_raw)
        if new in text:
            print(f"[SKIP] {label}")
            continue
        count = text.count(old)
        if count != 1:
            raise RuntimeError(
                f"{label}: old matched {count} times (expected 1); "
                "file may have changed, adjust the old string"
            )
        text = text.replace(old, new, 1)
        applied += 1
        print(f"[OK] {label}")
    if applied:
        write_text(path, text, newline, bom)
    return applied


PATCHES: list[tuple[str, str, str]] = [
    # 1. import find_metadata_value
    (
        "import find_metadata_value",
        "from annotation_db import AnnotationDatabase\n",
        "from annotation_db import AnnotationDatabase, find_metadata_value\n",
    ),
    # 2. remove brand from topbar
    (
        "topbar remove brand",
        '''    <header class="topbar">
      <div class="brand">巡视点位确认</div>
      <div id="topStats" class="top-stats"></div>
      <div id="statusSummary" class="status-summary"></div>
    </header>''',
        '''    <header class="topbar">
      <div id="topStats" class="top-stats"></div>
      <div id="statusSummary" class="status-summary"></div>
    </header>''',
    ),
    # 3. metadata inputs in info-panel
    (
        "info-panel metadata editor",
        '''      <aside class="info-panel">
        <div class="search-row">
          <input id="pointSearchInput" type="search" placeholder="搜索点位名称，回车跳转" autocomplete="off">
          <button id="pointSearchButton" type="button">搜索</button>
        </div>''',
        '''      <aside class="info-panel">
        <div class="metadata-editor">
          <input id="projectSNInput" class="metadata-input" type="text" placeholder="projectSN" title="projectSN" data-field="projectSN" autocomplete="off">
          <input id="stationSNInput" class="metadata-input" type="text" placeholder="stationSN" title="stationSN" data-field="stationSN" autocomplete="off">
          <input id="stationNameInput" class="metadata-input" type="text" placeholder="stationName" title="stationName" data-field="stationName" autocomplete="off">
        </div>
        <div class="search-row">
          <input id="pointSearchInput" type="search" placeholder="搜索点位名称，回车跳转" autocomplete="off">
          <button id="pointSearchButton" type="button">搜索</button>
        </div>''',
    ),
    # 4. CSS for metadata editor (before .status-actions)
    (
        "metadata editor CSS",
        '''    .status-actions {
      display: grid;
      gap: 8px;
      margin-top: auto;
    }''',
        '''    .metadata-editor {
      display: flex;
      flex-direction: column;
      gap: 2px;
      margin-bottom: 6px;
    }
    .metadata-input {
      width: 100%;
      height: 20px;
      padding: 0 4px;
      font: inherit;
      font-size: 10px;
      border: 1px solid var(--line);
      border-radius: 3px;
      background: var(--panel-strong);
      color: var(--text);
      outline: none;
      box-sizing: border-box;
    }
    .metadata-input::placeholder {
      color: var(--muted);
      font-size: 10px;
    }
    .metadata-input:focus {
      border-color: var(--blue);
    }
    .status-actions {
      display: grid;
      gap: 8px;
      margin-top: auto;
    }''',
    ),
    # 5. JS helper functions + applyState hook
    (
        "js applyMetadataInputs + saveMetadataField",
        '''    function applyState(state) {
      app.categories = state.categories || [];
      app.defaultZoom = Number(state.defaultZoom || 1);''',
        '''    function applyMetadataInputs(metadata) {
      const fields = ['projectSN', 'stationSN', 'stationName'];
      fields.forEach(field => {
        const input = document.getElementById(field + 'Input');
        if (!input) return;
        const lastSynced = input.dataset.lastSynced;
        if (lastSynced !== undefined && input.value !== lastSynced) return;
        const newValue = String(metadata?.[field] ?? '');
        input.value = newValue;
        input.dataset.lastSynced = newValue;
      });
    }
    async function saveMetadataField(field) {
      const input = document.getElementById(field + 'Input');
      if (!input) return;
      const value = input.value.trim();
      const lastSynced = input.dataset.lastSynced || '';
      if (!value) {
        input.value = lastSynced;
        showNotice(field + ' 不能为空', true);
        return;
      }
      if (value === lastSynced) return;
      try {
        const response = await fetch('/api/update-metadata', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({field, value})
        });
        const result = await response.json();
        if (!response.ok) {
          input.value = lastSynced;
          throw new Error(result.error || '保存失败');
        }
        input.dataset.lastSynced = value;
        input.value = value;
        showNotice(field + ' 已保存');
      } catch (error) {
        input.value = lastSynced;
        showNotice(error.message, true);
      }
    }
    function applyState(state) {
      app.categories = state.categories || [];
      applyMetadataInputs(state.metadata);
      app.defaultZoom = Number(state.defaultZoom || 1);''',
    ),
    # 6. JS blur binding
    (
        "js metadata blur binding",
        '''    $("pointSearchButton").addEventListener("click", () => {
      searchPointName().catch(error => showNotice(error.message, true));
    });''',
        '''    ['projectSN', 'stationSN', 'stationName'].forEach(field => {
      const input = document.getElementById(field + 'Input');
      if (!input) return;
      input.addEventListener('blur', () => {
        saveMetadataField(field).catch(error => showNotice(error.message, true));
      });
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          input.blur();
        }
      });
    });
    $("pointSearchButton").addEventListener("click", () => {
      searchPointName().catch(error => showNotice(error.message, true));
    });''',
    ),
    # 7. Python __init__ metadata init
    (
        "review session init metadata",
        '''        self.accuracy = load_json(self.accuracy_path)
        data = self.accuracy.get("data", {})
        fallback_audit_time = _format_archive_time(data.get("taskRunTime")) or "-"''',
        '''        self.accuracy = load_json(self.accuracy_path)
        self.metadata = self._load_metadata()
        data = self.accuracy.get("data", {})
        fallback_audit_time = _format_archive_time(data.get("taskRunTime")) or "-"''',
    ),
    # 8. Python metadata methods
    (
        "review session metadata methods",
        "    def _project_root_for_inference(self) -> Path:",
        '''    def _load_metadata(self) -> dict[str, str]:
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
    def _project_root_for_inference(self) -> Path:''',
    ),    # 9. Python state() include metadata
    (
        "state include metadata",
        '''            return {
                "package": self.input_package.name,
                "categories": categories,
                "allMarked": all_marked(self.accuracy),''',
        '''            return {
                "package": self.input_package.name,
                "categories": categories,
                "metadata": dict(self.metadata),
                "allMarked": all_marked(self.accuracy),''',
    ),
    # 10. inject_metadata + export signature
    (
        "inject_metadata + export signature",
        '''def export_reviewed_package(
    input_package: Path,
    output_root: Path,
    accuracy: dict[str, Any],
    save_problem_images: bool,
    source_accuracy_root: Path | None = None,
    source_image_root: Path | None = None,
) -> Path:''',
        '''def inject_metadata(obj: Any, metadata: dict[str, str]) -> Any:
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
def export_reviewed_package(
    input_package: Path,
    output_root: Path,
    accuracy: dict[str, Any],
    save_problem_images: bool,
    source_accuracy_root: Path | None = None,
    source_image_root: Path | None = None,
    metadata: dict[str, str] | None = None,
) -> Path:''',
    ),
    # 11. export inject metadata
    (
        "export inject metadata",
        '''    accuracy_json = find_single_file(accuracy_root, "accuracy.json")
    find_single_file(image_root, "image.json")
    exported_accuracy = prepare_accuracy_for_export(
        accuracy,
        report_time=report_time,
        save_problem_images=save_problem_images,
    )
    write_json(accuracy_json, exported_accuracy)''',
        '''    accuracy_json = find_single_file(accuracy_root, "accuracy.json")
    image_json_path = find_single_file(image_root, "image.json")
    exported_accuracy = prepare_accuracy_for_export(
        accuracy,
        report_time=report_time,
        save_problem_images=save_problem_images,
    )
    if metadata:
        inject_metadata(exported_accuracy, metadata)
    write_json(accuracy_json, exported_accuracy)
    if metadata:
        try:
            image_json = load_json(image_json_path)
            if isinstance(image_json, (dict, list)):
                inject_metadata(image_json, metadata)
                write_json(image_json_path, image_json)
            else:
                logging.warning(
                    "image.json 不是对象/数组，跳过 metadata 注入: %s",
                    image_json_path,
                )
        except Exception as exc:
            logging.warning("image.json metadata 注入失败: %s (%s)", image_json_path, exc)''',
    ),
    # 12. export pass metadata
    (
        "export pass metadata",
        '''            self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
            )''',
        '''            self.exported = export_reviewed_package(
                self.input_package,
                self.output_root,
                self.accuracy,
                self.save_problem_images,
                source_accuracy_root=self.accuracy_root,
                source_image_root=self.image_root,
                metadata=dict(self.metadata),
            )''',
    ),
    # 13. HTTP handler
    (
        "api update-metadata handler",
        '''            if parsed.path == "/api/mark":
                if session is None:
                    raise ValueError("尚未导入离线包")
                result = session.mark(''',
        '''            if parsed.path == "/api/update-metadata":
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
                result = session.mark(''',
    ),
]


def main() -> int:
    if not TARGET.is_file():
        print(f"[ERROR] target not found: {TARGET}", file=sys.stderr)
        return 1
    print(f"[ROOT] {ROOT}")
    print(f"[TARGET] {TARGET.relative_to(ROOT)}")
    backup_target(TARGET)
    try:
        applied = apply_patches(TARGET, PATCHES)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"[DONE] applied {applied} patch(es)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())