#!/usr/bin/env python3
"""AI 直接审核编排器（WorkBuddy 使用）。

只通过 HTTP MCP 端点与审核页交互，不 import 任何内部 Python 模块。
闭环：start -> fetch -> (AI 用 ViewImage 看图并写 decisions.json) -> submit -> status -> export

示例：
  python ai_review_loop.py start
  python ai_review_loop.py fetch --limit 8
  python ai_review_loop.py submit --batch .mcp_review/batch_001.json \
      --decisions .mcp_review/decisions.json --confirm
  python ai_review_loop.py status
  python ai_review_loop.py export --kind package --confirm
"""

import argparse
import base64
import io
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"C:\code\AlgorithmWeb")
PY = r"C:\software\python311\python.exe"
TOOL_DIR = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python"
REBUILD = TOOL_DIR / "rebuild_sources.py"
_PACKAGE_CANDIDATES = [
    Path(r"C:\Users\PANHO\Downloads\20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip"),
    Path(r"C:\Users\PANHO\Downloads\old\20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip"),
]


def _resolve_package() -> Path:
    """包可能从 Downloads 移到 Downloads\\old；按候选顺序找第一个存在的。"""
    for candidate in _PACKAGE_CANDIDATES:
        if candidate.is_file():
            return candidate
    return _PACKAGE_CANDIDATES[0]


PACKAGE = _resolve_package()
CONFIG = TOOL_DIR / "config-2.yaml"
MODE = "1"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_WORK = ROOT / ".mcp_review"


def base_url(port):
    return "http://%s:%d" % (HOST, port)


def http_json(url, payload=None, timeout=30):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def alive(port):
    try:
        http_json(base_url(port) + "/api/state", timeout=2)
        return True
    except Exception:
        return False


def ensure_service(port, workdir, no_start=False):
    if alive(port):
        return None
    if no_start:
        raise SystemExit("[x] 服务未运行，请先 start，或去掉 --no-start")
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "output").mkdir(exist_ok=True)
    (workdir / "newwrap").mkdir(exist_ok=True)
    cmd = [
        PY, str(REBUILD), MODE,
        "--package", str(PACKAGE),
        "--config", str(CONFIG),
        "--output", str(workdir / "output"),
        "--newwrap", str(workdir / "newwrap"),
        "--interaction-mode", "local",
        "--host", HOST,
        "--port", str(port),
        "--no-browser",
        "--log", str(workdir / "demo.log"),
    ]
    fh = open(workdir / "service.log", "a", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=str(TOOL_DIR))
    for _ in range(180):
        if alive(port):
            return proc
        time.sleep(1)
    raise RuntimeError("服务启动超时，请查看 " + str(workdir / "demo.log"))


def mcp(port, method, params=None, rid=1):
    payload = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        payload["params"] = params
    return http_json(base_url(port) + "/mcp", payload, timeout=60)


def call(port, name, arguments, rid=1):
    res = mcp(port, "tools/call", {"name": name, "arguments": arguments}, rid)
    if isinstance(res, dict) and res.get("error"):
        raise RuntimeError(str(res["error"]))
    return res


def text_call(port, name, arguments, rid=1):
    res = call(port, name, arguments, rid)
    obj = json.loads(res["result"]["content"][0]["text"])
    if isinstance(obj, dict) and obj.get("error"):
        raise RuntimeError(str(obj["error"]))
    return obj


def safe_id(item_id):
    return re.sub(r"[^0-9A-Za-z_-]", "_", item_id)


def label_image(data, item_id):
    from PIL import Image, ImageDraw
    im = Image.open(io.BytesIO(data)).convert("RGB")
    header = 20
    out = Image.new("RGB", (im.width, im.height + header), (18, 18, 18))
    out.paste(im, (0, header))
    ImageDraw.Draw(out).text((4, 3), "ITEM " + item_id, fill=(255, 220, 80))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=85, subsampling=2)
    return buf.getvalue()


def next_batch_no(workdir):
    n = 1
    while (workdir / ("batch_%03d.json" % n)).exists():
        n += 1
    return n


def cmd_start(args):
    ensure_service(args.port, args.workdir)
    print("[i] 服务就绪:", base_url(args.port))


