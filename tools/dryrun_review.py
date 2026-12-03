#!/usr/bin/env python3
"""一键 dryRun 演示：自动启动本地审核服务（如未运行），拉取未标注点位，
以 A=准确 的示例判定发起 review.submit_decisions(dryRun=true)，不写入任何状态。

用法：
    python C:\\code\\AlgorithmWeb\\tools\\dryrun_review.py
    python C:\\code\\AlgorithmWeb\\tools\\dryrun_review.py --limit 16
    python C:\\code\\AlgorithmWeb\\tools\\dryrun_review.py --no-start   # 服务已启动时
"""

import argparse
import json
import os
import subprocess
import time
import urllib.request

ROOT = r"C:\code\AlgorithmWeb"
PY = r"C:\software\python311\python.exe"
TOOL_DIR = os.path.join(ROOT, "model", "Offline_Package_Organization-tag-0.0.12+python")
REBUILD = os.path.join(TOOL_DIR, "rebuild_sources.py")
_PACKAGE_CANDIDATES = [
    r"C:\Users\PANHO\Downloads\20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip",
    r"C:\Users\PANHO\Downloads\old\20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip",
]
PACKAGE = next((p for p in _PACKAGE_CANDIDATES if os.path.isfile(p)), _PACKAGE_CANDIDATES[0])
CONFIG = os.path.join(TOOL_DIR, "config-2.yaml")
DEMO = os.path.join(ROOT, ".mcp_dryrun")
MODE = "1"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def http_json(url, payload=None, timeout=10):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def service_alive(base):
    try:
        http_json(base + "/api/state", timeout=2)
        return True
    except Exception:
        return False


def start_service(base, wait_seconds=180):
    out = os.path.join(DEMO, "output")
    wrap = os.path.join(DEMO, "newwrap")
    os.makedirs(out, exist_ok=True)
    os.makedirs(wrap, exist_ok=True)
    cmd = [
        PY, REBUILD, MODE,
        "--package", PACKAGE,
        "--config", CONFIG,
        "--output", out,
        "--newwrap", wrap,
        "--interaction-mode", "local",
        "--host", HOST,
        "--port", str(DEFAULT_PORT),
        "--no-browser",
        "--log", os.path.join(DEMO, "demo.log"),
    ]
    log_fh = open(os.path.join(DEMO, "service.log"), "a", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, cwd=TOOL_DIR)
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if service_alive(base):
            return proc
        time.sleep(1)
    raise RuntimeError("服务启动超时，请查看 " + os.path.join(DEMO, "demo.log"))


def mcp_call(base, method, params=None, rid=1):
    payload = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        payload["params"] = params
    return http_json(base + "/mcp", payload, timeout=30)


def call_tool(base, name, arguments, rid=1):
    res = mcp_call(base, "tools/call", {"name": name, "arguments": arguments}, rid)
    if "error" in res:
        raise RuntimeError(str(res["error"]))
    return json.loads(res["result"]["content"][0]["text"])


def main():
    ap = argparse.ArgumentParser(description="离线包审核 dryRun 演示（不写入状态）")
    ap.add_argument("--limit", type=int, default=8, help="取多少条未标注点位（默认 8）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="服务端口（默认 8765）")
    ap.add_argument("--no-start", action="store_true", help="服务必须已启动，不自动启动")
    args = ap.parse_args()

    base = "http://%s:%d" % (HOST, args.port)
    proc = None
    if service_alive(base):
        print("[i] 复用已运行的审核服务:", base)
    else:
        if args.no_start:
            raise SystemExit("[x] 服务未运行，请先启动，或去掉 --no-start")
        print("[i] 正在启动本地审核服务…（首次解压约 964MB，可能需要 1-2 分钟）")
        proc = start_service(base)
        print("[i] 服务已就绪:", base + "/api/state")

    listed = call_tool(base, "review.list_items", {"onlyUnmarked": True, "limit": args.limit}, 1)
    version = listed["version"]
    items = listed["items"]
    print("[i] 审核版本:", version)
    print("[i] 待审总数: %s，本批: %d" % (listed["total"], len(items)))

    decisions = [{"itemId": it["itemId"], "v": "A", "c": 0.9} for it in items]
    print("[i] 示例判定（全部 A=准确，可自行改为 I/P/U）:")
    for d in decisions:
        print("     ", json.dumps(d, ensure_ascii=False))

    result = call_tool(base, "review.submit_decisions", {
        "expectedVersion": version,
        "dryRun": True,
        "model": "WorkBuddy-Hy",
        "promptVersion": "review-v1",
        "tokenUsed": 105 * len(decisions),
        "durationMs": 300 * len(decisions),
        "decisions": decisions,
    }, 2)

    print("\n=== dryRun 结果（不写入状态，可安全反复跑） ===")
    for key in ("dryRun", "wouldApply", "applied", "skipped", "version", "batchId"):
        print("  %s: %s" % (key, result.get(key)))
    for plan in result.get("plan", []):
        print("    %s  %s -> %s  %s  c=%s" % (
            plan.get("itemId"), plan.get("fromStatus"), plan.get("toStatus"),
            plan.get("toReason"), plan.get("confidence")))

    if proc is not None:
        print("\n[i] 服务由本脚本启动，仍在运行（端口 %d）。" % args.port)


if __name__ == "__main__":
    main()
