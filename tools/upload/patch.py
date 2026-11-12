#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py - 离线包工具：文件搜索、分页、JSON 缓存、置顶、时间绑定、下载权限与严格过滤。"""
import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

def find_root(start: Path) -> Path:
    current = start.resolve()
    while current != current.parent:
        if (current / "Cargo.toml").is_file() and (current / "model").is_dir():
            return current
        current = current.parent
    raise SystemExit(f"未找到项目根（含 Cargo.toml 和 model/）: {start}")

def read_text(path: Path) -> tuple[str, bool, str]:
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    return text, bom, newline

def write_text(path: Path, text: str, bom: bool, newline: str) -> None:
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    payload = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
    path.write_bytes(payload)

def apply_patch(path: Path, label: str, old_text: str, new_text: str, dry_run: bool) -> bool:
    text, bom, newline = read_text(path)
    if new_text in text:
        print(f"[SKIP] {path.name}: {label}（已完成）")
        return False
    count = text.count(old_text)
    if count != 1:
        raise RuntimeError(f"{path.name}: 未匹配或匹配次数异常 [{label}] 命中 {count} 次")
    text = text.replace(old_text, new_text, 1)
    if not dry_run:
        write_text(path, text, bom, newline)
    print(f"[OK] {path.name}: {label}")
    return True