def cmd_fetch(args):
    ensure_service(args.port, args.workdir, args.no_start)
    listed = text_call(args.port, "review.list_items",
                       {"onlyUnmarked": True, "limit": args.limit}, 1)
    version, items = listed["version"], listed["items"]
    if not items:
        print("[i] 没有未标注点位")
        return
    evdir = args.workdir / "evidence"
    evdir.mkdir(parents=True, exist_ok=True)
    n = next_batch_no(args.workdir)
    records = []
    for idx, it in enumerate(items):
        res = call(args.port, "review.get_evidence",
                   {"itemId": it["itemId"], "level": args.level}, 10 + idx)
        content = res["result"]["content"]
        img_part = next((c for c in content if c.get("type") == "image"), None)
        meta_part = next((c for c in content if c.get("type") == "text"), None)
        if not img_part or not meta_part:
            raise RuntimeError("证据结构异常: " + it["itemId"])
        raw = base64.b64decode(img_part["data"])
        img_path = evdir / (safe_id(it["itemId"]) + ".jpg")
        img_path.write_bytes(label_image(raw, it["itemId"]))
        records.append({
            "itemId": it["itemId"],
            "key": it["key"],
            "pointName": it["pointName"],
            "recognition": it["recognition"],
            "bbox": it.get("bbox"),
            "detailAvailable": it.get("detailAvailable"),
            "imagePath": str(img_path),
            "meta": json.loads(meta_part["text"]),
        })
    batch = {
        "batchNo": n,
        "version": version,
        "level": args.level,
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "totalUnmarked": listed["total"],
        "protocol": listed["protocol"],
        "items": records,
    }
    bpath = args.workdir / ("batch_%03d.json" % n)
    bpath.write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[i] version=%s 未标注总数=%s 本批=%d" % (version, listed["total"], len(records)))
    print("[i] 批次文件:", bpath)
    print("[i] 请逐张查看下列证据图（SRC=原图，INFER=推理图），再写 decisions.json：")
    for r in records:
        print("  %-6s %-8s %-30s %s" % (
            r["itemId"], r["recognition"], r["pointName"][:28], r["imagePath"]))


def cmd_submit(args):
    batch = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    raw = json.loads(Path(args.decisions).read_text(encoding="utf-8"))
    decisions = raw.get("decisions", raw) if isinstance(raw, dict) else raw
    if not isinstance(decisions, list) or not decisions:
        raise SystemExit("[x] decisions 为空")
    valid = {r["itemId"] for r in batch["items"]}
    for d in decisions:
        if d.get("itemId") not in valid:
            raise SystemExit("[x] 未知 itemId: " + str(d.get("itemId")))
        verdict = str(d.get("v") or "").upper()
        if verdict not in ("A", "I", "P", "U"):
            raise SystemExit("[x] v 无效: " + str(verdict))
        if verdict == "P" and not d.get("r"):
            raise SystemExit("[x] P 必须带 r")
        conf = float(d.get("c", 0) or 0)
        if not 0 <= conf <= 1:
            raise SystemExit("[x] c 越界: " + str(conf))
        d["v"] = verdict
    common = {
        "expectedVersion": batch["version"],
        "decisions": decisions,
        "model": args.model,
        "promptVersion": args.promptVersion,
        "tokenUsed": args.tokenUsed,
        "durationMs": args.durationMs,
    }
    preview = text_call(args.port, "review.submit_decisions",
                        {**common, "dryRun": True}, 1)
    print("=== dryRun（未写入） ===")
    for key in ("dryRun", "wouldApply", "applied", "skipped", "version"):
        print("  %s: %s" % (key, preview.get(key)))
    for plan in preview.get("plan", []):
        print("    %s  %s -> %s  %s" % (
            plan.get("itemId"), plan.get("fromStatus"),
            plan.get("toStatus"), plan.get("toReason")))
    if not args.confirm:
        print("[i] 未加 --confirm，未提交。确认无误后重跑并加 --confirm。")
        return
    result = text_call(args.port, "review.submit_decisions",
                       {**common, "dryRun": False, "confirm": True}, 2)
    audit = args.workdir / "submitted.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    with audit.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"batchNo": batch["batchNo"],
                             "result": result,
                             "decisions": decisions}, ensure_ascii=False) + "\n")
    print("=== 已提交 ===")
    for key in ("applied", "skipped", "version", "batchId"):
        print("  %s: %s" % (key, result.get(key)))
    print("[i] 如需回滚: python ai_review_loop.py undo --batchId " + str(result.get("batchId")))


