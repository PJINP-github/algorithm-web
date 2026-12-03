"""把批量推理结果里的图片重命名为「日期_序号 + 原扩展名」。

适用批次产物（batch_infer.py 生成的）：
    推理结果_20261118/
        已检出/<算法类别>/人员闯入：正常.jpg
        未检出/<算法类别>/未检出.jpg
重命名后（序号在整份结果内全局递增、不重复）：
        已检出/<算法类别>/20261118_0001.jpg
        未检出/<算法类别>/20261118_2894.jpg

说明：
    - 默认只预览，不改动任何文件；确认无误后加 --apply 才会落盘。
    - 只处理图片（jpg/jpeg/png/bmp/webp），其它文件一律不动。
    - 序号在整份结果文件夹内全局唯一；目标名已被占用时自动跳到下一个序号。
    - 采用「先改临时名、再改最终名」两阶段重命名，避免改名过程中互相撞名。
    - --apply 时在结果文件夹根目录写一份 重命名记录_<时间>.csv，便于回溯原名。

用法：
    python rename_result_images.py "D:\\批次\\推理结果_20261118"            # 预览
    python rename_result_images.py "D:\\批次\\推理结果_20261118" --apply    # 执行
    python rename_result_images.py "D:\\批次" --apply                        # 自动取最新的 推理结果_*

参数：
    --prefix  日期前缀，默认今天（YYYYMMDD）
    --start   起始序号，默认 1
    --width   序号位数（不足补零），默认 4，如 0001
    --scope   处理范围：both（默认，已检出+未检出）/ detected / undetected / any（整个结果目录）
    --no-log  不写重命名记录 CSV
"""

from __future__ import annotations

import argparse
import csv
import os
import re
from datetime import datetime
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
RESULT_PREFIX = "推理结果_"
DETECTED = "已检出"
UNDETECTED = "未检出"
PREVIEW_LIMIT = 20


def resolve_result_dir(target: Path) -> Path:
    """定位结果文件夹：直接指定结果目录，或指定批次根目录时取最新的 推理结果_*。"""
    target = target.expanduser().resolve()
    if not target.is_dir():
        raise SystemExit(f"目录不存在：{target}")
    if (target / DETECTED).is_dir() or (target / UNDETECTED).is_dir():
        return target
    candidates = sorted(
        (item for item in target.iterdir() if item.is_dir() and item.name.startswith(RESULT_PREFIX)),
        key=lambda item: item.name,
    )
    if not candidates:
        raise SystemExit(f"{target} 下没有 {RESULT_PREFIX}* 文件夹，请直接指定结果文件夹")
    return candidates[-1]


def collect_images(result_dir: Path, scope: str) -> list[Path]:
    """收集待重命名的图片，顺序固定：已检出 → 未检出，类别按名称、同类按原文件名。"""
    bases: list[Path] = []
    if scope == "any":
        bases = [result_dir]
    else:
        names = {
            "both": (DETECTED, UNDETECTED),
            "detected": (DETECTED,),
            "undetected": (UNDETECTED,),
        }[scope]
        for name in names:
            base = result_dir / name
            if base.is_dir():
                bases.append(base)
    found: list[Path] = []
    for base in bases:
        found.extend(
            sorted(
                (
                    path
                    for path in base.rglob("*")
                    if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
                ),
                key=lambda path: path.relative_to(base).as_posix().lower(),
            )
        )
    return found


def build_plan(
    result_dir: Path, paths: list[Path], prefix: str, start: int, width: int
) -> list[tuple[Path, Path]]:
    """分配目标文件名，保证整份结果内全局唯一；已是该前缀命名的文件原地保留。"""
    used = {
        item.name.lower()
        for item in result_dir.rglob("*")
        if item.is_file()
    }
    done_pattern = re.compile(rf"^{re.escape(prefix)}_\d+$")
    plan: list[tuple[Path, Path]] = []
    index = start
    for path in paths:
        # 重跑时不要二次改名：已经是 prefix_序号 且后缀小写的直接跳过
        if done_pattern.fullmatch(path.stem) and path.suffix == path.suffix.lower():
            continue
        suffix = path.suffix.lower()
        while True:
            name = f"{prefix}_{index:0{width}d}{suffix}"
            index += 1
            if name.lower() in used:
                continue
            used.add(name.lower())
            break
        plan.append((path, path.with_name(name)))
    return plan


