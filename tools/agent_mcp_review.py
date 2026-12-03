#!/usr/bin/env python3
"""通过 AlgorithmWeb 的 agent MCP 完成离线包审核，并生成交付物。

闭环：
  1. 启动模式 1 本地审核服务（rebuild_sources.py，只作为服务，不被 AI 直接调用内部逻辑）
  2. MCP review.list_items 拉全量点位
  3. 用严格判定规则（map@50 + 小pt + agent 原判优先）生成 decisions
  4. MCP review.submit_decisions 先 dryRun 再 confirm（分批处理）
  5. MCP 校验状态，再调用 build_agent_deliverables.py 生成清单/处理后包/原图包

示例：
  python agent_mcp_review.py \
    --package "C:/Users/PANHO/Downloads/20261202102511_坪上风电场_algo_tool未审核离线包.zip" \
    --workdir "C:/code/AlgorithmWeb/.mcp_review_pingshang" \
    --out-dir "C:/code/AlgorithmWeb/output/ai_review_20261202_pingshang" \
    --station 坪上风电场 --confirm --register
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

import ai_review_loop as loop
from build_checklist_evidence import build_detail_index
from strict_verdict import decide_strict

BATCH_SIZE = 100
VERDICT = {1: "A", 2: "I", 3: "P", 0: "U"}
REASON_BY_CODE = {
    "NO_RESULT": "OTHER", "LOW_CONF": "OTHER", "BOX_M50": "OFFSET",
    "BOX_OFFSET": "OFFSET", "SMALL_PT_MISMATCH": "OTHER",
    "AGENT_PROBLEM": "OTHER", "AGENT_INCORRECT": "OTHER",
}


def list_all(port: int, only_unmarked: bool = True) -> tuple[str, list[dict]]:
    """分页拉取全部点位，返回当前 version 与 items。"""
    version = ""
    items: list[dict] = []
    offset = 0
    while True:
        data = loop.text_call(port, "review.list_items", {
            "onlyUnmarked": only_unmarked, "limit": 1000, "offset": offset,
        }, 1)
        version = data["version"]
        batch = data["items"]
        items.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000
    return version, items


def make_decisions(items: list[dict], detail: dict, low_conf: float,
                   allow_no_reference_accurate: bool) -> tuple[list[dict], list[dict]]:
    decisions: list[dict] = []
    summaries: list[dict] = []
    for it in items:
        algo = str(it.get("algoType") or "")
        image = str(it.get("imageName") or "")
        # MCP 的 key 用 "algo/image"，detail 索引用 "algo|image"
        key = f"{algo}|{image}" if algo and image else str(it.get("key") or "")
        point = str(it.get("pointName") or "")
        prior = int(it.get("auditStatus") or 0)
        rec = detail.get(key)
        out = decide_strict(rec, algo, point, low_conf, prior,
                            allow_no_reference_accurate)
        status = out["status"]
        decision = {
            "itemId": it["itemId"],
            "v": VERDICT[status],
            "c": round(float(out["confidence"]), 4),
            "e": out["basis"][:1500],
        }
        if status == 3:
            decision["r"] = REASON_BY_CODE.get(out["reason"], "OTHER")
        decisions.append(decision)
        summaries.append({
            "itemId": it["itemId"], "key": key, "algo": algo, "point": point,
            "status": status, "reason": out["reason"],
            "consistency": out["consistency"], "basis": out["basis"],
        })
    return decisions, summaries


def submit_batches(port: int, decisions: list[dict], model: str,
                   prompt_version: str, confirm: bool) -> list[dict]:
    results: list[dict] = []
    total = (len(decisions) + BATCH_SIZE - 1) // BATCH_SIZE
    for batch_no in range(total):
        chunk = decisions[batch_no * BATCH_SIZE:(batch_no + 1) * BATCH_SIZE]
        version, _ = list_all(port, only_unmarked=True)
        common = {
            "expectedVersion": version, "decisions": chunk, "model": model,
            "promptVersion": prompt_version, "tokenUsed": 0, "durationMs": 0,
        }
        preview = loop.text_call(port, "review.submit_decisions",
                                 {**common, "dryRun": True}, 1)
        applied = preview.get("wouldApply", 0)
        print(f"[dryRun {batch_no + 1}/{total}] wouldApply={applied} skipped={preview.get('skipped')}",
              flush=True)
        if not confirm:
            results.append(preview)
            continue
        result = loop.text_call(port, "review.submit_decisions",
                                {**common, "dryRun": False, "confirm": True}, 2)
        print(f"[submit {batch_no + 1}/{total}] applied={result.get('applied')} "
              f"batchId={result.get('batchId')}", flush=True)
        results.append(result)
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description="通过 agent MCP 审核离线包并生成交付物")
    ap.add_argument("--package", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--station", required=True)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--display-width", type=int, default=300)
    ap.add_argument("--low-conf", type=float, default=0.80)
    ap.add_argument("--allow-no-reference-accurate", action="store_true")
    ap.add_argument("--confirm", action="store_true", help="不加则只 dryRun")
    ap.add_argument("--register", action="store_true", help="登记到处理文件区")
    ap.add_argument("--model", default="WorkBuddy-Hy")
    ap.add_argument("--prompt-version", default="agent-mcp-strict-v2")
    args = ap.parse_args()

    package = Path(args.package).resolve()
    workdir = Path(args.workdir).resolve()
    out_dir = Path(args.out_dir).resolve()
    if not package.is_file():
        raise SystemExit("[x] 离线包不存在：" + str(package))
    workdir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    loop.PACKAGE = package
    loop.ensure_service(args.port, workdir)
    print(f"[i] MCP 服务就绪 http://127.0.0.1:{args.port}", flush=True)

    version, items = list_all(args.port, only_unmarked=True)
    print(f"[i] version={version} 待审点位={len(items)}", flush=True)
    if not items:
        print("[i] 没有待审点位，直接生成交付物", flush=True)

    detail = build_detail_index(package)
    decisions, summaries = make_decisions(
        items, detail, args.low_conf, args.allow_no_reference_accurate
    )
    dist = collections.Counter(s["status"] for s in summaries)
    print(f"[i] 严格判定分布 准确={dist[1]} 不准确={dist[2]} "
          f"问题图片={dist[3]} 待人工={dist[0]}", flush=True)

    dump = {
        "package": str(package), "version": version,
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": args.model, "promptVersion": args.prompt_version,
        "distribution": {str(k): v for k, v in dist.items()},
        "decisions": decisions, "summaries": summaries,
    }
    (workdir / "agent_decisions.json").write_text(
        json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("[i] 判定落盘:", workdir / "agent_decisions.json", flush=True)

    if decisions:
        submit_batches(args.port, decisions, args.model, args.prompt_version,
                       args.confirm)

    if not args.confirm:
        print("[i] dryRun 完成，未写入。确认后重跑并加 --confirm。", flush=True)
        return

    _, remaining = list_all(args.port, only_unmarked=True)
    print(f"[i] MCP 复核剩余未审核={len(remaining)}（待人工 U 不写入）", flush=True)

    # 从原始包 accuracy 生成同口径 synced zip + 清单 + 产物。
    # 判定与 MCP 提交使用同一 strict_verdict，口径一致。
    acc_name = next(n for n in __import__("zipfile").ZipFile(package).namelist()
                    if n.lower().startswith("accuracy_") and n.endswith(".zip"))
    import zipfile
    with zipfile.ZipFile(package) as z:
        acc_path = workdir / acc_name
        acc_path.write_bytes(z.read(acc_name))

    cmd = [
        sys.executable, str(Path(__file__).with_name("build_agent_deliverables.py")),
        "--package", str(package), "--accuracy-zip", str(acc_path),
        "--out-dir", str(out_dir), "--station", args.station,
        "--display-width", str(args.display_width),
        "--low-conf", str(args.low_conf),
    ]
    if args.allow_no_reference_accurate:
        cmd.append("--allow-no-reference-accurate")
    if args.register:
        cmd.append("--register")
    print("[i] 生成交付物:", " ".join(cmd), flush=True)
    import subprocess
    subprocess.run(cmd, check=True)


if __name__ == "__main__":
    main()