def cmd_status(args):
    listed = text_call(args.port, "review.list_items",
                       {"onlyUnmarked": True, "limit": 1}, 1)
    print("[i] version:", listed["version"])
    print("[i] 未标注总数:", listed["total"])
    if listed["items"]:
        print("[i] 下一个待审:", listed["items"][0]["itemId"],
              listed["items"][0]["pointName"])


def cmd_events(args):
    data = text_call(args.port, "system.events", {"after": args.after}, 1)
    for ev in data.get("events", []):
        print(ev.get("seq"), ev.get("type"),
              json.dumps(ev.get("payload", {}), ensure_ascii=False)[:200])


def cmd_undo(args):
    print(json.dumps(text_call(args.port, "review.undo_batch",
                               {"batchId": args.batchId}, 1),
                     ensure_ascii=False, indent=2))


def cmd_export(args):
    preview = text_call(args.port, "export.preview", {"kind": args.kind}, 1)
    print("=== export.preview ===")
    for key in ("kind", "version", "counts", "canExport",
                "confirmToken", "expiresInSeconds", "allowedRoots"):
        print("  %s: %s" % (key, preview.get(key)))
    if not args.confirm:
        print("[i] 未加 --confirm，未导出。")
        return
    if not preview.get("canExport") and not args.allow_unmarked:
        raise SystemExit("[x] 仍有未标注点位，禁止导出；如确需导出请加 --allow-unmarked")
    result = text_call(args.port, "export.execute", {
        "kind": args.kind,
        "confirmToken": preview["confirmToken"],
        "expectedVersion": preview["version"],
    }, 2)
    print("=== 已导出 ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_export_undo(args):
    print(json.dumps(text_call(args.port, "export.undo",
                               {"batchId": args.batchId}, 1),
                     ensure_ascii=False, indent=2))


def add_common(parser):
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--workdir", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--package", type=Path, default=None,
                        help="要审核的未审核离线包.zip（默认门头沟历史包）")


def main():
    ap = argparse.ArgumentParser(description="AI 直接审核编排器（只走 MCP，不碰内部模块）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("start", help="启动/确认本地审核服务")
    add_common(p); p.set_defaults(fn=cmd_start)

    p = sub.add_parser("fetch", help="拉取一批证据图并落盘")
    add_common(p)
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--level", choices=["thumb", "crop", "full"], default="thumb")
    p.add_argument("--no-start", action="store_true")
    p.set_defaults(fn=cmd_fetch)

    p = sub.add_parser("submit", help="提交 AI 判定 JSON")
    add_common(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--decisions", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--model", default="WorkBuddy-Hy")
    p.add_argument("--promptVersion", default="review-v1")
    p.add_argument("--tokenUsed", type=int, default=0)
    p.add_argument("--durationMs", type=int, default=0)
    p.set_defaults(fn=cmd_submit)

    p = sub.add_parser("status", help="查看未标注进度")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("events", help="查看审核事件")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--after", type=int, default=0)
    p.set_defaults(fn=cmd_events)

    p = sub.add_parser("undo", help="回滚批量提交")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--batchId", required=True)
    p.set_defaults(fn=cmd_undo)

    p = sub.add_parser("export", help="导出清单/压缩包")
    add_common(p)
    p.add_argument("--kind", choices=["package", "checklist"], default="package")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--allow-unmarked", action="store_true")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("export-undo", help="回滚导出")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--batchId", required=True)
    p.set_defaults(fn=cmd_export_undo)

    args = ap.parse_args()
    if getattr(args, "package", None):
        globals()["PACKAGE"] = Path(args.package).resolve()
        if not PACKAGE.is_file():
            raise SystemExit("[x] 离线包不存在：" + str(PACKAGE))
    args.fn(args)


if __name__ == "__main__":
    main()
