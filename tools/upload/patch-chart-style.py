#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-chart-style.py —— 清单.xlsx「算法统计」图表第三轮调整

1) 柱子边界线默认黑色；默认同时绘制不同颜色之间的内部隔断线（bar_inner_edge）。
2) checklist_chart.status_colors 可指定 6 个状态颜色（堆叠直方图与饼图共用），
   不再硬编码；支持部分覆盖，未写的状态沿用内置配色。
3) 堆叠直方图新增面板背景（类 seaborn：浅灰底 + 白色网格），可配置开关与底色、
   网格色；2D/3D 都生效。

沿用 patch.py 的读取/备份/幂等匹配工具，可重复运行。
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from patch import BACKUP_DIR, ROOT, backup, read_raw, replace_once, write_raw

PY_TARGET = "py"
FUNC = "_write_algorithm_stats_sheet"
CONFIG_TARGETS = ["config-1.yaml", "config-2.yaml", "config-3.yaml"]

PATCHES: list[dict] = [
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart docstring 补充新键",
        "func": "load_checklist_chart",
        "expect": 1,
        # 后续补丁会改写这段 docstring，重跑时用标记判已应用
        "applied_if": "bar_background / bar_background_color",
        "old": """    bar_width / bar_gap / bar_edge_width / bar_edge_color；
""",
        "new": """    bar_width / bar_gap / bar_edge_width / bar_edge_color / bar_inner_edge /
    bar_background / bar_background_color / bar_grid_color / status_colors；
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 默认值：黑边 / 内部隔断 / 面板背景 / 状态色",
        "func": "load_checklist_chart",
        "expect": 1,
        "applied_if": '"status_colors": (),',
        "old": """        "bar_edge_width": 0.8,
        "bar_edge_color": "white",
    }
""",
        "new": """        "bar_edge_width": 0.8,
        "bar_edge_color": "black",
        "bar_inner_edge": True,
        "bar_background": "panel",
        "bar_background_color": "#EAEAF2",
        "bar_grid_color": "#FFFFFF",
        "status_colors": (),
    }
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 注释剥离改为引号感知（允许 #RRGGBB）",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    inside = False
    parsed: dict[str, str] = {}
    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
