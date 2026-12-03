#!/usr/bin/env python3
"""一次生成 agent 审核交付物，并登记到 AlgorithmWeb「处理文件区」。

产物：
1. <站名>_algo_tool离线包.zip        —— 用严格判定后的 accuracy.zip 替换原包内条目
2. <包名>-清单.xlsx                  —— 含 map@50 / 小pt结果 / 一致性 的图片清单
3. orig_images-<去未审核包名>.zip     —— 不准确 + 问题图片的原始图片，供重跑

用法：
  python build_agent_deliverables.py \
      --package "C:/Users/PANHO/Downloads/old/<原始未审核包>.zip" \
      --accuracy-zip "<导出目录>/accuracy_<任务号>.zip" \
      --out-dir "C:/code/AlgorithmWeb/output/ai_review_20261202" \
      --station "500kV门头沟变电站" --register
"""
from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
OFFLINE_FILES = PROJECT_ROOT / "sources" / "Inventory_folder" / "offline" / "u1_panjinping" / "_offline_files.json"


def run(script: str, args: list[str]) -> None:
    cmd = [sys.executable, str(TOOLS / script), *args]
    print("RUN", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=str(TOOLS))


def repackage(package: Path, synced_accuracy: Path, out: Path) -> None:
    """按既有导出约定生成被 agent 处理的离线包。

    - 只保留 accuracy_*.zip（替换为完整新 zip 字节）和 image_result_*.zip；
      与 ReviewSession.export() 的 keep_detail=False 行为一致。
    - 内层 zip 为已压缩 JPEG，统一用 DEFLATE 6 压缩，得到约 600MB 的交付包。
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    replaced = 0
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(
            out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst:
        for item in src.infolist():
            name = item.filename
            low = name.lower()
            if low.startswith("detail_") and low.endswith(".zip"):
                continue
            if not (low.startswith("accuracy_") or low.startswith("image_result_")):
                continue
            data = src.read(name)
            if low.startswith("accuracy_") and low.endswith(".zip"):
                data = synced_accuracy.read_bytes()
                replaced += 1
                print(f"  replaced {name} <- {synced_accuracy.name}", flush=True)
            dst.writestr(name, data)
    if replaced != 1:
        raise RuntimeError(f"预期替换 1 个 accuracy zip，实际 {replaced}")
    with zipfile.ZipFile(out) as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"重打包损坏: {bad}")
    print(f"saved {out} size={out.stat().st_size}", flush=True)


def build_orig_images(package: Path, synced_accuracy: Path, out: Path) -> None:
    """收集不准确(2) + 问题图片(3) 的原图，结构 <algoType>/<imageName>。"""
    with zipfile.ZipFile(synced_accuracy) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith("accuracy.json"))
        data = json.loads(zf.read(name))
    wanted: set[tuple[str, str]] = set()
    for stat in (data.get("data") or {}).get("statistic") or []:
        algo = str(stat.get("algoType") or "")
        for item in stat.get("imagesData") or []:
            if not isinstance(item, dict):
                continue
            try:
                status = int(item.get("auditStatus") or 0)
            except (TypeError, ValueError):
                status = 0
            if status in (2, 3):
                wanted.add((algo, str(item.get("imageName") or "")))
    print(f"orig_images wanted={len(wanted)}", flush=True)

    written = 0
    fallback = 0
    with zipfile.ZipFile(package) as outer:
        detail_name = next(n for n in outer.namelist()
                           if n.lower().startswith("detail_") and n.endswith(".zip"))
        image_name = next(n for n in outer.namelist()
                          if n.lower().startswith("image_result_") and n.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(outer.read(detail_name))) as zf:
            by_name: dict[str, list[str]] = {}
            for n in zf.namelist():
                if n.lower().endswith((".jpg", ".jpeg", ".png")):
                    by_name.setdefault(Path(n).name, []).append(n)
            with zipfile.ZipFile(io.BytesIO(outer.read(image_name))) as izf:
                fallback_by_name: dict[str, list[str]] = {}
                for n in izf.namelist():
                    if n.lower().endswith((".jpg", ".jpeg", ".png")):
                        fallback_by_name.setdefault(Path(n).name, []).append(n)
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst:
                    for algo, image in sorted(wanted):
                        candidates = by_name.get(image, [])
                        path = next((p for p in candidates if f"/{algo}/" in f"/{p}"), None) or (candidates[0] if candidates else None)
                        source = zf
                        if not path:
                            candidates = fallback_by_name.get(image, [])
                            path = next((p for p in candidates if f"/{algo}/" in f"/{p}"), None) or (candidates[0] if candidates else None)
                            source = izf
                            if path:
                                fallback += 1
                        if not path:
                            print(f"  WARN missing {algo}/{image}", flush=True)
                            continue
                        dst.writestr(f"{algo}/{image}", source.read(path))
                        written += 1
    print(f"saved {out} images={written} (image_result 兜底 {fallback}) size={out.stat().st_size}", flush=True)


def register(files: list[Path]) -> None:
    """把产物写入 offline 用户目录的 _offline_files.json，供处理文件区列出与下载。"""
    record_file = OFFLINE_FILES
    if not record_file.exists():
        candidates = sorted((PROJECT_ROOT / "sources" / "Inventory_folder" / "offline").glob("*/_offline_files.json"))
        if not candidates:
            candidates = sorted((PROJECT_ROOT / "sources" / "produced" / "offline").glob("*/_offline_files.json"))
        record_file = candidates[0] if candidates else record_file
    if not record_file.exists():
        print(f"WARN 未找到 _offline_files.json，跳过登记", flush=True)
        return
    records = json.loads(record_file.read_text(encoding="utf-8"))
    existing = {r.get("path") for r in records if isinstance(r, dict)}
    now = str(int(time.time()))
    for path in files:
        rel = path.resolve().relative_to(PROJECT_ROOT).as_posix()
        if rel in existing:
            continue
        records.append({
            "path": rel,
            "name": path.name,
            "display_name": path.name,
            "kind": "file",
            "size": path.stat().st_size,
            "modified": now,
        })
        print(f"  register {rel}", flush=True)
    record_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"updated {record_file} entries={len(records)}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", required=True, help="原始未审核离线包.zip")
    ap.add_argument("--accuracy-zip", required=True, help="导出的 accuracy_*.zip")
    ap.add_argument("--out-dir", required=True, help="交付目录")
    ap.add_argument("--station", required=True, help="站点名称，用于产物命名")
    ap.add_argument("--display-width", type=int, default=300)
    ap.add_argument("--low-conf", type=float, default=0.80)
    ap.add_argument("--allow-no-reference-accurate", action="store_true")
    ap.add_argument("--register", action="store_true", help="登记到处理文件区")
    args = ap.parse_args()

    package = Path(args.package).resolve()
    acc = Path(args.accuracy_zip).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = package.stem.replace("未审核", "")

    synced = out_dir / f"accuracy_synced_{acc.stem}.zip"
    checklist = out_dir / f"{args.station}_algo_tool离线包-清单.xlsx"
    processed = out_dir / f"{args.station}_algo_tool离线包.zip"
    orig = out_dir / f"orig_images-{stem}.zip"

    common = ["--package", str(package), "--accuracy-zip", str(acc),
              "--low-conf", str(args.low_conf)]
    if args.allow_no_reference_accurate:
        common.append("--allow-no-reference-accurate")

    run("sync_accuracy_verdicts.py", [*common, "--out", str(synced)])
    run("build_checklist_evidence.py", [*common, "--out", str(checklist),
                                        "--display-width", str(args.display_width)])
    repackage(package, synced, processed)
    build_orig_images(package, synced, orig)

    if args.register:
        register([processed, checklist, orig])
    print("DONE", flush=True)
    for p in (processed, checklist, orig):
        print(f"  {p}  {p.stat().st_size / 1048576:.1f} MB", flush=True)


if __name__ == "__main__":
    main()
