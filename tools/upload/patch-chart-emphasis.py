#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-chart-emphasis.py —— 清单.xlsx「算法统计」两张图的展示调整

1) 堆叠直方图：图例自上而下的顺序与堆叠次序一致（堆顶在上、正常/准确在最下）
2) 弱化“准确/正常”区域：颜色压到背景层；强化其他状态：异常状态保持鲜艳、白描边加粗
3) 饼图单独处理：正常扇区与百分比文字转灰淡化，异常扇区保持鲜艳并用黑字加粗突出

沿用 patch.py 的读取/备份/幂等匹配工具，可重复运行。
"""
from __future__ import annotations

import argparse

from patch import INTERACTIVE, BACKUP_DIR, backup, read_raw, replace_once, write_raw

FUNC = "_write_algorithm_stats_sheet"

PATCHES = [
    {
        "label": "docstring 补充弱化/图例次序说明",
        "func": FUNC,
        "expect": 1,
        "old": """        2) 饼图：展示合计行各状态（准确/不准确/偏移/模糊/遮掩/未定义）占比，
           可伪 3D 化。
""",
        "new": """        2) 饼图：展示合计行各状态（准确/不准确/偏移/模糊/遮掩/未定义）占比，
           可伪 3D 化。
        两张图都弱化“准确/正常”（浅色、标签转灰），异常状态保持鲜艳；
        堆叠直方图的图例自上而下与堆叠次序一致（正常状态排在图例最下方）。
""",
    },
    {
        "label": "色彩：正常状态压到背景层，异常状态保持鲜艳",
        "func": FUNC,
        "expect": 1,
        "old": """        # 颜色渐变：状态自下而上由淡到鲜艳（准确淡，越往上的偏移/遮掩越鲜艳）
        if color_gradient:
            n = len(status_keys)
            palette = [
                _lighten(base_colors[i], (n - 1 - i) / max(1, n - 1) * 0.55)
                for i in range(n)
            ]
        else:
            palette = base_colors
        colors = dict(zip([label for _, label in status_keys], palette))
""",
        "new": """        # 颜色渐变：状态自下而上由淡到鲜艳（准确淡，越往上的偏移/遮掩越鲜艳）
        if color_gradient:
            n = len(status_keys)
            palette = [
                _lighten(base_colors[i], (n - 1 - i) / max(1, n - 1) * 0.18)
                for i in range(n)
            ]
        else:
            palette = list(base_colors)
        # 弱化“正常/准确”：该状态通常占绝大多数，颜色压到背景层，其余状态保持鲜艳优先被看到
        palette[0] = _lighten(base_colors[0], 0.80)
        colors = dict(zip([label for _, label in status_keys], palette))
        # 饼图直接在扇区旁标注文字，浅色不可读：正常状态用同色系中等深浅的文字色
        pie_label_colors = dict(colors)
        pie_label_colors["准确"] = _lighten(base_colors[0], 0.10)
""",
    },
    {
        "label": "图例顺序与堆叠次序一致",
        "func": FUNC,
        "expect": 1,
        "old": """        def _legend_handles():
            from matplotlib.patches import Patch
            entries = [(label, colors[label]) for _, label in status_keys]
""",
        "new": """        def _legend_handles():
            from matplotlib.patches import Patch
            # 图例自上而下的顺序与堆叠次序一致：堆顶状态在最上，正常状态在最下
            entries = [(label, colors[label]) for _, label in reversed(status_keys)]
""",
    },
    {
        "label": "3D 堆叠柱：正常段描边更细",
        "func": FUNC,
        "expect": 1,
        "old": """                    for key, label in status_keys:
                        values = np.array([algo_stats[a][key] for a in chart_algos])
                        ax.bar3d(
                            xpos, np.zeros(len(chart_algos)), bottoms,
                            0.6, 0.6, values,
                            color=colors[label], shade=True, alpha=0.95,
                            edgecolor="white", linewidth=0.5,
                        )
                        bottoms += values