""",
        "new": """    inside = False
    parsed: dict[str, str] = {}

    def _strip_comment(raw: str) -> str:
        \"\"\"去掉行内注释；引号内的 “#”（如十六进制颜色）保留。\"\"\"
        quote = ""
        for idx, ch in enumerate(raw):
            if ch in ("'", '"'):
                if not quote:
                    quote = ch
                elif quote == ch:
                    quote = ""
            elif ch == "#" and not quote:
                return raw[:idx]
        return raw

    for raw_line in config_path.read_text(encoding="utf-8-sig").splitlines():
        line = _strip_comment(raw_line).rstrip()
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 布尔键加入 bar_inner_edge",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    for key in ("show_labels", "show_title", "color_gradient", "legend_sort_by_count", "bar_3d", "pie_3d"):
""",
        "new": """    for key in (
        "show_labels", "show_title", "color_gradient", "legend_sort_by_count",
        "bar_3d", "pie_3d", "bar_inner_edge",
    ):
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 解析背景与状态色",
        "func": "load_checklist_chart",
        "expect": 1,
        "applied_if": 'if parsed.get("status_colors"):',
        "old": """        result["bar_edge_color"] = color
    return result
""",
        "new": """        result["bar_edge_color"] = color
    if parsed.get("bar_background"):
        value = str(parsed["bar_background"]).strip().lower()
        result["bar_background"] = value if value in ("none", "panel") else "panel"
    for key in ("bar_background_color", "bar_grid_color"):
        if parsed.get(key):
            value = str(parsed[key]).strip().strip('"').strip("'")
            if re.fullmatch(r"[0-9A-Fa-f]{6}", value):
                value = "#" + value
            result[key] = value
    if parsed.get("status_colors"):
        # 支持 ["#111111", "#222222"] / 111111,222222 / 颜色名混写
        raw = str(parsed["status_colors"]).strip().strip("[]")
        colors: list[str] = []
        for item in re.split(r"[,;]", raw):
            text = strip_yaml_scalar(item)
            if not text:
                continue
            colors.append("#" + text if re.fullmatch(r"[0-9A-Fa-f]{6}", text) else text)
        if colors:
            result["status_colors"] = tuple(colors)
    return result
""",
    },
    {
        "target": PY_TARGET,
        "label": "读取背景/内部隔断配置",
        "func": FUNC,
        "expect": 1,
        "old": """        bar_edge_color = str(chart_cfg.get("bar_edge_color", "white"))
        try:
            matplotlib.colors.to_rgba(bar_edge_color)
        except (ValueError, TypeError):
            # 颜色写错时不至于让两张图一起失败，回退白边
            bar_edge_color = "white"
""",
        "new": """        bar_edge_color = str(chart_cfg.get("bar_edge_color", "black")).strip()
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_edge_color):
            bar_edge_color = "#" + bar_edge_color
        try:
            matplotlib.colors.to_rgba(bar_edge_color)
        except (ValueError, TypeError):
            # 颜色写错时不至于让两张图一起失败，回退黑边
            bar_edge_color = "black"
        bar_inner_edge = bool(chart_cfg.get("bar_inner_edge", True))
        bar_background = str(chart_cfg.get("bar_background", "panel")).strip().lower()
        if bar_background not in ("none", "panel"):
            bar_background = "panel"
        bar_bg_color = str(chart_cfg.get("bar_background_color", "#EAEAF2")).strip() or "#EAEAF2"
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_bg_color):
            bar_bg_color = "#" + bar_bg_color
        bar_grid_color = str(chart_cfg.get("bar_grid_color", "#FFFFFF")).strip() or "#FFFFFF"
        if re.fullmatch(r"[0-9A-Fa-f]{6}", bar_grid_color):
            bar_grid_color = "#" + bar_grid_color
        try:
            matplotlib.colors.to_rgba(bar_bg_color)
        except (ValueError, TypeError):
            bar_bg_color = "#EAEAF2"
        try:
            matplotlib.colors.to_rgba(bar_grid_color)
        except (ValueError, TypeError):
            bar_grid_color = "#FFFFFF"
""",
    },
    {
        "target": PY_TARGET,
        "label": "新增 _readable 文字压暗工具",
        "func": FUNC,
        "expect": 1,
        "old": """        def _contrast_color(hex_color: str) -> str:
            \"\"\"按底色明度返回反色文字色：深底用白字，浅底用深灰字。\"\"\"
            from matplotlib.colors import to_rgb
            r, g, b = to_rgb(hex_color)
            return "#333333" if 0.299 * r + 0.587 * g + 0.114 * b >= 0.5 else "#FFFFFF"
""",
        "new": """        def _contrast_color(hex_color: str) -> str:
            \"\"\"按底色明度返回反色文字色：深底用白字，浅底用深灰字。\"\"\"
            from matplotlib.colors import to_rgb
            r, g, b = to_rgb(hex_color)
            return "#333333" if 0.299 * r + 0.587 * g + 0.114 * b >= 0.5 else "#FFFFFF"

        def _readable(hex_color: str, target: float = 0.45) -> str:
            \"\"\"把颜色压到可读明度，用于饼图旁的状态名（浅色也不至于看不见）。\"\"\"
            from matplotlib.colors import hsv_to_rgb, rgb_to_hsv, to_hex, to_rgb
            r, g, b = to_rgb(hex_color)
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            hue, sat, val = rgb_to_hsv((r, g, b))
            if lum > target:
                val = max(0.05, val * target / max(lum, 1e-6))
            # 浅色压暗后容易变成灰块，饱和度过低时补一点，保留状态色相
            return to_hex(hsv_to_rgb((hue, max(sat, 0.30), val)))
""",
    },
    {
        "target": PY_TARGET,
        "label": "状态配色支持配置覆盖",
        "func": FUNC,
        "expect": 1,
        "old": """        # deep 基色（seaborn 优先，缺失时用等价的 deep 十六进制色）
""",
        "new": """        # 状态配色：checklist_chart.status_colors 按序覆盖（准确/不准确/偏移/模糊/遮掩/未定义），
        # 未配置的状态沿用内置配色，部分覆盖、非法颜色都不会影响出图
        overrides: dict[int, str] = {}
        for idx, raw in enumerate(chart_cfg.get("status_colors") or ()):
            if idx >= len(status_keys):
                break
            item = str(raw).strip()
            candidate = "#" + item if re.fullmatch(r"[0-9A-Fa-f]{6}", item) else item
            try:
                matplotlib.colors.to_rgba(candidate)
            except (ValueError, TypeError):
                logging.warning("checklist_chart.status_colors 第 %d 项颜色非法，已忽略: %s", idx + 1, item)
                continue
            overrides[idx] = candidate

        # deep 基色（seaborn 优先，缺失时用等价的 deep 十六进制色）
""",
    },
    {
        "target": PY_TARGET,
        "label": "显式配色覆盖渐变结果",
        "func": FUNC,
        "expect": 1,
        "old": """        palette[0] = _lighten(base_colors[0], 0.80)
        colors = dict(zip([label for _, label in status_keys], palette))
        # 饼图直接在扇区旁标注文字，浅色不可读：正常状态用同色系中等深浅的文字色
        pie_label_colors = dict(colors)
        pie_label_colors["准确"] = _lighten(base_colors[0], 0.10)
""",
        "new": """        palette[0] = _lighten(base_colors[0], 0.80)
        # 配置显式指定的颜色按原样生效（在渐变与弱化之后覆盖，所见即配置）
        for idx, color in overrides.items():
            palette[idx] = color
        colors = dict(zip([label for _, label in status_keys], palette))
        # 饼图直接在扇区旁标注文字，浅色不可读：所有状态名统一压到可读明度
        pie_label_colors = {label: _readable(c) for label, c in colors.items()}
""",
    },
    {
        "target": PY_TARGET,
        "label": "图例色块跟随边界色",
        "func": FUNC,
        "expect": 1,
        "old": """            return [
                Patch(facecolor=c, edgecolor="white", label=l)
                for l, c in entries
            ]
""",
        "new": """            return [
                Patch(
                    facecolor=c, edgecolor=bar_edge_color,
                    linewidth=max(0.4, bar_edge_width * 0.5), label=l,
                )
                for l, c in entries
            ]
""",
    },
    {
        "target": PY_TARGET,
        "label": "3D 面板背景",
        "func": FUNC,
        "expect": 1,
        "old": """                    ax = fig.add_subplot(111, projection="3d")
                    xpos = np.arange(len(chart_algos))
""",
        "new": """                    ax = fig.add_subplot(111, projection="3d")
                    if bar_background == "panel":
                        # 3D 面板沿用浅灰底色，与 2D 的 panel 背景保持一致
                        ax.set_facecolor(bar_bg_color)
                        for _axis in (ax.xaxis, ax.yaxis, ax.zaxis):
                            _axis.set_pane_color(matplotlib.colors.to_rgba(bar_bg_color))
                            _axis.pane.set_edgecolor(bar_grid_color)
                    xpos = np.arange(len(chart_algos))
""",
    },
    {
        "target": PY_TARGET,
        "label": "2D 堆叠柱改为无描边（边界单独画）",
        "func": FUNC,
        "expect": 1,
        "old": """                    ax.bar(
                        chart_algos, values, bottom=bottoms, label=label,
                        color=colors[label], width=bar_width,
                        edgecolor=bar_edge_color, linewidth=bar_edge_width,
                    )
""",
        "new": """                    ax.bar(
                        chart_algos, values, bottom=bottoms, label=label,
                        color=colors[label], width=bar_width,
                        edgecolor="none", linewidth=0.0,
                    )
""",
    },
    {
        "target": PY_TARGET,
        "label": "2D 堆叠柱：外边界矩形 + 留缝 + 内部隔断线",
        "func": FUNC,
        "expect": 1,
        "old": """                # 堆叠层之间留缝（bar_gap>0 时生效，仅 2D）
                if bar_gap > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors="white", linewidth=bar_gap, zorder=3,
                            )
""",
        "new": """                # 柱子外边界：整根柱一个矩形描边，线宽不随堆叠层数叠加
                if boundaries and bar_edge_width > 0:
                    from matplotlib.patches import Rectangle
                    for xi, total in enumerate(boundaries[-1]):
                        if total <= 0:
                            continue
                        ax.add_patch(Rectangle(
                            (xi - bar_width / 2, 0), bar_width, total,
                            fill=False, edgecolor=bar_edge_color,
                            linewidth=bar_edge_width, zorder=5,
                        ))
                # 堆叠层之间留缝（bar_gap>0 时生效，仅 2D；缝用背景色，与背景融为一体）
                if bar_gap > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors=bar_bg_color if bar_background == "panel" else "white",
                                linewidth=bar_gap, zorder=3,
                            )
                # 不同颜色之间的内部隔断：与外边界同色同宽（bar_inner_edge=false 可关闭，留缝时以缝代替）
                elif bar_inner_edge and bar_edge_width > 0:
                    for xi in range(len(chart_algos)):
                        for edge in boundaries[:-1]:
                            ax.hlines(
                                edge[xi], xi - bar_width / 2, xi + bar_width / 2,
                                colors=bar_edge_color, linewidth=bar_edge_width, zorder=5,
                            )
""",
    },
    {
        "target": PY_TARGET,
        "label": "2D 背景面板与网格",
        "func": FUNC,
        "expect": 1,
        "old": """                ax.grid(axis="y", linestyle="--", alpha=0.5)
                plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
""",
        "new": """                # 背景：panel=浅灰面板+白色网格（类 seaborn），none=纯白+虚线网格
                ax.set_axisbelow(True)
                if bar_background == "panel":
                    ax.set_facecolor(bar_bg_color)
                    ax.grid(True, axis="both", color=bar_grid_color, linewidth=1.1)
                    ax.tick_params(axis="both", length=0)
                    for spine in ax.spines.values():
                        spine.set_visible(False)
                else:
                    ax.grid(axis="y", linestyle="--", alpha=0.5)
                plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 默认值：饼图扇区边界",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """        "bar_grid_color": "#FFFFFF",
        "status_colors": (),
    }
