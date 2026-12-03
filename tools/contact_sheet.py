#!/usr/bin/env python3
"""把 MCP 证据图拼成带 ID 标签的联系表，供 AI 批量看图复核。

用法：
  python contact_sheet.py --ids 0:0,0:1,0:2 --out sheet.jpg --cols 4
  python contact_sheet.py --rec-empty --out empty_sheet.jpg --cols 4
"""
import argparse
import base64
import io
import json
import urllib.request
from PIL import Image, ImageDraw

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


def evidence_bytes(item_id, level="thumb"):
    content = call("review.get_evidence", {"itemId": item_id, "level": level})
    img = next((c for c in content if c.get("type") == "image"), None)
    if not img:
        raise RuntimeError("无图片: " + item_id)
    return Image.open(io.BytesIO(base64.b64decode(img["data"]))).convert("RGB")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="")
    ap.add_argument("--rec-empty", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--cell", type=int, default=320)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    ids = [x for x in args.ids.split(",") if x]
    if args.rec_empty:
        listed = json.loads(call("review.list_items",
                                 {"onlyUnmarked": True, "limit": 1000})[0]["text"])
        more = json.loads(call("review.list_items",
                               {"onlyUnmarked": True, "limit": 1000, "offset": 1000}, 2)[0]["text"])
        all_items = listed["items"] + more["items"]
        ids = [x["itemId"] for x in all_items if not x["recognition"]]
    if args.limit:
        ids = ids[:args.limit]

    cell = args.cell
    label_h = 22
    rows = (len(ids) + args.cols - 1) // args.cols
    sheet = Image.new("RGB", (args.cols * cell, rows * (cell + label_h)), (25, 25, 25))
    draw = ImageDraw.Draw(sheet)
    for idx, item_id in enumerate(ids):
        try:
            im = evidence_bytes(item_id)
        except Exception as exc:
            im = Image.new("RGB", (cell, cell), (80, 30, 30))
            ImageDraw.Draw(im).text((4, 4), "ERR", fill=(255, 255, 255))
        im.thumbnail((cell, cell))
        x = (idx % args.cols) * cell
        y = (idx // args.cols) * (cell + label_h)
        paste_x = x + (cell - im.width) // 2
        paste_y = y + label_h + (cell - im.height) // 2
        sheet.paste(im, (paste_x, paste_y))
        draw.rectangle((x, y, x + cell - 1, y + label_h - 1), fill=(18, 18, 18))
        draw.text((x + 4, y + 4), "ITEM " + item_id, fill=(255, 220, 80))
    sheet.save(args.out, "JPEG", quality=82, subsampling=2)
    print("saved", args.out, "items=", len(ids), "size=", sheet.size)


if __name__ == "__main__":
    main()