""",
        "new": """                    for key, label in status_keys:
                        values = np.array([algo_stats[a][key] for a in chart_algos])
                        # 正常段描边更细，异常段描边加粗，视觉上把异常状态前移
                        is_normal = key == "correct"
                        ax.bar3d(
                            xpos, np.zeros(len(chart_algos)), bottoms,
                            0.6, 0.6, values,
                            color=colors[label], shade=True, alpha=0.95,
                            edgecolor="white",
                            linewidth=0.4 if is_normal else 0.8,
                        )
                        bottoms += values
""",
    },
    {
        "label": "2D 堆叠柱：正常段描边更细、异常段加粗",
        "func": FUNC,
        "expect": 1,
        "old": """                for key, label in status_keys:
                    values = np.array([algo_stats[a][key] for a in chart_algos])
                    ax.bar(chart_algos, values, bottom=bottoms, label=label, color=colors[label], width=0.6, edgecolor="white")
                    bottoms += values
""",
        "new": """                for key, label in status_keys:
                    values = np.array([algo_stats[a][key] for a in chart_algos])
                    # 正常段描边更细，异常段描边加粗，视觉上把异常状态前移
                    is_normal = key == "correct"
                    ax.bar(
                        chart_algos, values, bottom=bottoms, label=label,
                        color=colors[label], width=0.6, edgecolor="white",
                        linewidth=0.6 if is_normal else 1.0,
                    )
                    bottoms += values
""",
    },
    {
        "label": "饼图：自 12 点顺时针排布",
        "func": FUNC,
        "expect": 1,
        "old": """                autopct="%1.1f%%",
                startangle=90,
                shadow=pie_3d,
""",
        "new": """                autopct="%1.1f%%",
                startangle=90,
                counterclock=False,
                shadow=pie_3d,
""",
    },
    {
        "label": "饼图：正常标签转灰、异常标签加粗",
        "func": FUNC,
        "expect": 1,
        "old": """            # 逐标签设置颜色（按状态染色：准确、不准确等各用扇区颜色）与字号
            for txt in texts:
                label = txt.get_text()
                if pie_labels_colored and label in colors:
                    txt.set_color(colors[label])
                txt.set_fontsize(pie_labels_fontsize)
            # 百分比文字同步放大并加粗
            for at in autotexts:
                at.set_fontsize(max(9, pie_labels_fontsize - 2))
                at.set_color("black")
                at.set_weight("bold")
""",
        "new": """            # 逐标签设置颜色（按状态染色：准确、不准确等各用扇区颜色）与字号
            for txt in texts:
                label = txt.get_text()
                if pie_labels_colored and label in pie_label_colors:
                    txt.set_color(pie_label_colors[label])
                txt.set_fontsize(pie_labels_fontsize)
            # 百分比文字：异常状态黑字加粗突出，正常状态灰字淡化
            for at, (label, _, _) in zip(autotexts, pie_items):
                at.set_fontsize(max(9, pie_labels_fontsize - 2))
                if label == "准确":
                    at.set_color("#808080")
                    at.set_weight("normal")
                else:
                    at.set_color("black")
                    at.set_weight("bold")
""",
    },
]


def main() -> int:
    ap = argparse.ArgumentParser(description="调整清单.xlsx 算法统计图表的图例次序与状态强弱")
    ap.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = ap.parse_args()

    print(f"[FILE] {INTERACTIVE}")

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    applied = skipped = errors = 0
    for p in PATCHES:
        new_text, status = replace_once(text, p["old"], p["new"], p["expect"], p.get("func"))
        if status == "ok":
            text = new_text
            print(f"[OK]    {p['label']}")
            applied += 1
        elif status == "already":
            print(f"[SKIP]  {p['label']}（已应用）")
            skipped += 1
        else:
            print(f"[ERROR] {p['label']}（{status}）")
            errors += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁失败，未写入")
        return 1
    if applied == 0:
        print("[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("[DRY] 全部匹配通过，未写入")
        return 0

    backup(INTERACTIVE)
    write_raw(INTERACTIVE, text, has_bom, has_crlf)
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