""",
        "new": """        "bar_grid_color": "#FFFFFF",
        "status_colors": (),
        "pie_edge_color": "black",
        "pie_edge_width": 1.0,
    }
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart 解析饼图边界",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    for key in ("bar_width", "bar_gap", "bar_edge_width"):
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
""",
        "new": """    for key in ("bar_width", "bar_gap", "bar_edge_width", "pie_edge_width"):
        if key in parsed:
            try:
                result[key] = max(0.0, float(parsed[key]))
            except (TypeError, ValueError):
                pass
    # 边界色：6 位十六进制（333333）与带引号的 "#333333" 都支持；颜色名（含 none）原样保留
    for key in ("bar_edge_color", "pie_edge_color"):
        if parsed.get(key):
            color = str(parsed[key]).strip().strip('"').strip("'")
            if re.fullmatch(r"[0-9A-Fa-f]{6}", color):
                color = "#" + color
            result[key] = color
""",
    },
    {
        "target": PY_TARGET,
        "label": "load_checklist_chart docstring 补充饼图边界",
        "func": "load_checklist_chart",
        "expect": 1,
        "old": """    bar_background / bar_background_color / bar_grid_color / status_colors；
""",
        "new": """    bar_background / bar_background_color / bar_grid_color / status_colors /
    pie_edge_color / pie_edge_width；
