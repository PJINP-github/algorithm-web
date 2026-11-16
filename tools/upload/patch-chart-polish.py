#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-chart-polish.py —— 清单.xlsx「算法统计」图表第二轮调整

1) 饼图：内部百分比、外部状态名改为“梯度螺旋”错级排布，窄扇区密集时逐级外推半径，
   不再相互遮盖；内部百分比按底色反色（深底白字 / 浅底深字）。
2) 相邻堆叠层色差加强：模糊=深红、遮掩=浅紫、未定义=深棕，明暗交替。
3) 新增 checklist_chart 配置：bar_width / bar_gap / bar_edge_width / bar_edge_color，
   并把柱宽、边界线粗细与颜色接到 2D / 3D 堆叠柱上；bar_gap>0 时在堆叠层之间留缝。

沿用 patch.py 的读取/备份/幂等匹配工具，可重复运行。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from patch import BACKUP_DIR, ROOT, backup, read_raw, replace_once, write_raw

PY_TARGET = "py"
FUNC = "_write_algorithm_stats_sheet"
CONFIG_TARGETS = ["config-1.yaml", "config-2.yaml", "config-3.yaml"]

PATCHES = [
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 默认值",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """        "pie_labels_fontsize": 13,
        "pie_labels_colored": True,
    }
""",
        "new": """        "pie_labels_fontsize": 13,
        "pie_labels_colored": True,
        "bar_width": 0.6,
        "bar_gap": 0.0,
        "bar_edge_width": 0.8,
        "bar_edge_color": "white",
    }
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 解析柱宽/间隔/边界",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    if "pie_labels_colored" in parsed:
        result["pie_labels_colored"] = str(parsed["pie_labels_colored"]).strip().lower() in ("1", "true", "yes", "on")
    return result
""",
        "new": """    if "pie_labels_colored" in parsed:
        result["pie_labels_colored"] = str(parsed["pie_labels_colored"]).strip().lower() in ("1", "true", "yes", "on")
    for key in ("bar_width", "bar_gap", "bar_edge_width"):
        if key in parsed:
            try:
                result[key] = max(0.0, float(parsed[key]))
            except (TypeError, ValueError):
                pass
    if parsed.get("bar_edge_color"):
        # 配置里的 “#” 会被当成注释截断，因此允许直接写 6 位十六进制（如 333333）
        color = str(parsed["bar_edge_color"]).strip().strip('"').strip("'")
        if re.fullmatch(r"[0-9A-Fa-f]{6}", color):
            color = "#" + color
        result["bar_edge_color"] = color
    return result
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart docstring 补充键名",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    bar_figsize / pie_figsize / pie_labels_fontsize / pie_labels_colored；
""",
        "new": """    bar_figsize / pie_figsize / pie_labels_fontsize / pie_labels_colored /
    bar_width / bar_gap / bar_edge_width / bar_edge_color；
""",
    },
    {
        "target": PY_TARGET,
        "label": "method docstring 补充螺旋/配置说明",
        "func": FUNC,
        "expect": 1,
        "old": """        2) 饼图：展示合计行各状态（准确/不准确/偏移/模糊/遮掩/未定义）占比，
           可伪 3D 化。
""",
        "new": """        2) 饼图：展示合计行各状态（准确/不准确/偏移/模糊/遮掩/未定义）占比，
           可伪 3D 化；内部百分比与外部状态名按梯度螺旋逐级错开半径，避免相互遮盖。
""",
    },
    {
        "target": PY_TARGET,
        "label": "读取柱宽/间隔/边界配置",
        "func": FUNC,
        "expect": 1,
        "old": """        pie_labels_fontsize = int(chart_cfg.get("pie_labels_fontsize", 13))
        pie_labels_colored = bool(chart_cfg.get("pie_labels_colored", True))
""",
        "new": """        pie_labels_fontsize = int(chart_cfg.get("pie_labels_fontsize", 13))
        pie_labels_colored = bool(chart_cfg.get("pie_labels_colored", True))
        bar_width = float(chart_cfg.get("bar_width", 0.6))
        bar_gap = float(chart_cfg.get("bar_gap", 0.0))
        bar_edge_width = float(chart_cfg.get("bar_edge_width", 0.8))
        bar_edge_color = str(chart_cfg.get("bar_edge_color", "white"))
        try:
            matplotlib.colors.to_rgba(bar_edge_color)
        except (ValueError, TypeError):
            # 颜色写错时不至于让两张图一起失败，回退白边
            bar_edge_color = "white"
""",
    },
    {
        "target": PY_TARGET,
        "label": "新增 _contrast_color 反色工具",
        "func": FUNC,
        "expect": 1,
        "old": """        def _lighten(hex_color: str, factor: float) -> str:
            \"\"\"把颜色向白色方向提亮；factor=0 保持原色，factor=1 变白。\"\"\"
            from matplotlib.colors import to_hex, to_rgb
            r, g, b = to_rgb(hex_color)
            f = max(0.0, min(1.0, float(factor)))
            return to_hex((r + (1 - r) * f, g + (1 - g) * f, b + (1 - b) * f))
