#!/usr/bin/env python3
"""把重新判定的结果写回导出的 accuracy.zip，使压缩包与清单口径一致。

用法：
  python sync_accuracy_verdicts.py \
      --package <原始离线包.zip> \
      --accuracy-zip <导出目录>/accuracy_*.zip \
      --out <新的 accuracy_*.zip> \
      [--low-conf 0.80]
"""
from __future__ import annotations

import argparse
import io
import json
import zipfile
from pathlib import Path

from build_checklist_evidence import build_detail_index, decide

# accuracy 的 auditStatus 约定
STATUS_ACCURATE = 1
STATUS_INCORRECT = 2
STATUS_PROBLEM = 3


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", required=True)
    ap.add_argument("--accuracy-zip", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--low-conf", type=float, default=0.80)
    ap.add_argument("--allow-no-reference-accurate", action="store_true",
                    help="无标定框且无小pt目标时仍按置信度判准确（默认判待人工）")
    args = ap.parse_args()

    detail = build_detail_index(Path(args.package))
    with zipfile.ZipFile(args.accuracy_zip) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith("accuracy.json"))
        data = json.loads(zf.read(name))

    changed = 0
    for stat in (data.get("data") or {}).get("statistic") or []:
        algo = str(stat.get("algoType") or "")
        # 同步统计字段
        for item in stat.get("imagesData") or []:
            if not isinstance(item, dict):
                continue
            image = str(item.get("imageName") or "")
            point = str(item.get("pointName") or item.get("pointCode") or "")
            rec = detail.get(f"{algo}|{image}")
            try:
                prior = int(item.get("auditStatus") or 0)
            except (TypeError, ValueError):
                prior = 0
            (status, reason, recognition, conf, basis,
             map50, small_pt, consistency) = decide(
                rec, algo, point, args.low_conf, prior,
                args.allow_no_reference_accurate,
            )
            if status != int(item.get("auditStatus") or 0):
                changed += 1
            item["auditStatus"] = status
            item["abnormal_type"] = reason or ""
            item["recognition"] = recognition
            # 严格判定证据回写，供清单/审计/前端复核使用
            item["detail_map50"] = map50
            item["small_pt_result"] = small_pt
            item["agent_consistency"] = consistency
            item["judgement_basis"] = basis

        items = [x for x in (stat.get("imagesData") or []) if isinstance(x, dict)]
        stat["pointTotal"] = len(items)
        stat["correct"] = sum(1 for x in items if int(x.get("auditStatus") or 0) == STATUS_ACCURATE)
        stat["inaccuracy"] = sum(1 for x in items if int(x.get("auditStatus") or 0) == STATUS_INCORRECT)
        stat["blur"] = sum(1 for x in items if int(x.get("auditStatus") or 0) == STATUS_PROBLEM)
        correct = int(stat["correct"])
        inaccuracy = int(stat["inaccuracy"])
        stat["accuracyRate"] = round(correct / (correct + inaccuracy) * 100, 2) if (correct + inaccuracy) else 0

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(name, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print(f"saved {out} changed={changed}")


if __name__ == "__main__":
    main()