""",
    },
    {
        "target": PY_TARGET,
        "label": "读取饼图扇区边界配置",
        "func": FUNC,
        "expect": 1,
        "old": """        try:
            matplotlib.colors.to_rgba(bar_grid_color)
        except (ValueError, TypeError):
            bar_grid_color = "#FFFFFF"
""",
        "new": """        try:
            matplotlib.colors.to_rgba(bar_grid_color)
        except (ValueError, TypeError):
            bar_grid_color = "#FFFFFF"
        pie_edge_color = str(chart_cfg.get("pie_edge_color", "black")).strip()
        if re.fullmatch(r"[0-9A-Fa-f]{6}", pie_edge_color):
            pie_edge_color = "#" + pie_edge_color
        try:
            matplotlib.colors.to_rgba(pie_edge_color)
        except (ValueError, TypeError):
            pie_edge_color = "black"
        pie_edge_width = float(chart_cfg.get("pie_edge_width", 1.0))
""",
    },
    {
        "target": PY_TARGET,
        "label": "饼图楔形边界接入配置",
        "func": FUNC,
        "expect": 1,
        "old": """                wedgeprops=dict(width=wedge_width, edgecolor="white", linewidth=1.4),
""",
        "new": """                wedgeprops=dict(width=wedge_width, edgecolor=pie_edge_color, linewidth=pie_edge_width),