""",
        "new": """        def _lighten(hex_color: str, factor: float) -> str:
            \"\"\"把颜色向白色方向提亮；factor=0 保持原色，factor=1 变白。\"\"\"
            from matplotlib.colors import to_hex, to_rgb
            r, g, b = to_rgb(hex_color)
            f = max(0.0, min(1.0, float(factor)))
            return to_hex((r + (1 - r) * f, g + (1 - g) * f, b + (1 - b) * f))

        def _contrast_color(hex_color: str) -> str:
            \"\"\"按底色明度返回反色文字色：深底用白字，浅底用深灰字。\"\"\"
            from matplotlib.colors import to_rgb
            r, g, b = to_rgb(hex_color)
            return "#333333" if 0.299 * r + 0.587 * g + 0.114 * b >= 0.5 else "#FFFFFF"
""",
    },
    {
        "target": PY_TARGET,
        "label": "相邻堆叠层色差加强",
        "func": FUNC,
        "expect": 1,
        "old": """        # 颜色渐变：状态自下而上由淡到鲜艳（准确淡，越往上的偏移/遮掩越鲜艳）
        if color_gradient:
""",
        "new": """        # 模糊/遮掩/未定义 常以窄条并排：改为深红—浅紫—深棕交替明暗，相邻层色差更明显
        base_colors[3:6] = ["#C0392B", "#B39DDB", "#5D4037"]
        # 颜色渐变：状态自下而上由淡到鲜艳（准确淡，越往上的偏移/遮掩越鲜艳）
        if color_gradient:
""",
    },
    {
        "target": PY_TARGET,
        "label": "3D 堆叠柱接入柱宽/边界配置",
        "func": FUNC,
        "expect": 1,
        "old": """                    for key, label in status_keys:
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
        "new": """                    for key, label in status_keys:
                        values = np.array([algo_stats[a][key] for a in chart_algos])
                        ax.bar3d(
                            xpos, np.zeros(len(chart_algos)), bottoms,
                            bar_width, bar_width, values,
                            color=colors[label], shade=True, alpha=0.95,
                            edgecolor=bar_edge_color,
                            linewidth=bar_edge_width,
                        )
                        bottoms += values
""",
    },
    {
        "target": PY_TARGET,
        "label": "2D 堆叠柱接入柱宽/边界/间隔配置",
        "func": FUNC,
        "expect": 1,
        "old": """                bottoms = np.zeros(len(chart_algos))
                for key, label in status_keys:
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
        "new": """                bottoms = np.zeros(len(chart_algos))
                boundaries = []
                for key, label in status_keys:
                    values = np.array([algo_stats[a][key] for a in chart_algos])
                    ax.bar(
                        chart_algos, values, bottom=bottoms, label=label,
                        color=colors[label], width=bar_width,
                        edgecolor=bar_edge_color, linewidth=bar_edge_width,
                    )
                    bottoms += values
                    boundaries.append(bottoms.copy())
                # 堆叠层之间留缝（bar_gap>0 时生效，仅 2D）
                if bar_gap > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors="white", linewidth=bar_gap, zorder=3,
                            )
