#!/usr/bin/env python3
"""批量拉取证据缩略图，计算清晰度/亮度，筛出需人工/AI 复核的异常项。

用法：
  python quality_prescreen.py --out quality_report.json
"""
import argparse
import base64
import io
import json
import urllib.request
from PIL import Image, ImageStat

MCP = "http://127.0.0.1:8765/mcp"


def call(name, arguments, rid=1):
    payload = {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
               "params": {"name": name, "arguments": arguments}}
    req = urllib.request.Request(MCP, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    res = json.load(urllib.request.urlopen(req, timeout=60))
    if "error" in res:
        raise RuntimeError(str(res["error"]))
    return res["result"]["content"]


def get_thumb(item_id):
    content = call("review.get_evidence", {"itemId": item_id, "level": "thumb"})
    img = next((c for c in content if c.get("type") == "image"), None)
    if not img:
        return None
    return Image.open(io.BytesIO(base64.b64decode(img["data"]))).convert("L")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="quality_report.json")
    ap.add_argument("--blur-threshold", type=float, default=12.0)
    ap.add_argument("--dark-threshold", type=float, default=25.0)
    args = ap.parse_args()

    listed = json.loads(call("review.list_items",
                             {"onlyUnmarked": True, "limit": 1000})[0]["text"])
    more = json.loads(call("review.list_items",
                           {"onlyUnmarked": True, "limit": 1000, "offset": 1000}, 2)[0]["text"])
    items = listed["items"] + more["items"]
    print("总点位:", len(items))

    report = []
    for idx, it in enumerate(items):
        try:
            im = get_thumb(it["itemId"])
            if im is None:
                report.append({"itemId": it["itemId"], "error": "no image"})
                continue
            stat = ImageStat.Stat(im)
            mean = stat.mean[0]
            # 拉普拉斯方差近似：用像素差分方差衡量清晰度
            px = list(im.getdata())
            w, h = im.size
            diffs = []
            for y in range(1, h - 1, 2):
                row = y * w
                for x in range(1, w - 1, 2):
                    p = px[row + x]
                    diffs.append(abs(p - px[row + x - 1]) + abs(p - px[row - w + x]))
            if diffs:
                dm = sum(diffs) / len(diffs)
                var = sum((d - dm) ** 2 for d in diffs) / len(diffs)
                sharpness = var ** 0.5
            else:
                sharpness = 0.0
            abnormal = sharpness < args.blur_threshold or mean < args.dark_threshold
            report.append({
                "itemId": it["itemId"],
                "pointName": it["pointName"],
                "recognition": it["recognition"],
                "sharpness": round(sharpness, 2),
                "brightness": round(mean, 2),
                "abnormal": abnormal,
            })
        except Exception as exc:
            report.append({"itemId": it["itemId"], "error": str(exc)[:100]})
        if (idx + 1) % 100 == 0:
            print("processed", idx + 1)

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    abnormal = [r for r in report if r.get("abnormal")]
    errors = [r for r in report if r.get("error")]
    print("异常候选:", len(abnormal), "错误:", len(errors))
    for r in abnormal[:40]:
        print(" ", r["itemId"], "sharp=", r.get("sharpness"),
              "bright=", r.get("brightness"), r.get("pointName", "")[:30])


if __name__ == "__main__":
    main()