def apply_plan(result_dir: Path, plan: list[tuple[Path, Path]]) -> tuple[int, list[tuple[Path, Path]]]:
    """两阶段重命名：先全部改成临时名，再改成最终名，避免源名与目标名互相占用。"""
    staging: list[tuple[Path, Path]] = []
    for order, (source, target) in enumerate(plan):
        temp = source.with_name(f".renaming_{os.getpid()}_{order}{source.suffix.lower()}")
        source.rename(temp)
        staging.append((temp, target))
    for temp, target in staging:
        temp.rename(target)
    return len(staging), plan


def write_log(result_dir: Path, plan: list[tuple[Path, Path]]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = result_dir / f"重命名记录_{stamp}.csv"
    for index in range(2, 1000):
        if not log_path.exists():
            break
        log_path = result_dir / f"重命名记录_{stamp}_{index}.csv"
    with log_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["旧路径", "新文件名"])
        for source, target in plan:
            writer.writerow([source.relative_to(result_dir).as_posix(), target.name])
    return log_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="把推理结果里的图片重命名为 日期_序号.原扩展名",
    )
    parser.add_argument("target", nargs="?", default=".", help="结果文件夹或批次根目录")
    parser.add_argument("--apply", action="store_true", help="真正执行重命名（默认只预览）")
    parser.add_argument("--prefix", default=datetime.now().strftime("%Y%m%d"), help="日期前缀，默认今天")
    parser.add_argument("--start", type=int, default=1, help="起始序号，默认 1")
    parser.add_argument("--width", type=int, default=4, help="序号位数，默认 4")
    parser.add_argument(
        "--scope",
        default="both",
        choices=["both", "detected", "undetected", "any"],
        help="处理范围：both=已检出+未检出（默认），any=整个结果目录",
    )
    parser.add_argument("--no-log", action="store_true", help="不写重命名记录 CSV")
    args = parser.parse_args()

    prefix = str(args.prefix).strip()
    if not prefix:
        raise SystemExit("--prefix 不能为空")
    start = max(1, int(args.start))
    width = max(1, min(10, int(args.width)))

    result_dir = resolve_result_dir(Path(args.target))
    images = collect_images(result_dir, args.scope)
    print(f"结果文件夹：{result_dir}")
    print(f"待处理图片：{len(images)} 张（范围：{args.scope}）")
    if not images:
        return

    plan = build_plan(result_dir, images, prefix, start, width)
    if not plan:
        print("无需重命名：目标文件名已全部就位。")
        return

    shown = plan if args.apply else plan[:PREVIEW_LIMIT]
    for source, target in shown:
        print(f"  {source.relative_to(result_dir).as_posix()}  ->  {target.name}")
    if not args.apply and len(plan) > len(shown):
        print(f"  …… 其余 {len(plan) - len(shown)} 条略（加 --apply 执行全部）")

    if not args.apply:
        print(f"\n预览模式：将重命名 {len(plan)} 张，示例 {plan[0][1].name} … {plan[-1][1].name}")
        print("确认无误后加 --apply 执行。")
        return

    try:
        count, done = apply_plan(result_dir, plan)
    except OSError as exc:
        raise SystemExit(f"重命名中断：{exc}") from exc
    print(f"\n已重命名 {count} 张，区间 {done[0][1].name} … {done[-1][1].name}")
    if not args.no_log:
        print(f"重命名记录：{write_log(result_dir, done).name}")


if __name__ == "__main__":
    main()