""",
    },
    {
        "target": PY_TARGET,
        "label": "饼图标签梯度螺旋排布 + 反色百分比",
        "func": FUNC,
        "expect": 1,
        "old": """            patches, texts, autotexts = ax2.pie(
                [v for _, v, _ in pie_items],
                labels=[l for l, _, _ in pie_items],
                colors=[c for _, _, c in pie_items],
                autopct="%1.1f%%",
                startangle=90,
                counterclock=False,
                shadow=pie_3d,
                explode=explode,
                pctdistance=0.82 if pie_3d else 0.62,
                labeldistance=1.12,
                wedgeprops=dict(width=wedge_width, edgecolor="white", linewidth=1.4),
                textprops=dict(fontsize=pie_labels_fontsize),
            )
            # 逐标签设置颜色（按状态染色：准确、不准确等各用扇区颜色）与字号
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
        "new": """            wedges, _ = ax2.pie(
                [v for _, v, _ in pie_items],
                colors=[c for _, _, c in pie_items],
                startangle=90,
                counterclock=False,
                shadow=pie_3d,
                explode=explode,
                wedgeprops=dict(width=wedge_width, edgecolor="white", linewidth=1.4),
            )
            # 文字手动排布：窄扇区密集时按“梯度螺旋”逐级外推半径，避免相互遮盖
            total_sum = sum(v for _, v, _ in pie_items) or 1
            inner_base, inner_step = (0.80, 0.12) if pie_3d else (0.58, 0.12)
            outer_base, outer_step = 1.04, 0.10
            dense_deg = 16.0
            inner_min_deg = 18.0
            rank = 0
            prev_theta = None
            if wedges:
                prev_theta = np.deg2rad((wedges[-1].theta1 + wedges[-1].theta2) / 2.0)
            for (label, value, color), wedge in zip(pie_items, wedges):
                theta = np.deg2rad((wedge.theta1 + wedge.theta2) / 2.0)
                if prev_theta is not None:
                    delta = abs(((theta - prev_theta + np.pi) % (2 * np.pi)) - np.pi)
                    rank = rank + 1 if np.rad2deg(delta) < dense_deg else 0
                prev_theta = theta
                cos_t, sin_t = float(np.cos(theta)), float(np.sin(theta))
                pct_text = f"{value / total_sum * 100:.1f}%"
                # 扇区够宽才在内部标百分比：按底色反色（深底白字、浅底深字）
                if abs(wedge.theta2 - wedge.theta1) >= inner_min_deg:
                    inner_r = inner_base + inner_step * rank
                    ax2.text(
                        cos_t * inner_r, sin_t * inner_r, pct_text,
                        ha="center", va="center",
                        fontsize=max(9, pie_labels_fontsize - 2),
                        color="#5F5F5F" if label == "准确" else _contrast_color(color),
                        weight="normal" if label == "准确" else "bold",
                    )
                    outer_text = label
                else:
                    # 窄扇区放不下内部文字，百分比并入外部名称，避免压到相邻扇区
                    outer_text = f"{label} {pct_text}"
                # 外部状态名：与百分比共用同一螺旋，同步错级
                outer_r = outer_base + outer_step * rank
                ax2.text(
                    cos_t * outer_r, sin_t * outer_r, outer_text,
                    ha="left" if cos_t >= 0 else "right", va="center",
                    fontsize=pie_labels_fontsize,
                    color=pie_label_colors[label] if pie_labels_colored else "#333333",
                )
""",
    },
]

for _name in CONFIG_TARGETS:
    PATCHES.append(
        {
            "target": _name,
            "label": f"{_name} 新增柱宽/间隔/边界配置",
            "func": None,
            "expect": 1,
            "old": """  # 三维化显示效果：堆叠柱 3D / 饼图伪 3D
  bar_3d: false
  pie_3d: false
""",
            "new": """  # 三维化显示效果：堆叠柱 3D / 饼图伪 3D
  bar_3d: false
  pie_3d: false
  # 堆叠柱宽度（0~1，1=相邻柱贴合）
  bar_width: 0.6
  # 堆叠层之间的间隔（背景色缝宽，单位 pt；0 或删除该行 = 不留缝，仅 2D 生效）
  bar_gap: 0
  # 柱子边界线粗细（pt）与颜色（颜色可用名称 white/gray/black，或十六进制但不带 #，如 333333）
  bar_edge_width: 0.8
  bar_edge_color: white
""",
        }
    )


def target_path(project_root: Path, target: str) -> Path:
    pkg = project_root / "model" / "Offline_Package_Organization-tag-0.0.12+python"
    if target == PY_TARGET:
        return pkg / "interactive_mode.py"
    return pkg / target


def main() -> int:
    ap = argparse.ArgumentParser(description="饼图螺旋标签 + 柱状图边界/间隔配置")
    ap.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = ap.parse_args()

    grouped: dict[str, list[dict]] = {}
    for p in PATCHES:
        grouped.setdefault(p["target"], []).append(p)

    applied = skipped = errors = 0
    pending: list[tuple[Path, str, bool, bool]] = []
    for target, items in grouped.items():
        path = target_path(ROOT, target)
        if not path.is_file():
            print(f"[ERROR] 目标文件不存在: {path}")
            errors += len(items)
            continue
        text, has_bom, has_crlf = read_raw(path)
        changed = False
        for p in items:
            new_text, status = replace_once(text, p["old"], p["new"], p["expect"], p.get("func"))
            if status == "ok":
                text = new_text
                changed = True
                print(f"[OK]    {p['label']}")
                applied += 1
            elif status == "already":
                print(f"[SKIP]  {p['label']}（已应用）")
                skipped += 1
            else:
                print(f"[ERROR] {p['label']}（{status}）")
                errors += 1
        if changed:
            pending.append((path, text, has_bom, has_crlf))

    if errors:
        print(f"[ERROR] {errors} 个补丁失败，未写入")
        return 1
    if applied == 0:
        print("[NOOP] 无变更")
        return 0
    if args.dry_run:
        print("[DRY] 全部匹配通过，未写入")
        return 0

    for path, text, has_bom, has_crlf in pending:
        backup(path)
        write_raw(path, text, has_bom, has_crlf)
        print(f"[WRITE] {path}")
    print(f"[BACKUP] {BACKUP_DIR}")
    print("[DONE] 已写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
