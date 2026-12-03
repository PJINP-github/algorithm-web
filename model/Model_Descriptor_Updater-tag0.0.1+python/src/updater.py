"""核心逻辑：锚点模式 / 能力模式 两种替换分支，输出新 yaml 与打包文件夹。"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from .model_lib import (
    ANCHOR_DEF_RE,
    detect_ambiguous_substrings,
    detect_has_anchors,
    extract_version,
    find_models_by_substring,
    iter_all_substrings,
    iter_entry_substrings,
    list_folder_contents,
    load_config,
    normalize_path,
    pick_latest_model,
    safe_filename,
    scan_inputs,
    strip_model_suffix,
    # === patch-model-descriptor-updater-v1 ===
    dedupe_models_with_hash,
    find_attach_yaml,
    load_attach_yaml,
    open_hash_db,
    prune_hash_db,
    resolve_hash_db_path,
)


# ---------------------------------------------------------------------------
# 歧义锚点：按数量 + 用户选择自动分配
# ---------------------------------------------------------------------------

def _normalize_role(role: str) -> str:
    """把用户选择归一化为 'fhz' / 'cnz' / ''。
    兼容前端传 value ('fhz' / 'cnz')、传 label（"分合取版本号大的…"
    / "储能取版本号大的…"），以及空选项 label "（不处理 fhz/cnz）"。
    """
    text = (role or "").strip()
    if not text:
        return ""
    if "不处理" in text:
        return ""
    lower = text.lower()
    if lower in ("fhz", "cnz"):
        return lower
    if text.startswith("储能"):
        return "cnz"
    if text.startswith("分合"):
        return "fhz"
    if "fhz" in lower:
        return "fhz"
    if "cnz" in lower:
        return "cnz"
    return ""


def _apply_ambiguous_anchors(
    yaml_text: str,
    ambiguous_cfg: list[dict[str, Any]],
    substring: str,
    role: str,
    max_imports: int,
    models: list[Path],
    suffixes: list[str],
    log,
) -> tuple[str, int]:
    if not ambiguous_cfg or not substring:
        return yaml_text, 0

    anchor_names = [
        str(it.get("anchor") or "") for it in ambiguous_cfg if it.get("anchor")
    ]
    if len(anchor_names) != 2:
        log(f"[warn] ambiguous_anchors 需要恰好两个锚点，当前 {len(anchor_names)} 个，跳过")
        return yaml_text, 0
    fhz_anchor, cnz_anchor = anchor_names[0], anchor_names[1]

    files = find_models_by_substring(models, substring)
    files_sorted = sorted(
        files,
        key=lambda m: extract_version(m.name, suffixes),
        reverse=True,
    )

    if len(files) > max_imports:
        names = [f.name for f in files]
        log(
            f"[error] substring={substring!r} 匹配到 {len(files)} 个文件，"
            f"超过上限 {max_imports}：{names}；跳过所有歧义锚点"
        )
        return yaml_text, 0

    role_norm = _normalize_role(role)
    log(f"[info] 分合/储能选择：原始 role={role!r} -> 解析为 {role_norm!r}")
    anchor_to_file: dict[str, Path] = {}

    if not files:
        log(
            f"[skip] 未发现候选文件（substring={substring}），跳过 "
            f"{fhz_anchor} / {cnz_anchor}"
        )
    elif len(files) == 1:
        single = files[0]
        if role_norm == "fhz":
            anchor_to_file[fhz_anchor] = single
            log(f"[pick] &{fhz_anchor} -> {single.name}（单个文件，按选择归分合）")
        elif role_norm == "cnz":
            anchor_to_file[cnz_anchor] = single
            log(f"[pick] &{cnz_anchor} -> {single.name}（单个文件，按选择归储能）")
        else:
            log(
                f"[skip] 仅 1 个候选文件但未指定分合/储能，跳过 "
                f"{fhz_anchor} / {cnz_anchor}"
            )
    else:
        big, small = files_sorted[0], files_sorted[1]
        if role_norm == "fhz":
            anchor_to_file[fhz_anchor] = big
            anchor_to_file[cnz_anchor] = small
            log(f"[pick] &{fhz_anchor} -> {big.name}（版本号大的归分合）")
            log(f"[pick] &{cnz_anchor} -> {small.name}（另一文件归储能）")
        elif role_norm == "cnz":
            anchor_to_file[cnz_anchor] = big
            anchor_to_file[fhz_anchor] = small
            log(f"[pick] &{cnz_anchor} -> {big.name}（版本号大的归储能）")
            log(f"[pick] &{fhz_anchor} -> {small.name}（另一文件归分合）")
        else:
            log(
                f"[warn] role={role!r} 无法识别为分合(fhz)或储能(cnz)，跳过 "
                f"{fhz_anchor} / {cnz_anchor}"
            )

    if not anchor_to_file:
        return yaml_text, 0

    replaced = 0

    def _replace(match) -> str:
        nonlocal replaced
        indent = match.group("indent")
        key = match.group("key")
        anchor = match.group("anchor")
        old = match.group("value").strip()
        if anchor not in anchor_to_file:
            return match.group(0)
        model = anchor_to_file[anchor]
        new_value = strip_model_suffix(model.name, suffixes)
        log(f"[replace] &{anchor}: {old} -> {new_value}  (来自 {model.name})")
        replaced += 1
        return f"{indent}{key}: &{anchor} {new_value}"

    new_text = ANCHOR_DEF_RE.sub(_replace, yaml_text)
    return new_text, replaced


# ---------------------------------------------------------------------------
# 非歧义锚点：自动替换
# ---------------------------------------------------------------------------

def update_anchors(
    yaml_text: str,
    algorithm_order: list[dict[str, Any]],
    models: list[Path],
    suffixes: list[str],
    skip_anchors: set[str],
    log,
) -> tuple[str, int]:
    all_substrings: list[str] = []
    seen: set[str] = set()
    for _entry, _idx, sub in iter_all_substrings(algorithm_order):
        if sub and sub not in seen:
            seen.add(sub)
            all_substrings.append(sub)

    auto_skip: set[str] = set()
    for sub, anchors in detect_ambiguous_substrings(yaml_text, algorithm_order):
        remaining = [a for a in anchors if a not in skip_anchors]
        if len(remaining) > 1:
            log(f"[warn] substring={sub!r} 命中多个锚点：{remaining}；将全部跳过")
            auto_skip.update(remaining)

    effective_skip = skip_anchors | auto_skip
    replaced = 0

    def _replace(match) -> str:
        nonlocal replaced
        indent = match.group("indent")
        key = match.group("key")
        anchor = match.group("anchor")
        value = match.group("value").strip()

        if anchor in effective_skip:
            return match.group(0)

        matched_sub: str | None = None
        for sub in all_substrings:
            if sub in value:
                matched_sub = sub
                break
        if matched_sub is None:
            return match.group(0)

        model = pick_latest_model(models, matched_sub)
        if model is None:
            return match.group(0)

        new_value = strip_model_suffix(model.name, suffixes)
        log(f"[replace] &{anchor}: {value} -> {new_value}  (来自 {model.name})")
        replaced += 1
        return f"{indent}{key}: &{anchor} {new_value}"

    new_text = ANCHOR_DEF_RE.sub(_replace, yaml_text)
    return new_text, replaced


# ---------------------------------------------------------------------------
# 能力模式（无锚点）
# ---------------------------------------------------------------------------

def _build_pipeline_substring_map(entry: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for idx, sub in iter_entry_substrings(entry):
        result[str(idx) if idx is not None else "*"] = sub
    return result


def _replace_params_in_pipelines(
    ability_node: dict[str, Any],
    entry: dict[str, Any],
    models: list[Path],
    suffixes: list[str],
    log,
    path: str,
) -> int:
    replaced = 0
    pipelines = ability_node.get("pipeline")
    if not isinstance(pipelines, dict):
        log(f"[skip] {path} 没有 pipeline，跳过")
        return 0

    sub_map = _build_pipeline_substring_map(entry)

    for pipeline_idx, pipeline_data in pipelines.items():
        if not isinstance(pipeline_data, dict):
            continue
        param_value = pipeline_data.get("param")
        if not isinstance(param_value, str):
            continue

        sub = sub_map.get(str(pipeline_idx)) or sub_map.get("*")
        if not sub:
            log(f"[skip] {path}/pipeline/{pipeline_idx} 未配置 substring")
            continue
        if sub not in param_value:
            continue

        model = pick_latest_model(models, sub)
        if model is None:
            continue

        new_value = strip_model_suffix(model.name, suffixes)
        pipeline_data["param"] = new_value
        log(
            f"[replace] {path}/pipeline/{pipeline_idx}/param: "
            f"{param_value} -> {new_value}"
        )
        replaced += 1

    return replaced


def update_selected_ability(
    yaml_path: Path,
    ability_id: str,
    algorithm_order: list[dict[str, Any]],
    models: list[Path],
    suffixes: list[str],
    log,
) -> tuple[Any, int]:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    with yaml_path.open("r", encoding="utf-8") as f:
        data = yaml.load(f)

    if not isinstance(data, dict):
        raise ValueError("model_descriptor.yaml 顶层不是映射，无法处理")

    abilities = data.get("abilities") or {}
    if ability_id not in abilities:
        log(f"[warn] 未在 abilities 中找到 {ability_id}，跳过")
        return data, 0

    entry: dict[str, Any] | None = None
    for item in algorithm_order or []:
        if str(item.get("id") or "") == ability_id:
            entry = item
            break
    if entry is None:
        log(f"[warn] Algorithm_Order 未包含 {ability_id}，跳过")
        return data, 0

    replaced = _replace_params_in_pipelines(
        abilities[ability_id],
        entry,
        models,
        suffixes,
        log,
        path=f"abilities/{ability_id}",
    )
    return data, replaced


def _dump_yaml_ruamel(data: Any, out_path: Path) -> None:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    with out_path.open("w", encoding="utf-8") as f:
        yaml.dump(data, f)



# === patch-model-descriptor-debug ===
def _ensure_debug_true(yaml_text: str) -> str:
    """为 abilities 下每个能力补充 debug: true（已有则覆盖为 true）。
    - 有 desc 字段时插在 desc 之后，否则插在能力名之后。
    - 文本层处理，保留锚点、注释、缩进风格。
    """
    lines = yaml_text.split("\n")
    abilities_indent = None
    abilities_start = None
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s == "abilities:":
            indent = len(line) - len(line.lstrip(" "))
            if abilities_indent is None or indent < abilities_indent:
                abilities_indent = indent
                abilities_start = i
    if abilities_start is None:
        return yaml_text

    ability_indent = None
    abilities_end = len(lines)
    abilities_info = []
    current = None

    for i in range(abilities_start + 1, len(lines)):
        line = lines[i]
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= abilities_indent:
            abilities_end = i
            break
        if ability_indent is None:
            ability_indent = indent
        if indent == ability_indent:
            if current is not None:
                current["end_line"] = i
                abilities_info.append(current)
            current = {
                "name_line": i,
                "end_line": None,
                "debug_line": None,
                "desc_line": None,
                "child_indent": None,
            }
        elif current is not None and indent > ability_indent:
            if current["child_indent"] is None:
                current["child_indent"] = indent
            if indent == current["child_indent"]:
                if s.startswith("debug:"):
                    current["debug_line"] = i
                if s.startswith("desc:"):
                    current["desc_line"] = i
    if current is not None:
        current["end_line"] = abilities_end
        abilities_info.append(current)

    inserts = []
    replaces = []
    for ab in abilities_info:
        if ab["debug_line"] is not None:
            old_line = lines[ab["debug_line"]]
            indent_str = old_line[: len(old_line) - len(old_line.lstrip(" "))]
            new_line = indent_str + "debug: true"
            if old_line != new_line:
                replaces.append((ab["debug_line"], new_line))
            continue
        if ab["desc_line"] is not None:
            src = lines[ab["desc_line"]]
            indent_str = src[: len(src) - len(src.lstrip(" "))]
            inserts.append((ab["desc_line"] + 1, indent_str + "debug: true"))
        else:
            if ab["child_indent"] is not None:
                child_indent = ab["child_indent"]
            else:
                name_line = lines[ab["name_line"]]
                name_ind = len(name_line) - len(name_line.lstrip(" "))
                child_indent = name_ind + 4
            inserts.append((ab["name_line"] + 1, " " * child_indent + "debug: true"))

    for line_idx, new_line in sorted(replaces, key=lambda item: item[0], reverse=True):
        lines[line_idx] = new_line
    for line_idx, new_line in sorted(inserts, key=lambda item: item[0], reverse=True):
        lines.insert(line_idx, new_line)
    return "\n".join(lines)
# === /patch-model-descriptor-debug ===


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def process(
    input_folder: Path,
    output_dir: Path,
    ability_id: str,
    role: str,
    config: dict[str, Any],
    log,
    project_root: Path | None = None,
) -> dict[str, Any]:
    suffixes = list(config.get("model_file_suffixes") or [".pt", ".om"])
    algorithm_order = list(config.get("Algorithm_Order") or [])
    prefix = str(config.get("output_folder_prefix") or "model_descriptor_pack")
    original_name = str(config.get("model_descriptor_name") or "model_descriptor.yaml")
    updated_name = str(config.get("output_yaml_name") or "model_descriptor.yaml")
    ambiguous_cfg = list(config.get("ambiguous_anchors") or [])
    ambiguous_sub = str(config.get("ambiguous_substring") or "")
    max_imports = int(config.get("ambiguous_max_imports", 2))
    attach_enabled = bool(config.get("attach_yaml_enabled", True))

    yaml_path, models = scan_inputs(input_folder, config)
    if yaml_path is None:
        contents = list_folder_contents(input_folder)
        if contents:
            log("[debug] 导入文件夹内容：")
            for c in contents:
                log(f"    {c}")
        else:
            log("[debug] 导入文件夹为空或无法读取")
        raise FileNotFoundError(f"未在 {input_folder} 找到 {original_name}")

    if not models:
        log("[warn] 未扫描到模型文件，yaml 不会发生替换")

    yaml_text = yaml_path.read_text(encoding="utf-8")

    # 附加 yaml（如存在）
    attach_data = None
    if attach_enabled:
        attach_path = find_attach_yaml(input_folder, original_name, log)
        if attach_path is not None:
            try:
                attach_data = load_attach_yaml(attach_path, log)
                log(f"[info] 使用附加 yaml：{attach_path.name}")
            except Exception as e:
                log(f"[warn] 读取附加 yaml 失败：{e}；忽略")
                attach_data = None

    ts = datetime.now().strftime("%Y%m%d_%H%M")
    pack_dir = output_dir / f"{safe_filename(prefix)}_{ts}"
    pack_dir.mkdir(parents=True, exist_ok=True)
    original_out = pack_dir / "model_descriptor_original.yaml"
    original_out.write_bytes(yaml_path.read_bytes())
    log(f"[info] 原始 yaml 保留到 {original_out.name}")
    out_yaml_path = pack_dir / updated_name

    if attach_data:
        final_text, replaced = _process_with_attach(
            yaml_text, attach_data, models,
            suffixes, algorithm_order,
            ambiguous_cfg, ambiguous_sub, max_imports,
            ability_id, role, log,
        )
        out_yaml_path.write_text(final_text, encoding="utf-8")
        log(f"[info] 处理后 yaml 写入 {out_yaml_path.name}（附加 yaml 模式）")
        mode = "attach"
    else:
        has_anchors = detect_has_anchors(yaml_text)
        log(
            "[info] 锚点检测："
            + ("存在 & 锚点，使用锚点替换" if has_anchors else "未使用锚点，走能力选择模式")
        )
        if has_anchors:
            text1, n1 = _apply_ambiguous_anchors(
                yaml_text, ambiguous_cfg, ambiguous_sub, role,
                max_imports, models, suffixes, log,
            )
            skip = {
                str(item.get("anchor") or "")
                for item in ambiguous_cfg
                if item.get("anchor")
            }
            text2, n2 = update_anchors(
                text1, algorithm_order, models, suffixes, skip, log,
            )
            out_yaml_path.write_text(text2, encoding="utf-8")
            replaced = n1 + n2
            mode = "anchors"
        else:
            if not ability_id:
                log("[warn] 当前 yaml 不使用锚点，但未指定能力 ID；新 yaml 与原文件相同")
                out_yaml_path.write_text(yaml_text, encoding="utf-8")
                replaced = 0
            else:
                try:
                    data, replaced = update_selected_ability(
                        yaml_path, ability_id, algorithm_order,
                        models, suffixes, log,
                    )
                    _dump_yaml_ruamel(data, out_yaml_path)
                except Exception as exc:
                    log(f"[warn] 能力模式处理失败：{exc}；新 yaml 与原文件相同")
                    out_yaml_path.write_text(yaml_text, encoding="utf-8")
                    replaced = 0
            mode = "ability"

    # === patch-model-descriptor-debug ===
    debug_name = "model_descriptor_debug.yaml"
    try:
        debug_source = out_yaml_path.read_text(encoding="utf-8")
        debug_text = _ensure_debug_true(debug_source)
        (pack_dir / debug_name).write_text(debug_text, encoding="utf-8")
        log(f"[info] debug yaml 写入 {debug_name}")
    except Exception as exc:
        log(f"[warn] 生成 debug yaml 失败：{exc}")
        debug_name = ""
    # === /patch-model-descriptor-debug ===

    # 只登记模型清单，不再复制 .pt/.om（内容未上传）
    listed: list[str] = []
    for m in models:
        listed.append(m.name)
        if not m.is_file():
            continue
        # 兼容：如果确实有真实上传的模型文件（例如旧用法），仍复制
        dst = pack_dir / m.name
        try:
            dst.write_bytes(m.read_bytes())
            log(f"[copy] {m.name}")
        except Exception as exc:
            log(f"[warn] 复制模型失败 {m.name}: {exc}")

    summary = (
        f"替换 {replaced} 处；输出 {pack_dir.name}/"
        f"（原始 {original_out.name}，处理后 {updated_name}，模型 {len(listed)} 个）"
    )
    return {
        "status": "completed",
        "summary": summary,
        "folder_name": pack_dir.name,
        "original_yaml_name": original_out.name,
        "updated_yaml_name": updated_name,
        "txt_copy_name": "",
        "models_listed": listed,
        "replaced": replaced,
        "mode": mode,
        # === patch-model-descriptor-debug ===
        "debug_yaml_name": debug_name,
        # === /patch-model-descriptor-debug ===
    }


def run_from_request(request: dict[str, Any]) -> dict[str, Any]:
    config = load_config()
    log_lines: list[str] = []

    def log(msg: str) -> None:
        log_lines.append(msg)
        print(msg)

    parameters = request.get("parameters") or {}
    log(f"[info] 请求参数键：{list(parameters.keys())}")
    ability_id = str(parameters.get("ability_id") or "").strip()

    role_param = str(config.get("ambiguous_role_param") or "fhzcn_role")
    role = str(parameters.get(role_param) or "").strip()
    log(f"[info] 分合/储能参数 {role_param!r} 原始值：{parameters.get(role_param)!r}")

    uploads = request.get("uploads") or {}
    input_path = uploads.get("input_folder") or request.get("input_path")
    if not input_path:
        raise ValueError("缺少 input_folder 上传")
    input_folder = Path(input_path)
    if not input_folder.exists() or not input_folder.is_dir():
        raise FileNotFoundError(f"导入文件夹不存在或不是目录：{input_folder}")

    output_dir = Path(request["output_dir"])
    # === patch-model-descriptor-updater-v1 ===
    _project_root_value = request.get("project_root")
    _project_root_path = Path(_project_root_value) if _project_root_value else None
    result = process(
        input_folder,
        output_dir,
        ability_id,
        role,
        config,
        log,
        _project_root_path,
    )

    folder_name = result["folder_name"]
    original_name = result["original_yaml_name"]
    updated_name = result["updated_yaml_name"]
    txt_name = result.get("txt_copy_name") or ""

    files_list = [
        f"{folder_name}/{original_name}",
        f"{folder_name}/{updated_name}",
    ]
    if txt_name:
        files_list.append(f"{folder_name}/{txt_name}")
    # === patch-model-descriptor-debug ===
    debug_name = result.get("debug_yaml_name") or ""
    if debug_name:
        files_list.append(f"{folder_name}/{debug_name}")
    # === /patch-model-descriptor-debug ===

    result["files"] = files_list
    result["folders"] = [folder_name]
    result["logs"] = log_lines
    return result


def run_local() -> int:
    config = load_config()
    print("=== model_descriptor.yaml 参数替换工具（本地模式）===")

    raw_folder = input(
        "请输入包含 model_descriptor.yaml 与模型文件的文件夹路径："
    ).strip()
    if not raw_folder:
        print("未提供文件夹，退出。")
        return 1
    input_folder = normalize_path(raw_folder)
    if input_folder is None or not input_folder.exists() or not input_folder.is_dir():
        print(f"文件夹不存在或不是目录：{input_folder}")
        return 1

    default_out = str(input_folder)
    raw_out = input(f"请输入输出目录（回车使用默认：{default_out}）：").strip()
    output_dir = normalize_path(raw_out) if raw_out else input_folder
    if output_dir is None:
        print("输出目录无效，退出。")
        return 1

    yaml_path, _models = scan_inputs(input_folder, config)
    if yaml_path is None:
        print(f"未在文件夹中找到 {config.get('model_descriptor_name')}，退出。")
        for c in list_folder_contents(input_folder):
            print(f"    {c}")
        return 1

    yaml_text = yaml_path.read_text(encoding="utf-8")
    has_anchors = detect_has_anchors(yaml_text)
    ability_id = ""
    role = ""

    if has_anchors:
        print("检测到锚点，将自动按 Algorithm_Order 替换。")
        print(
            "分合/储能优先级选择：输入 fhz 表示分合取版本号大的；"
            "输入 cnz 表示储能取版本号大的；留空则不处理 fhz/cnz。"
        )
        raw_role = input("分合/储能优先级（fhz/cnz/空）：").strip().lower()
        if raw_role in {"fhz", "cnz"}:
            role = raw_role
    else:
        print("未检测到锚点；如需替换能力下的 param，请输入能力 ID。")
        ability_id = input("请输入 ability_id（留空则不改 yaml）：").strip()

    def log(msg: str) -> None:
        print(msg)

    try:
        result = process(
            input_folder,
            output_dir,
            ability_id,
            role,
            config,
            log,
        )
    except Exception as exc:
        import traceback

        traceback.print_exc()
        print(f"[FAIL] {exc}")
        return 1

    print(f"[OK] {result['summary']}")
    print(f"输出目录：{output_dir}")
    return 0


# === patch-model-descriptor-updater-v1：附加 yaml 处理 ===


# === patch-attach-roundtrip-v1 ===


def _process_with_attach(
    yaml_text, attach_data, models, suffixes,
    algorithm_order, ambiguous_cfg, ambiguous_sub, max_imports,
    ability_id, role, log,
):
    """应用附加 yaml：abilities_replace → base_replace → patch_replace → param_replace。

    param_replace 采用"锚点保留"策略：
      - param 是 *anchor 引用 → 改锚点定义行的值（普遍改，保持共享结构）
      - param 是字面值        → 只改该位置
    """
    yaml_rt = YAML()
    yaml_rt.preserve_quotes = True
    yaml_rt.width = 4096
    yaml_rt.allow_duplicate_keys = True

    try:
        data = yaml_rt.load(yaml_text)
    except Exception as e:
        log(f"[warn] 附加 yaml 处理：加载主 yaml 失败：{e}；回退原逻辑")
        return yaml_text, 0
    if not isinstance(data, dict):
        log("[warn] 附加 yaml 处理：主 yaml 顶层不是映射，回退原逻辑")
        return yaml_text, 0

    replaced = 0

    # 1. abilities_replace
    abilities_replace = attach_data.get("abilities_replace")
    if abilities_replace is not None:
        abilities_items = []
        if isinstance(abilities_replace, dict):
            inner = abilities_replace.get("ability")
            if isinstance(inner, list):
                abilities_items = inner
        replaced += _apply_abilities_replace(data, abilities_items, log)

    # 2. base_replace
    base_replace = attach_data.get("base_replace")
    if isinstance(base_replace, list):
        replaced += _apply_field_replace(data, base_replace, "base", log)
    elif base_replace is not None:
        log("[warn] base_replace 不是列表，忽略")

    # 3. patch_replace
    patch_replace = attach_data.get("patch_replace")
    if isinstance(patch_replace, list):
        replaced += _apply_field_replace(data, patch_replace, "patch", log)
    elif patch_replace is not None:
        log("[warn] patch_replace 不是列表，忽略")

    # 先 dump 中间结果
    from io import StringIO
    buf = StringIO()
    yaml_rt.dump(data, buf)
    text_after_struct = buf.getvalue()

    # 4. param_replace —— 文本层锚点感知
    param_replace = attach_data.get("param_replace")
    if param_replace is not None:
        if isinstance(param_replace, dict):
            items = [param_replace]
        elif isinstance(param_replace, list):
            items = param_replace
        else:
            log("[warn] param_replace 格式不正确，忽略")
            items = []
        if items:
            try:
                data2 = yaml_rt.load(text_after_struct)
            except Exception as e:
                log(f"[warn] param_replace：二次加载中间文本失败：{e}，跳过")
                data2 = None
            if isinstance(data2, dict):
                text_after_struct, n = _apply_param_replace_text(
                    text_after_struct, data2, items, suffixes, log
                )
                replaced += n

    # 未识别键提示
    known_keys = {"abilities_replace", "base_replace", "patch_replace", "param_replace"}
    for key in attach_data.keys():
        if key not in known_keys:
            log(f"[warn] 附加 yaml 中未识别的键：{key}")

    return text_after_struct, replaced


def _apply_abilities_replace(data, items, log) -> int:
    """items 结构：[{ability_id: {...definition...}}, ...]。已存在替换，否则追加。"""
    abilities = data.get("abilities")
    if abilities is None:
        abilities = {}
        data["abilities"] = abilities
    if not isinstance(abilities, dict):
        log("[warn] abilities_replace：abilities 不是映射，跳过")
        return 0
    replaced = 0
    for entry in items:
        if not isinstance(entry, dict):
            continue
        for ability_id, definition in entry.items():
            if ability_id in abilities:
                log(f"[replace] abilities_replace：替换能力 {ability_id}")
            else:
                log(f"[append] abilities_replace：追加能力 {ability_id}")
            abilities[ability_id] = definition
            replaced += 1
    return replaced


def _apply_field_replace(data, items, field_name, log) -> int:
    """替换指定 pipeline 下 base / patch 字面字段。"""
    abilities = data.get("abilities")
    if not isinstance(abilities, dict):
        log(f"[warn] {field_name}_replace：abilities 不存在或不是映射，跳过")
        return 0
    replaced = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        pipeline_idx = item.get("pipeline")
        ability_ids = item.get("abilities") or []
        new_value = item.get(field_name)
        if pipeline_idx is None or new_value is None:
            log(f"[warn] {field_name}_replace：条目缺少 pipeline 或 {field_name} 字段，跳过")
            continue
        if not isinstance(ability_ids, list):
            log(f"[warn] {field_name}_replace：abilities 不是列表，跳过")
            continue
        pipeline_key = str(pipeline_idx)
        for ability_id in ability_ids:
            ability = abilities.get(ability_id)
            if not isinstance(ability, dict):
                log(f"[warn] {field_name}_replace：能力 {ability_id} 不存在，跳过")
                continue
            pipelines = ability.get("pipeline")
            if not isinstance(pipelines, dict):
                log(f"[warn] {field_name}_replace：能力 {ability_id} 无 pipeline，跳过")
                continue
            pipeline_data = pipelines.get(pipeline_key)
            if not isinstance(pipeline_data, dict):
                log(f"[warn] {field_name}_replace：能力 {ability_id} 无 pipeline.{pipeline_key}，跳过")
                continue
            old_value = pipeline_data.get(field_name)
            pipeline_data[field_name] = new_value
            log(f"[replace] {field_name}_replace：{ability_id}.pipeline.{pipeline_key}.{field_name}: {old_value} -> {new_value}")
            replaced += 1
    return replaced

# === patch-attach-roundtrip-v1 ===


def _apply_param_replace_text(yaml_text, data, items, suffixes, log):
    """文本层 param_replace（支持可选 pipeline 字段）。

    - pipeline 缺省 → 应用到该能力所有 pipeline
    - pipeline 指定 → 只替换该 pipeline

    锚点保留策略：
      - param 是 *anchor 引用 → 改锚点定义行的值（共享生效）
      - param 是字面值        → 只改该位置

    日志格式：
      [OK] 替换锚点 &pg_param：旧 -> 新（被引用：ability.pipeline.N, ...）
      [OK] 替换 ability.pipeline.N.param：旧 -> 新
    """
    lines = yaml_text.split("\n")
    abilities = data.get("abilities")
    if not isinstance(abilities, dict):
        log("[warn] param_replace：abilities 不是映射，跳过")
        return yaml_text, 0

    # anchor_changes[anchor_name] = (new_value, [ (ability_id, pidx), ... ])
    anchor_changes: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    # literal_changes[line_no] = (new_value, ability_id, pidx)
    literal_changes: dict[int, tuple[str, str, str]] = {}
    unmatched: list[tuple[object, str]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        model_val = str(item.get("model") or "").strip()
        ability_ids = item.get("abilities") or []
        if not model_val:
            log("[warn] param_replace：条目缺少 model 字段，跳过")
            continue
        if not ability_ids:
            log("[warn] param_replace：条目缺少 abilities 字段，跳过")
            continue
        # === patch-param-replace-pipeline-v1 ===
        target_pipeline = None
        raw_pipeline = item.get("pipeline")
        if raw_pipeline is not None and str(raw_pipeline).strip() != "":
            target_pipeline = str(raw_pipeline).strip()
        new_value = strip_model_suffix(model_val, suffixes)

        for ability_id in ability_ids:
            ability = abilities.get(ability_id)
            if not isinstance(ability, dict):
                log(f"[warn] param_replace：能力 {ability_id} 不存在，跳过")
                continue
            pipelines = ability.get("pipeline")
            if not isinstance(pipelines, dict):
                log(f"[warn] param_replace：能力 {ability_id} 无 pipeline，跳过")
                continue
            for pidx, pipeline_data in pipelines.items():
                if not isinstance(pipeline_data, dict):
                    continue
                if "param" not in pipeline_data:
                    continue
                if target_pipeline is not None and str(pidx) != target_pipeline:
                    continue
                line_no = None
                try:
                    line_no, _ = pipeline_data.lc.key("param")
                except Exception:
                    line_no = None
                if line_no is None or not (0 <= line_no < len(lines)):
                    unmatched.append((pipeline_data, new_value))
                    continue
                raw_line = lines[line_no]
                m = re.match(r"^(\s*)param:\s*(.+?)\s*$", raw_line)
                if not m:
                    unmatched.append((pipeline_data, new_value))
                    continue
                current_value = m.group(2)
                if current_value.startswith("*"):
                    anchor_name = current_value[1:].strip()
                    prev = anchor_changes.get(anchor_name)
                    if prev is not None and prev[0] != new_value:
                        log(
                            f"[warn] param_replace：锚点 &{anchor_name} 被多次指定"
                            f"不同值（{prev[0]} / {new_value}），后者生效"
                        )
                    refs = list(prev[1]) if prev else []
                    refs.append((str(ability_id), str(pidx)))
                    anchor_changes[anchor_name] = (new_value, refs)
                else:
                    literal_changes[line_no] = (new_value, str(ability_id), str(pidx))

    replaced = 0

    # 1) 锚点定义行：普遍改一次，列出被引用的能力
    for anchor_name, (new_value, refs) in anchor_changes.items():
        pat = re.compile(
            rf"^(\s*)([\w\-.]+):\s*&{re.escape(anchor_name)}\s+(.+?)\s*$"
        )
        found = False
        for i, line in enumerate(lines):
            match = pat.match(line)
            if not match:
                continue
            indent, key, old_val = match.groups()
            lines[i] = f"{indent}{key}: &{anchor_name} {new_value}"
            ref_text = ", ".join(f"{aid}.pipeline.{pidx}" for aid, pidx in refs)
            log(
                f"[OK] 替换锚点 &{anchor_name}："
                f"{old_val} -> {new_value}"
                f"（被引用：{ref_text}）"
            )
            found = True
            replaced += 1
            break
        if not found:
            log(f"[warn] param_replace：找不到锚点定义 &{anchor_name}，跳过")

    # 2) 字面值行：逐条改
    for line_no, (new_value, ability_id, pidx) in literal_changes.items():
        raw_line = lines[line_no]
        m = re.match(r"^(\s*)param:\s*(.+?)\s*$", raw_line)
        if not m:
            continue
        old_val = m.group(2)
        lines[line_no] = f"{m.group(1)}param: {new_value}"
        log(
            f"[OK] 替换 {ability_id}.pipeline.{pidx}.param："
            f"{old_val} -> {new_value}"
        )
        replaced += 1

    for pipeline_data, new_value in unmatched:
        log(
            f"[warn] param_replace：无法定位 param 行号，跳过"
            f"（当前值 {pipeline_data.get('param')}）"
        )

    return "\n".join(lines), replaced

# === patch-param-replace-pipeline-v1 ===