def backup(path: Path, root: Path, tag: str) -> None:
    backup_root = root / "tools" / "upload" / f".backup-{tag}-{datetime.now():%Y%m%d-%H%M%S}"
    rel = path.relative_to(root)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    print(f"[BACKUP] {rel} -> {target}")

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    root = Path(args.root) if args.root else find_root(Path(__file__).resolve().parent)
    js_file = root / "src" / "views" / "workspace" / "workspace.js"
    rs_file = root / "src" / "handlers" / "workspace.rs"
    models_file = root / "src" / "models.rs"
    bat_file = root / "tools" / "upload" / "run.bat"

    for p in (js_file, rs_file, models_file, bat_file):
        if not p.is_file():
            print(f"[ERROR] 缺少文件: {p}", file=sys.stderr)
            return 1

    tag = "offline-file-search-v5"
    if not args.dry_run:
        for p in (js_file, rs_file, models_file, bat_file):
            backup(p, root, tag)

    # ==========================================
    # 1. 修改 src/models.rs：FileInfo 派生 Deserialize
    # ==========================================
    apply_patch(models_file, "FileInfo 添加 Deserialize",
        "#[derive(serde::Serialize, Clone)]\npub struct FileInfo {",
        "#[derive(serde::Serialize, serde::Deserialize, Clone)]\npub struct FileInfo {",
        args.dry_run)

    # ==========================================
    # 2. 修改 workspace.js
    # ==========================================
    
    # 2.1 插入 HTML 结构
    old_html = """            <div class="section-head">
                <h3>处理文件</h3>
            </div>"""
    new_html = """            <div class="section-head">
                <h3>处理文件</h3>
                <div class="file-pagination-controls" id="file-pagination-controls" style="display:none; align-items:center; gap:8px; margin-left:auto;">
                    <input type="text" id="file-search-input" placeholder="搜索" style="width: 4.5em; padding: 4px 6px; font-size: 12px; border: 1px solid var(--line); border-radius: 4px; background: var(--panel); color: var(--text); outline: none;">
                    <button type="button" id="file-prev-btn" class="download-button">上一页</button>
                    <button type="button" id="file-next-btn" class="download-button">下一页</button>
                </div>
            </div>"""
    
    text, bom, newline = read_text(js_file)
    if new_html not in text:
        count = text.count(old_html)
        if count != 2:
            raise RuntimeError(f"workspace.js: HTML模板匹配异常，命中 {count} 次")
        text = text.replace(old_html, new_html)
        if not args.dry_run:
            write_text(js_file, text, bom, newline)
        print("[OK] workspace.js: 插入 HTML 分页控件")
    else:
        print("[SKIP] workspace.js: HTML 分页控件已存在")

    # 2.2 state 对象增加 fileSearchQuery
    apply_patch(js_file, "state 增加 fileSearchQuery",
        "    filePage: 0,",
        "    filePage: 0,\n    fileSearchQuery: \"\",",
        args.dry_run)

    # 2.3 替换 renderFiles 中的排序部分，去除前端强制排序
    old_render_sort_v2 = """    let files = [];
    if (state.activeModel === "offline") {
        visibleFiles.sort((a, b) => {
            const ma = Number(a.modified) || 0;
            const mb = Number(b.modified) || 0;
            return mb - ma;
        });
        if (state.fileSearchQuery) {"""
    new_render_sort = """    let files = [];
    if (state.activeModel === "offline") {
        if (state.fileSearchQuery) {"""
    
    text, bom, newline = read_text(js_file)
    if new_render_sort in text:
        print("[SKIP] workspace.js: 移除 renderFiles 中的本地强制排序（已完成）")
    elif old_render_sort_v2 in text:
        text = text.replace(old_render_sort_v2, new_render_sort, 1)
        if not args.dry_run: write_text(js_file, text, bom, newline)
        print("[OK] workspace.js: 移除 renderFiles 中的本地强制排序（替换旧版）")
    else:
        old_render_sort_v1 = """    const files = visibleFiles.slice(0, FILE_LIST_LIMIT);
    if (!files.length) {"""
        new_render_sort_v1 = """    let files = [];
    if (state.activeModel === "offline") {
        if (state.fileSearchQuery) {
            const query = state.fileSearchQuery.toLowerCase();
            visibleFiles = visibleFiles.filter(file => {
                const name = (file.display_name || file.name || file.path).toLowerCase();
                return name.includes(query);
            });
        }
        const total = visibleFiles.length;
        const totalPages = Math.max(1, Math.ceil(total / FILE_LIST_LIMIT));
        state.filePage = Math.min(Math.max(state.filePage, 0), totalPages - 1);
        
        const start = state.filePage * FILE_LIST_LIMIT;
        files = visibleFiles.slice(start, start + FILE_LIST_LIMIT);
        
        const prevBtn = $("#file-prev-btn");
        const nextBtn = $("#file-next-btn");
        if (prevBtn) prevBtn.disabled = state.filePage <= 0;
        if (nextBtn) nextBtn.disabled = state.filePage >= totalPages - 1;
    } else {
        files = visibleFiles.slice(0, FILE_LIST_LIMIT);
    }
    if (!files.length) {"""
        if old_render_sort_v1 in text:
            text = text.replace(old_render_sort_v1, new_render_sort_v1, 1)
            if not args.dry_run: write_text(js_file, text, bom, newline)
            print("[OK] workspace.js: 添加 renderFiles 分页逻辑")

    # 2.4 确保事件绑定存在
    apply_patch(js_file, "renderPanel 调用 bindFileControls",
        "    renderTools();\n    renderActions();\n}",
        "    renderTools();\n    renderActions();\n    bindFileControls();\n}",
        args.dry_run)

    apply_patch(js_file, "renderGenericPanel 调用 bindFileControls",
        "    renderGenericImports(model);\n    renderGenericParameters(model);\n    renderActions();\n    fitGenericRows();\n}",
        "    renderGenericImports(model);\n    renderGenericParameters(model);\n    renderActions();\n    fitGenericRows();\n    bindFileControls();\n}",
        args.dry_run)

    # ==========================================
    # 3. 修改 src/handlers/workspace.rs
    # ==========================================
    
    # 3.1 visible_generated_files 替换
    old_vis_v2 = """fn visible_generated_files(
    state: &AppState,
    user: &SessionUser,
    model: &str,
    root: &Path,
) -> Vec<FileInfo> {
    if model == "offline" {
        let user_dir = storage_output_root(state)
            .join(safe_segment(model))
            .join(user_key(user));
        let record_file = user_dir.join("_offline_files.json");
        if let Ok(content) = fs::read_to_string(&record_file) {
            if let Ok(records) = serde_json::from_str::<Vec<FileInfo>>(&content) {
                let mut files = Vec::new();
                for file in records {
                    let path = state.project_root.join(&file.path);
                    if path.exists() {
                        if let Ok(meta) = fs::metadata(&path) {
                            let mut f = file.clone();
                            f.size = meta.len();
                            f.modified = meta.modified().ok().and_then(format_time);
                            files.push(f);
                        }
                    }
                }
                files.sort_by(|left, right| {
                    modified_sort_key(right)
                        .cmp(&modified_sort_key(left))
                        .then_with(|| left.path.cmp(&right.path))
                });
                return files;
            }
        }
    }
    let jobs = state"""

    old_vis_orig = """fn visible_generated_files(
    state: &AppState,
    user: &SessionUser,
    model: &str,
    root: &Path,
) -> Vec<FileInfo> {
    let jobs = state"""

    new_vis = """fn visible_generated_files(
    state: &AppState,
    user: &SessionUser,
    model: &str,
    root: &Path,
) -> Vec<FileInfo> {
    if model == "offline" {
        let user_dir = storage_output_root(state)
            .join(safe_segment(model))
            .join(user_key(user));
        let record_file = user_dir.join("_offline_files.json");
        if let Ok(content) = fs::read_to_string(&record_file) {
            if let Ok(records) = serde_json::from_str::<Vec<FileInfo>>(&content) {
                let mut files = Vec::new();
                for file in records {
                    let path = state.project_root.join(&file.path);
                    if path.exists() {
                        if let Ok(meta) = fs::metadata(&path) {
                            let mut f = file.clone();
                            f.size = meta.len();
                            files.push(f);
                        }
                    }
                }
                files.sort_by(|left, right| {
                    modified_sort_key(right)
                        .cmp(&modified_sort_key(left))
                        .then_with(|| left.path.cmp(&right.path))
                });
                if let Some(pos) = files.iter().position(|f| f.name == "算法点位数量记录文件.xlsx") {
                    let rec = files.remove(pos);
                    files.insert(0, rec);
                }
                return files;
            }
        }
    }
    let jobs = state"""

    text, bom, newline = read_text(rs_file)
    if new_vis in text:
        print("[SKIP] workspace.rs: visible_generated_files 读取 JSON 并置顶（已完成）")
    elif old_vis_v2 in text:
        text = text.replace(old_vis_v2, new_vis, 1)
        if not args.dry_run: write_text(rs_file, text, bom, newline)
        print("[OK] workspace.rs: visible_generated_files 读取 JSON 并置顶（替换旧版）")
    elif old_vis_orig in text:
        text = text.replace(old_vis_orig, new_vis, 1)
        if not args.dry_run: write_text(rs_file, text, bom, newline)
        print("[OK] workspace.rs: visible_generated_files 读取 JSON 并置顶（替换原版）")
    else:
        raise RuntimeError("workspace.rs: 未匹配 visible_generated_files")

    # 3.2 移除 truncate(5)
    apply_patch(rs_file, "移除 files.truncate(5)",
        "    files.truncate(5);\n",
        "",
        args.dry_run)

    # 3.3 修复 visible_in_file_list 的短路逻辑（使 offline 模型严格遵守白名单）
    old_vis_list = """fn visible_in_file_list(
    authority: &crate::authority::AuthorityConfig,
    model: &str,
    path: &str,
) -> bool {
    let normalized = path.replace('\\\\', "/");
    if normalized.starts_with("sources/leaded/") || normalized.starts_with("sources/produced/") {
        return true;
    }"""
    new_vis_list = """fn visible_in_file_list(
    authority: &crate::authority::AuthorityConfig,
    model: &str,
    path: &str,
) -> bool {
    let normalized = path.replace('\\\\', "/");
    if model != "offline" && (normalized.starts_with("sources/leaded/") || normalized.starts_with("sources/produced/")) {
        return true;
    }"""
    apply_patch(rs_file, "修复 visible_in_file_list 对 offline 的短路放行", old_vis_list, new_vis_list, args.dry_run)

    # 3.4 智能替换 execute_offline 尾部逻辑
    text, bom, newline = read_text(rs_file)
    start_idx = text.find("fn execute_offline")
    if start_idx != -1:
        end_idx = text.find("    Ok(code)\n}", start_idx)
        if end_idx != -1:
            match_start = text.rfind("    if code == 0 && matches!(mode, \"m\" | \"h\") {", 0, end_idx)
            if match_start == -1:
                match_start = text.rfind("if code == 0 && matches!(mode", 0, end_idx)
            
            if match_start != -1:
                new_body = """    if code == 0 && matches!(mode, "m" | "h") {
        if let Err(error) = refresh_workload_record(state, job_id, user, &root, mode) {
            append_job_log(state, job_id, &format!("工作量记录刷新失败：{error}"));
        }
    }
    if code == 0 {
        let user_dir = storage_output_root(state)
            .join(safe_segment("offline"))
            .join(user_key(user));
        if user_dir.is_dir() {
            let mut files = Vec::new();
            collect_recent_files_recursive(
                &state.project_root,
                &user_dir,
                8,
                UNIX_EPOCH,
                &mut files,
            );
            files.retain(|f| !f.path.ends_with("_offline_files.json"));
            files.retain(|f| f.kind == "file");
            // 排除 .portal_tmp 目录
            files.retain(|f| !f.path.contains("/.portal_tmp/") && !f.path.contains("\\\\.portal_tmp\\\\"));
            // 严格应用 visible_in_file_list 过滤
            files.retain(|f| visible_in_file_list(state.authority.as_ref(), "offline", &f.path));
            apply_file_display_rules(state, "offline", &mut files);
            
            for file in &mut files {
                let abs_path = state.project_root.join(&file.path);
                let mut current_dir = abs_path.parent();
                while let Some(dir) = current_dir {
                    let dir_name = dir.file_name().unwrap_or_default().to_string_lossy();
                    if dir_name.starts_with("job-") {
                        if let Ok(meta) = fs::metadata(dir) {
                            file.modified = meta.modified().ok().and_then(format_time);
                        }
                        break;
                    }
                    if dir == user_dir { break; }
                    current_dir = dir.parent();
                }
            }
            
            files.sort_by(|left, right| {
                modified_sort_key(right)
                    .cmp(&modified_sort_key(left))
                    .then_with(|| left.path.cmp(&right.path))
            });
            
            if let Some(pos) = files.iter().position(|f| f.name == "算法点位数量记录文件.xlsx") {
                let record_file = files.remove(pos);
                files.insert(0, record_file);
            }

            let record_file = user_dir.join("_offline_files.json");
            let _ = fs::write(
                record_file,
                serde_json::to_string_pretty(&files).unwrap_or_default(),
            );
        }
    }
    Ok(code)
}"""
                if new_body not in text:
                    text = text[:match_start] + new_body + text[end_idx + len("    Ok(code)\n}"):]
                    if not args.dry_run:
                        write_text(rs_file, text, bom, newline)
                    print("[OK] workspace.rs: execute_offline 尾部逻辑（智能替换，增加干净过滤）")
                else:
                    print("[SKIP] workspace.rs: execute_offline 尾部逻辑（已完成）")

    # 3.5 修复下载权限：允许下载 JSON 中的 offline 文件
    old_allow = """    if model == "offline" && requested.ends_with("算法点位数量记录文件.xlsx") {
        let user_dir = storage_output_root(state)
            .join(safe_segment(model))
            .join(user_key(user));
        let full = state.project_root.join(&requested);
        if let (Ok(canonical), Ok(user_canonical)) = (full.canonicalize(), user_dir.canonicalize())
        {
            if canonical.starts_with(&user_canonical) && canonical.is_file() {
                return true;
            }
        }
    }"""
    new_allow = """    if model == "offline" {
        let user_dir = storage_output_root(state)
            .join(safe_segment(model))
            .join(user_key(user));
        let record_file = user_dir.join("_offline_files.json");
        
        // 1. 检查是否在 JSON 列表中
        if let Ok(content) = fs::read_to_string(&record_file) {
            if let Ok(records) = serde_json::from_str::<Vec<FileInfo>>(&content) {
                if records.iter().any(|f| f.path == requested) {
                    return true;
                }
            }
        }
        
        // 2. 兜底特例：算法点位数量记录文件
        if requested.ends_with("算法点位数量记录文件.xlsx") {
            let full = state.project_root.join(&requested);
            if let (Ok(canonical), Ok(user_canonical)) = (full.canonicalize(), user_dir.canonicalize()) {
                if canonical.starts_with(&user_canonical) && canonical.is_file() {
                    return true;
                }
            }
        }
    }"""
    apply_patch(rs_file, "修复 offline 下载权限拦截", old_allow, new_allow, args.dry_run)

    print("\n完成。请重启服务（cargo run --release）以生效。")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())