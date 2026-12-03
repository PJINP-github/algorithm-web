"""Offline review MCP adapter.

Scope: exposes only the review page state/evidence/decision/export facade to AI.
It deliberately does not import batch inference, source rebuilding or image rename modules.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

VERDICT_TO_STATUS: dict[str, int] = {
    "A": 1,
    "ACCURATE": 1,
    "CORRECT": 1,
    "准确": 1,
    "I": 2,
    "INCORRECT": 2,
    "WRONG": 2,
    "不正确": 2,
    "错误": 2,
    "P": 3,
    "PROBLEM": 3,
    "PROBLEM_IMAGE": 3,
    "问题图片": 3,
    "U": 0,
    "UNCERTAIN": 0,
    "NEEDS_HUMAN": 0,
    "待人工": 0,
}

REASON_TO_LABEL: dict[str, str] = {
    "OFFSET": "偏移",
    "偏移": "偏移",
    "BLUR": "模糊",
    "模糊": "模糊",
    "OCCLUSION": "遮掩",
    "遮掩": "遮掩",
    "OTHER": "失误",
    "MISTAKE": "失误",
    "FAILURE": "失误",
    "其他": "失误",
    "失误": "失误",
}

STATUS_TEXT = {0: "未标注", 1: "准确", 2: "不正确", 3: "问题图片"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "review.list_items",
        "description": "列出当前离线包审核项，返回短 ID、点位名、推理结果和三状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "onlyUnmarked": {"type": "boolean", "default": True},
                "category": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 200},
                "offset": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "review.get_evidence",
        "description": "获取单张审核证据缩略图；返回 MCP image content，默认只给 480px JPEG。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "itemId": {"type": "string"},
                "key": {"type": "string"},
                "level": {"type": "string", "enum": ["thumb", "crop", "full"], "default": "thumb"},
            },
        },
    },
    {
        "name": "review.submit_decisions",
        "description": "提交 AI 审核判定。dryRun=true 只预览；正式提交必须 confirm=true。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decisions": {"type": "array", "items": {"type": "object"}},
                "dryRun": {"type": "boolean", "default": True},
                "confirm": {"type": "boolean", "default": False},
                "expectedVersion": {"type": "string"},
                "model": {"type": "string", "default": ""},
                "promptVersion": {"type": "string", "default": ""},
                "tokenUsed": {"type": "integer", "default": 0},
                "durationMs": {"type": "integer", "default": 0},
            },
            "required": ["decisions"],
        },
    },
    {
        "name": "review.undo_batch",
        "description": "按 batchId 回滚最近一次 AI 批量提交。",
        "inputSchema": {
            "type": "object",
            "properties": {"batchId": {"type": "string"}},
            "required": ["batchId"],
        },
    },
    {
        "name": "export.preview",
        "description": "预览清单或压缩包导出，生成一次性 confirmToken，不写文件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["package", "checklist"], "default": "package"},
            },
        },
    },
    {
        "name": "export.execute",
        "description": "使用 confirmToken 执行受控导出；只允许当前审核目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["package", "checklist"], "default": "package"},
                "confirmToken": {"type": "string"},
                "expectedVersion": {"type": "string"},
            },
            "required": ["confirmToken"],
        },
    },
    {
        "name": "export.undo",
        "description": "回滚最近一次 AI 导出，仅删除白名单目录下由本次导出生成的文件。",
        "inputSchema": {
            "type": "object",
            "properties": {"batchId": {"type": "string"}},
            "required": ["batchId"],
        },
    },
    {
        "name": "system.events",
        "description": "读取 AI 审核事件，供页面轮询刷新。",
        "inputSchema": {
            "type": "object",
            "properties": {"after": {"type": "integer", "default": 0}},
        },
    },
]

_EVENT_LOCK = threading.Lock()
_EVENT_SEQ = 0
_EVENTS: list[dict[str, Any]] = []
_EXPORT_TOKENS: dict[str, dict[str, Any]] = {}
_EXPORT_BATCHES: dict[str, dict[str, Any]] = {}
_TOKEN_LOCK = threading.Lock()


def _event(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    global _EVENT_SEQ
    with _EVENT_LOCK:
        _EVENT_SEQ += 1
        item = {
            "seq": _EVENT_SEQ,
            "type": event_type,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "payload": payload,
        }
        _EVENTS.append(item)
        if len(_EVENTS) > 500:
            del _EVENTS[: len(_EVENTS) - 500]
        return dict(item)


def ai_events(after: int = 0) -> dict[str, Any]:
    with _EVENT_LOCK:
        return {"events": [dict(item) for item in _EVENTS if item["seq"] > after]}


def _text_result(value: Any, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(value, ensure_ascii=False, sort_keys=True),
            }
        ],
        "isError": bool(is_error),
    }


def _error_result(message: str) -> dict[str, Any]:
    return _text_result({"error": message}, True)


def _status_value(value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number in (0, 1, 2, 3) else 0


def _refresh_stat(stat: dict[str, Any]) -> None:
    images = stat.get("imagesData")
    if not isinstance(images, list):
        return
    correct = sum(1 for item in images if _status_value(item.get("auditStatus")) == 1)
    inaccuracy = sum(1 for item in images if _status_value(item.get("auditStatus")) == 2)
    problem = sum(1 for item in images if _status_value(item.get("auditStatus")) == 3)
    detected = correct + inaccuracy
    total = len(images)
    stat["pointTotal"] = total
    stat["correct"] = correct
    stat["inaccuracy"] = inaccuracy
    stat["blur"] = problem
    stat["accuracyRate"] = round(correct * 100 / detected, 2) if detected else 0.0
    stat["detectionRate"] = round(detected * 100 / total, 2) if total else 0.0


def _require_session(workspace: Any) -> Any:
    with workspace.lock:
        session = workspace.session
    if session is None:
        raise ValueError("尚未导入离线包")
    return session


def _session_version(session: Any) -> str:
    with session.lock:
        fingerprint: list[list[Any]] = []
        for category in session._current_categories():
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                fingerprint.append(
                    [
                        algo_type,
                        str(item.get("imageName") or ""),
                        _status_value(item.get("auditStatus")),
                        str(item.get("abnormal_type") or ""),
                        str(item.get("recognition") or ""),
                    ]
                )
        payload = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _item_key(algo_type: str, image_name: str) -> str:
    return f"{algo_type}/{image_name}"


def _find_item(session: Any, args: dict[str, Any]) -> tuple[int, int, str, str, dict[str, Any]]:
    with session.lock:
        categories = session._current_categories()
        key = str(args.get("key") or "").strip()
        item_id = str(args.get("itemId") or args.get("id") or "").strip()
        if key:
            for ci, category in enumerate(categories):
                algo_type = str(category.get("algoType") or "")
                for ii, item in enumerate(category.get("images") or []):
                    image_name = str(item.get("imageName") or "")
                    if _item_key(algo_type, image_name) == key:
                        return ci, ii, algo_type, image_name, item
            raise ValueError(f"未找到点位: {key}")
        if item_id:
            try:
                ci_text, ii_text = item_id.split(":", 1)
                ci, ii = int(ci_text), int(ii_text)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"itemId 格式无效: {item_id}") from exc
            if ci < 0 or ci >= len(categories):
                raise IndexError(f"类别索引无效: {ci}")
            images = categories[ci].get("images") or []
            if ii < 0 or ii >= len(images):
                raise IndexError(f"图片索引无效: {ii}")
            algo_type = str(categories[ci].get("algoType") or "")
            return ci, ii, algo_type, str(images[ii].get("imageName") or ""), images[ii]
        ci = int(getattr(session, "category_index", 0))
        ii = int(getattr(session, "image_index", 0))
        if ci < 0 or ci >= len(categories):
            raise IndexError("当前类别索引无效")
        images = categories[ci].get("images") or []
        if ii < 0 or ii >= len(images):
            raise IndexError("当前图片索引无效")
        algo_type = str(categories[ci].get("algoType") or "")
        return ci, ii, algo_type, str(images[ii].get("imageName") or ""), images[ii]


def _list_items(session: Any, args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(int(args.get("limit", 200) or 200), 1000))
    offset = max(0, int(args.get("offset", 0) or 0))
    only_unmarked = bool(args.get("onlyUnmarked", True))
    category_filter = str(args.get("category") or "").strip()
    with session.lock:
        categories = session._current_categories()
        detail_available = bool(getattr(session, "detail_records", None))
        items: list[dict[str, Any]] = []
        for ci, category in enumerate(categories):
            algo_type = str(category.get("algoType") or "")
            if category_filter and category_filter != algo_type:
                continue
            for ii, item in enumerate(category.get("images") or []):
                status = _status_value(item.get("auditStatus"))
                if only_unmarked and status != 0:
                    continue
                image_name = str(item.get("imageName") or "")
                info = (getattr(session, "infer_results", None) or {}).get((algo_type, image_name)) or {}
                items.append(
                    {
                        "itemId": f"{ci}:{ii}",
                        "key": _item_key(algo_type, image_name),
                        "categoryIndex": ci,
                        "imageIndex": ii,
                        "algoType": algo_type,
                        "imageName": image_name,
                        "pointName": str(item.get("pointName") or item.get("pointCode") or ""),
                        "recognition": str(item.get("recognition") or ""),
                        "auditStatus": status,
                        "statusText": STATUS_TEXT[status],
                        "reason": str(item.get("abnormal_type") or ""),
                        "bbox": info.get("bbox") if isinstance(info.get("bbox"), list) else None,
                        "detailAvailable": detail_available,
                        "imageUrl": f"/image/{quote(algo_type, safe='')}/{quote(image_name, safe='')}",
                        "inferUrl": f"/infer_image/{quote(algo_type, safe='')}/{quote(image_name, safe='')}",
                        "overlayUrl": f"/api/overlay_image/default/{quote(algo_type, safe='')}/{quote(image_name, safe='')}",
                    }
                )
        total = len(items)
        return {
            "version": _session_version(session),
            "phase": "review",
            "total": total,
            "items": items[offset : offset + limit],
            "protocol": {
                "verdict": {"A": "准确", "I": "不正确", "P": "问题图片", "U": "待人工确认"},
                "reason": {"OFFSET": "偏移", "BLUR": "模糊", "OCCLUSION": "遮掩", "OTHER": "失误"},
                "defaultReason": "OTHER",
            },
        }


def _load_pil_image(path: Path) -> Any:
    from PIL import Image

    with Image.open(path) as source:
        return source.convert("RGB")


def _crop_around(image: Any, bbox: Any, margin: float = 0.25) -> Any:
    if not isinstance(bbox, list) or len(bbox) != 4:
        return image
    try:
        x1, y1, x2, y2 = [float(value) for value in bbox]
    except (TypeError, ValueError):
        return image
    if x2 < x1 or y2 < y1:
        return image
    width, height = image.size
    pad_x = max(8.0, (x2 - x1) * margin)
    pad_y = max(8.0, (y2 - y1) * margin)
    left = max(0, int(x1 - pad_x))
    top = max(0, int(y1 - pad_y))
    right = min(width, int(x2 + pad_x))
    bottom = min(height, int(y2 + pad_y))
    if right <= left or bottom <= top:
        return image
    return image.crop((left, top, right, bottom))


def _build_evidence(session: Any, args: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    from PIL import Image, ImageDraw, ImageOps

    level = str(args.get("level") or "thumb").strip().lower()
    if level not in ("thumb", "crop", "full"):
        raise ValueError(f"level 无效: {level}")
    ci, ii, algo_type, image_name, item = _find_item(session, args)
    src_path = session.image_tree / algo_type / image_name
    if not src_path.is_file():
        raise ValueError("原图不存在")
    max_side = {"thumb": 480, "crop": 640, "full": 768}[level]
    quality = {"thumb": 55, "crop": 62, "full": 72}[level]
    source = _load_pil_image(src_path)
    if level == "crop":
        info = (getattr(session, "infer_results", None) or {}).get((algo_type, image_name)) or {}
        source = _crop_around(source, info.get("bbox"))

    infer_path = session.infer_image_path(algo_type, image_name)
    panels: list[tuple[Any, str]] = [(source, "SRC")]
    if infer_path is not None and infer_path.is_file():
        panels.append((_load_pil_image(infer_path), "INFER"))

    fitted: list[Any] = []
    for panel, label in panels:
        panel = ImageOps.contain(panel, (max_side, max_side))
        canvas = Image.new("RGB", (panel.width, panel.height + 18), (18, 18, 18))
        canvas.paste(panel, (0, 18))
        draw = ImageDraw.Draw(canvas)
        draw.text((5, 3), label, fill=(240, 240, 240))
        fitted.append(canvas)

    gap = 6
    width = sum(panel.width for panel in fitted) + gap * (len(fitted) - 1)
    height = max(panel.height for panel in fitted)
    output = Image.new("RGB", (width, height), (18, 18, 18))
    x = 0
    for panel in fitted:
        output.paste(panel, (x, 0))
        x += panel.width + gap
    buffer = io.BytesIO()
    output.save(buffer, "JPEG", quality=quality, optimize=True, subsampling=2)
    meta = {
        "itemId": f"{ci}:{ii}",
        "key": _item_key(algo_type, image_name),
        "level": level,
        "width": width,
        "height": height,
        "jpegQuality": quality,
        "panels": [label for _, label in panels],
        "currentStatus": _status_value(item.get("auditStatus")),
        "currentReason": str(item.get("abnormal_type") or ""),
    }
    return buffer.getvalue(), meta


def _normalize_decisions(session: Any, decisions: Any) -> list[dict[str, Any]]:
    if isinstance(decisions, dict):
        decisions = decisions.get("items") or decisions.get("decisions") or []
    if not isinstance(decisions, list):
        raise ValueError("decisions 必须是数组")
    plan: list[dict[str, Any]] = []
    for index, decision in enumerate(decisions):
        if not isinstance(decision, dict):
            raise ValueError(f"decisions[{index}] 不是对象")
        ci, ii, algo_type, image_name, item = _find_item(session, decision)
        raw_verdict = decision.get("v", decision.get("verdict", decision.get("status")))
        if raw_verdict is None:
            raise ValueError(f"decisions[{index}] 缺少 v/verdict")
        text = str(raw_verdict).strip().upper()
        status = VERDICT_TO_STATUS.get(text)
        if status is None and isinstance(raw_verdict, int):
            status = raw_verdict if raw_verdict in (0, 1, 2, 3) else None
        if status is None:
            raise ValueError(f"decisions[{index}] 判定值无效: {raw_verdict}")
        reason_label = ""
        if status == 3:
            raw_reason = decision.get("r", decision.get("reason", "OTHER"))
            reason_key = str(raw_reason or "OTHER").strip().upper()
            reason_label = REASON_TO_LABEL.get(reason_key) or REASON_TO_LABEL.get(str(raw_reason or "").strip()) or "失误"
        try:
            confidence = float(decision.get("c", decision.get("confidence", 0.0)) or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        plan.append(
            {
                "itemId": f"{ci}:{ii}",
                "key": _item_key(algo_type, image_name),
                "algoType": algo_type,
                "index": ii,
                "fromStatus": _status_value(item.get("auditStatus")),
                "fromReason": str(item.get("abnormal_type") or ""),
                "toStatus": status,
                "toReason": reason_label,
                "confidence": confidence,
                "evidence": str(decision.get("e") or decision.get("evidence") or "").strip(),
            }
        )
    return plan


def _write_audit(
    session: Any, entry: dict[str, Any], workspace: Any = None
) -> None:
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    targets: list[Path] = [Path(session.temp_root) / "ai_mcp_audit.jsonl"]
    if workspace is not None:
        roots = _allowed_export_roots(workspace)
        if roots:
            targets.append(roots[0] / "ai_mcp_audit.jsonl")
    for path in targets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as output:
                output.write(line)
        except Exception:
            continue


def _allowed_export_roots(workspace: Any) -> list[Path]:
    """导出白名单：当前审核输出目录及其重建目录，不允许 AI 指定任意路径。"""
    candidates: list[Any] = [
        getattr(workspace, "review_output_root", None),
        getattr(workspace, "rebuild_output_root", None),
    ]
    with workspace.lock:
        session = workspace.session
    if session is not None:
        with session.lock:
            candidates.append(getattr(session, "output_root", None))
    roots: list[Path] = []
    for value in candidates:
        if not value:
            continue
        try:
            resolved = Path(value).resolve()
        except (OSError, TypeError, ValueError):
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _path_under(path: Any, roots: list[Path]) -> bool:
    try:
        resolved = Path(path).resolve()
    except (OSError, TypeError, ValueError):
        return False
    return any(resolved == root or root in resolved.parents for root in roots)


def _submit_decisions(session: Any, args: dict[str, Any]) -> dict[str, Any]:
    dry_run = bool(args.get("dryRun", True))
    confirm = bool(args.get("confirm", False))
    expected_version = str(args.get("expectedVersion") or "").strip() or None
    with session.lock:
        current_version = _session_version(session)
        if expected_version and expected_version != current_version:
            raise ValueError(
                f"审核状态已变化，expectedVersion={expected_version}, currentVersion={current_version}"
            )
        plan = _normalize_decisions(session, args.get("decisions"))
        applied = [step for step in plan if step["toStatus"] != 0]
        if not applied:
            return {"dryRun": dry_run, "applied": 0, "skipped": len(plan), "plan": plan}
        if not dry_run and not confirm:
            raise ValueError("正式提交需要 confirm=true；请先 dryRun 预览并确认")
        snapshot = copy.deepcopy(session.accuracy)
        categories = session.accuracy.get("data", {}).get("statistic")
        if not isinstance(categories, list):
            raise ValueError("accuracy.json 缺少 data.statistic 数组")
        changed = 0
        for step in applied:
            for stat in categories:
                if not isinstance(stat, dict) or str(stat.get("algoType") or "") != step["algoType"]:
                    continue
                images = stat.get("imagesData")
                if not isinstance(images, list) or step["index"] < 0 or step["index"] >= len(images):
                    raise IndexError(f"点位索引无效: {step['key']}")
                item = images[step["index"]]
                item["auditStatus"] = step["toStatus"]
                if step["toStatus"] == 3:
                    item["abnormal_type"] = step["toReason"] or "失误"
                else:
                    item.pop("abnormal_type", None)
                refresh = getattr(session, "_ensure_problem_image_record", None)
                if callable(refresh) and step["toStatus"] in (2, 3):
                    try:
                        refresh(step["algoType"], item, step["toStatus"])
                    except Exception:
                        pass
                _refresh_stat(stat)
                changed += 1
                break
            else:
                raise KeyError(f"不存在的 algoType: {step['algoType']}")

        batch_id = ""
        if dry_run:
            session.accuracy = snapshot
        else:
            batch_id = f"ai-{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
            if not hasattr(session, "ai_batches") or not isinstance(session.ai_batches, dict):
                session.ai_batches = {}
            session.ai_batches[batch_id] = {
                "snapshot": copy.deepcopy(snapshot),
                "plan": applied,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "version": current_version,
            }
            session._persist_state()
            audit = {
                "batchId": batch_id,
                "action": "submit_decisions",
                "model": str(args.get("model") or ""),
                "promptVersion": str(args.get("promptVersion") or ""),
                "tokenUsed": int(args.get("tokenUsed", 0) or 0),
                "durationMs": int(args.get("durationMs", 0) or 0),
                "version": current_version,
                "changed": changed,
                "plan": applied,
            }
            _write_audit(session, audit)
            _event("decisions_applied", {"batchId": batch_id, "changed": changed})
        return {
            "dryRun": dry_run,
            "batchId": batch_id,
            "applied": 0 if dry_run else changed,
            "wouldApply": changed if dry_run else 0,
            "skipped": len(plan) - len(applied),
            "version": current_version,
            "plan": plan,
        }


def _undo_batch(session: Any, args: dict[str, Any]) -> dict[str, Any]:
    batch_id = str(args.get("batchId") or "").strip()
    if not batch_id:
        raise ValueError("缺少 batchId")
    with session.lock:
        batches = getattr(session, "ai_batches", None)
        if not isinstance(batches, dict) or batch_id not in batches:
            raise ValueError(f"未找到批次: {batch_id}")
        batch = batches.pop(batch_id)
        session.accuracy = copy.deepcopy(batch["snapshot"])
        categories = session.accuracy.get("data", {}).get("statistic")
        if isinstance(categories, list):
            for stat in categories:
                if isinstance(stat, dict):
                    _refresh_stat(stat)
        session._persist_state()
        _write_audit(session, {"batchId": batch_id, "action": "undo_batch"})
        _event("batch_undone", {"batchId": batch_id})
        return {"ok": True, "batchId": batch_id, "version": _session_version(session)}


def _export_counts(workspace: Any) -> dict[str, int]:
    session = _require_session(workspace)
    with session.lock:
        categories = session._current_categories()
        items = [item for category in categories for item in category.get("images") or []]
    return {
        "total": len(items),
        "unmarked": sum(1 for item in items if _status_value(item.get("auditStatus")) == 0),
        "accurate": sum(1 for item in items if _status_value(item.get("auditStatus")) == 1),
        "incorrect": sum(1 for item in items if _status_value(item.get("auditStatus")) == 2),
        "problem": sum(1 for item in items if _status_value(item.get("auditStatus")) == 3),
    }


def _export_preview(workspace: Any, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind") or "package").strip().lower()
    if kind not in ("package", "checklist"):
        raise ValueError(f"kind 无效: {kind}")
    session = _require_session(workspace)
    version = _session_version(session)
    counts = _export_counts(workspace)
    roots = _allowed_export_roots(workspace)
    if not roots:
        raise ValueError("导出白名单目录未配置，请检查审核输出目录")
    confirm_token = secrets.token_urlsafe(18)
    with _TOKEN_LOCK:
        _EXPORT_TOKENS[confirm_token] = {
            "kind": kind,
            "version": version,
            "workspace": id(workspace),
            "created_at": time.time(),
            "roots": [str(root) for root in roots],
        }
    return {
        "kind": kind,
        "version": version,
        "counts": counts,
        "canExport": counts["unmarked"] == 0,
        "confirmToken": confirm_token,
        "expiresInSeconds": 300,
        "allowedRoots": [str(root) for root in roots],
        "note": "清单和压缩包由现有导出流程一次生成；kind 只标记 AI 关注的产物。",
    }


def _export_execute(workspace: Any, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind") or "package").strip().lower()
    if kind not in ("package", "checklist"):
        raise ValueError(f"kind 无效: {kind}")
    token = str(args.get("confirmToken") or "").strip()
    with _TOKEN_LOCK:
        record = _EXPORT_TOKENS.get(token)
    if not isinstance(record, dict) or record.get("workspace") != id(workspace):
        raise ValueError("confirmToken 无效")
    if time.time() - float(record.get("created_at") or 0) > 300:
        with _TOKEN_LOCK:
            _EXPORT_TOKENS.pop(token, None)
        raise ValueError("confirmToken 已过期")
    if record.get("kind") != kind:
        raise ValueError("confirmToken 与 kind 不匹配")
    expected_version = str(args.get("expectedVersion") or "").strip()
    if expected_version and expected_version != record.get("version"):
        raise ValueError("审核状态已变化，请重新 preview")

    counts = _export_counts(workspace)
    if counts["unmarked"]:
        raise ValueError(f"仍有 {counts['unmarked']} 个未标注点位，不能导出")
    session = _require_session(workspace)
    if _session_version(session) != record.get("version"):
        raise ValueError("审核状态已变化，请重新 preview")

    paths = [str(root) for root in _allowed_export_roots(workspace)]
    if not paths:
        raise ValueError("导出白名单目录未配置")
    # 先执行现有导出流程，再核对产物落点；禁止把产物写到白名单之外。
    try:
        exported = workspace.export()
    except BaseException as exc:
        # 导出涉及大批量图片与 zip，任何异常（含 SystemExit/KeyboardInterrupt）
        # 都落盘一份堆栈，便于定位 HTTP 层"空响应"的真实根因。
        import traceback
        try:
            diag = Path(getattr(workspace, "temp_root", ".")) / "ai_mcp_export_error.log"
            diag.parent.mkdir(parents=True, exist_ok=True)
            with diag.open("a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
                fh.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        raise
    produced = {
        "package": str(exported.package),
        "checklist": str(exported.checklist),
        "origImagesZip": str(exported.orig_images_zip) if exported.orig_images_zip else None,
    }
    roots = [Path(value) for value in paths]
    for label in ("package", "checklist"):
        if not _path_under(produced[label], roots):
            raise ValueError(f"导出产物超出白名单目录: {label}")
    if produced["origImagesZip"] and not _path_under(produced["origImagesZip"], roots):
        raise ValueError("导出产物超出白名单目录: origImagesZip")

    with _TOKEN_LOCK:
        _EXPORT_TOKENS.pop(token, None)
    batch_id = f"export-{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
    with _TOKEN_LOCK:
        _EXPORT_BATCHES[batch_id] = {
            "workspace": id(workspace),
            "kind": kind,
            "files": [value for value in produced.values() if value],
            "version": record.get("version"),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "roots": paths,
        }
    result = {"ok": True, "batchId": batch_id, "kind": kind, **produced}
    _write_audit(
        session,
        {
            "batchId": batch_id,
            "action": "export_execute",
            "kind": kind,
            "version": record.get("version"),
            "counts": counts,
            "files": [value for value in produced.values() if value],
        },
        workspace,
    )
    _event("exported", result)
    return result


def _export_undo(workspace: Any, args: dict[str, Any]) -> dict[str, Any]:
    batch_id = str(args.get("batchId") or "").strip()
    if not batch_id:
        raise ValueError("缺少 batchId")
    with _TOKEN_LOCK:
        batch = _EXPORT_BATCHES.pop(batch_id, None)
    if not isinstance(batch, dict) or batch.get("workspace") != id(workspace):
        raise ValueError(f"未找到导出批次: {batch_id}")
    roots = [Path(value) for value in batch.get("roots") or []]
    if not roots:
        raise ValueError("导出批次缺少白名单信息")
    removed: list[str] = []
    skipped: list[str] = []
    for file_name in batch.get("files") or []:
        if not _path_under(file_name, roots):
            skipped.append(str(file_name))
            continue
        try:
            path = Path(file_name)
            if path.is_file():
                path.unlink()
                removed.append(str(path))
            else:
                skipped.append(str(path))
        except OSError:
            skipped.append(str(file_name))
    with workspace.lock:
        if workspace.exported is not None:
            exported_paths = {
                str(workspace.exported.package),
                str(workspace.exported.checklist),
            }
            if workspace.exported.orig_images_zip:
                exported_paths.add(str(workspace.exported.orig_images_zip))
            if exported_paths.issubset(set(batch.get("files") or [])):
                workspace.exported = None
    session = _require_session(workspace)
    _write_audit(
        session,
        {
            "batchId": batch_id,
            "action": "export_undo",
            "removed": removed,
            "skipped": skipped,
        },
        workspace,
    )
    _event("export_undone", {"batchId": batch_id, "removed": removed})
    return {"ok": True, "batchId": batch_id, "removed": removed, "skipped": skipped}


def _dispatch_call(workspace: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "review.list_items":
        session = _require_session(workspace)
        return _text_result(_list_items(session, args))
    if name == "review.get_evidence":
        session = _require_session(workspace)
        payload, meta = _build_evidence(session, args)
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(meta, ensure_ascii=False, sort_keys=True),
                },
                {
                    "type": "image",
                    "data": base64.b64encode(payload).decode("ascii"),
                    "mimeType": "image/jpeg",
                },
            ],
            "isError": False,
        }
    if name == "review.submit_decisions":
        session = _require_session(workspace)
        return _text_result(_submit_decisions(session, args))
    if name == "review.undo_batch":
        session = _require_session(workspace)
        return _text_result(_undo_batch(session, args))
    if name == "export.preview":
        return _text_result(_export_preview(workspace, args))
    if name == "export.execute":
        return _text_result(_export_execute(workspace, args))
    if name == "export.undo":
        return _text_result(_export_undo(workspace, args))
    if name == "system.events":
        return _text_result(ai_events(int(args.get("after", 0) or 0)))
    raise ValueError(f"未知工具: {name}")


def handle_mcp_request(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
    request_id = payload.get("id")
    method = str(payload.get("method") or "")
    try:
        if method == "initialize":
            requested = str((payload.get("params") or {}).get("protocolVersion") or "")
            result = {
                "protocolVersion": requested or "2025-06-18",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {
                    "name": "algorithmweb-offline-review",
                    "version": "0.1.0",
                },
            }
        elif method == "tools/list":
            result = {"tools": TOOL_DEFINITIONS}
        elif method == "tools/call":
            params = payload.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise ValueError("arguments 必须是对象")
            result = _dispatch_call(workspace, name, arguments)
        elif method == "resources/list":
            result = {"resources": []}
        elif method in ("notifications/initialized", "notifications/cancelled"):
            result = {}
        else:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"未知方法: {method}"},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except Exception as exc:
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": request_id, "result": _error_result(str(exc))}
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32000, "message": str(exc)},
        }