""",
    },
]


CONFIG_OLD = """  # 柱子边界线粗细（pt）与颜色（颜色可用名称 white/gray/black，或十六进制但不带 #，如 333333）
  bar_edge_width: 0.8
  bar_edge_color: {edge}
"""

CONFIG_NEW = """  # 柱子边界线粗细（pt）与颜色：默认黑色细边，可用颜色名或 6 位十六进制（带不带 # 均可）
  bar_edge_width: 0.8
  bar_edge_color: black
  # 不同颜色之间的内部隔断线（与边界同色同宽一起画；bar_gap>0 时以留缝代替，避免双线）
  bar_inner_edge: true
  # 堆叠柱背景：panel=浅灰面板+白色网格（类 seaborn），none=纯白+虚线网格
  bar_background: panel
  bar_background_color: "#EAEAF2"
  bar_grid_color: "#FFFFFF"
  # 各状态颜色（堆叠直方图与饼图共用），顺序固定：准确/不准确/偏移/模糊/遮掩/未定义
  # 可只写前几项，未写的状态沿用内置配色；写全后 color_gradient 不再生效（所见即配置）
  status_colors: ["#DBE3EF", "#E2966B", "#67B178", "#C5473A", "#B6A1DC", "#5D4037"]
"""

CONFIG_PIE_OLD = """  # 饼图标签是否按状态染色（准确/不准确等各用扇区颜色）
  pie_labels_colored: true
"""

CONFIG_PIE_NEW = """  # 饼图标签是否按状态染色（准确/不准确等各用扇区颜色）
  pie_labels_colored: true
  # 饼图扇区边界：颜色与粗细（默认黑色，与堆叠柱边界统一；颜色写 none = 不描边）
  pie_edge_color: black
  pie_edge_width: 1.0
"""


def target_path(project_root: Path, target: str) -> Path:
    pkg = project_root / "model" / "Offline_Package_Organization-tag-0.0.12+python"
    if target == PY_TARGET:
        return pkg / "interactive_mode.py"
    return pkg / target


def build_config_patches(path: Path, name: str) -> list[dict]:
    """按文件当前值构造锚点，保证 config-1（已改黑边）也能命中。"""
    text, _, _ = read_raw(path)
    match = re.search(r"^\s*bar_edge_color\s*:\s*(\S+)\s*$", text, re.MULTILINE)
    edge = match.group(1) if match else "white"
    return [
        {
            "target": name,
            "label": f"{name} 黑边 / 内部隔断 / 背景 / 状态色",
            "func": None,
            "expect": 1,
            "old": CONFIG_OLD.format(edge=edge),
            "new": CONFIG_NEW,
        },
        {
            "target": name,
            "label": f"{name} 饼图扇区边界 pie_edge_color/pie_edge_width",
            "func": None,
            "expect": 1,
            "old": CONFIG_PIE_OLD,
            "new": CONFIG_PIE_NEW,
        },
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="柱状图黑色边界 + 状态色配置 + 面板背景")
    ap.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = ap.parse_args()

    patches = list(PATCHES)
    for name in CONFIG_TARGETS:
        path = target_path(ROOT, name)
        if not path.is_file():
            continue
        patches.extend(build_config_patches(path, name))

    grouped: dict[str, list[dict]] = {}
    for p in patches:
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
            elif status == "not_found" and p.get("applied_if") and p["applied_if"] in text:
                # 补丁链：后序补丁改写了前序补丁的产物，用标记判定已应用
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
