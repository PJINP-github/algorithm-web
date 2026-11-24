#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-overlay-calib-conflict.py

修 overlay 包「标注页看不到黄色小识别框」的问题。

根因：config 里 `Draw_a_calibration_box_in_OpenCV: true`（config-1/2.yaml 都是 true）
让 `drawCalibByDefault=true`，进页面默认就是标定模式，主图走 `/api/calib_image/`，
而 overlay 图被跳过 —— 画面上只剩平台红框 + 蓝标定线，没有黄色小框。

改动（仅对含 detail_*.zip 的包生效）：
1. state 下发 `drawCalibByDefault` 时，overlay 包一律为 false（从三框图起步）
2. 标定模式不再抢主图：overlay 包任何模式都走 `/api/overlay_image/`
3. 该按钮在 overlay 包改为「隐藏识别框 / 显示识别框」，
   切到同一底图的无框版本（`?plain=1`），不再切 calib_image
4. 后端 `render_overlay(..., plain=True)` 支持无框图，缓存键加 `|plain`
5. 主图 src 拼时间戳兼容已带 query 的地址

用法：
    python patch-overlay-calib-conflict.py --dry-run
    python patch-overlay-calib-conflict.py
"""
from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    cur = start.resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / "Cargo.toml").is_file() and (candidate / "model").is_dir():
            return candidate
    raise RuntimeError(f"未找到项目根: {start}")


ROOT = find_root(Path(__file__).resolve().parent)
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"

PATCHES = [
    {
        "label": "state: overlay 包不默认标定模式",
        "expect": 1,
        "skip_if": '"drawCalibByDefault": self.draw_calib_by_default and self.detail_zip is None,',
        "old": '                "drawCalibByDefault": self.draw_calib_by_default,\n',
        "new": (
            "                # patch-overlay-calib-conflict: overlay 包一律从「原图+三框」起步，\n"
            "                # 否则 config 的 Draw_a_calibration_box_in_OpenCV=true 会让主图走\n"
            "                # calib_image，画面上只剩平台红框 + 蓝标定，看不到小识别框。\n"
            '                "drawCalibByDefault": self.draw_calib_by_default and self.detail_zip is None,\n'
        ),
    },
    {
        "label": "app 增加 overlayPlain 状态",
        "expect": 1,
        "skip_if": "overlayPlain: false,",
        "old": "      overlayEnabled: false,\n      overlayReady: true,\n",
        "new": (
            "      overlayEnabled: false,\n"
            "      overlayReady: true,\n"
            "      // patch-overlay-calib-conflict: 「隐藏识别框」开关（true=取无框图）\n"
            "      overlayPlain: false,\n"
        ),
    },
    {
        "label": "render: overlay 包标定模式不再抢主图",
        "expect": 1,
        "skip_if": "const overlayOn = app.overlayEnabled === true && app.overlayReady === true;",
        "old": (
            '      const btn = $("toggleCalibButton");\n'
            '      if (btn && !btn.hidden && btn.dataset.mode === "calib") {\n'
            "         baseSrc = `/api/calib_image/${encodeURIComponent(category.algoType)}"
            "/${encodeURIComponent(item.imageName)}`;\n"
            "      }\n"
        ),
        "new": (
            '      const btn = $("toggleCalibButton");\n'
            "      // === patch-overlay-calib-conflict ===\n"
            "      // overlay 包：三框图本身已含蓝虚线标定框，所以「标定模式」也走 overlay，\n"
            "      // 否则 config 的 Draw_a_calibration_box_in_OpenCV=true 会让黄框整页消失。\n"
            "      const overlayUrl = `/api/overlay_image/${encodeURIComponent(category.algoType)}/"
            "${encodeURIComponent(item.imageName)}`;\n"
            "      const overlayOn = app.overlayEnabled === true && app.overlayReady === true;\n"
            '      if (!overlayOn && btn && !btn.hidden && btn.dataset.mode === "calib") {\n'
            "         baseSrc = `/api/calib_image/${encodeURIComponent(category.algoType)}"
            "/${encodeURIComponent(item.imageName)}`;\n"
            "      }\n"
            "      // === /patch-overlay-calib-conflict ===\n"
        ),
    },
    {
        "label": "render: overlay 分支支持 plain 无框版",
        "expect": 1,
        "skip_if": "baseSrc = app.overlayPlain === true ? `${overlayUrl}?plain=1` : overlayUrl;",
        "old": (
            "      // === patch-annotation-overlay ===\n"
            "      // 含 detail_*.zip 的包：默认主图改用服务端预渲染的三框图（小框/大框/标定框）。\n"
            "      // 用户显式切到「绘制标定框」时仍以标定图优先。\n"
            "      if (app.overlayEnabled && app.overlayReady && (!btn || btn.hidden || btn.dataset.mode !== \"calib\")) {\n"
            "         baseSrc = `/api/overlay_image/${encodeURIComponent(category.algoType)}"
            "/${encodeURIComponent(item.imageName)}`;\n"
            "      }\n"
            "      // === patch-annotation-overlay ===\n"
        ),
        "new": (
            "      // === patch-annotation-overlay ===\n"
            "      // 含 detail_*.zip 的包：主图恒为服务端预渲染的三框图（小框/大框/标定框）。\n"
            "      // patch-overlay-calib-conflict: 标定模式不再抢走主图；overlayPlain 为 true\n"
            "      // 时（按钮「隐藏识别框」）取同一底图的无框版本。\n"
            "      if (overlayOn) {\n"
            "         baseSrc = app.overlayPlain === true ? `${overlayUrl}?plain=1` : overlayUrl;\n"
            "      }\n"
            "      // === /patch-annotation-overlay ===\n"
        ),
    },
    {
        "label": "render: 时间戳拼接兼容 query",
        "expect": 1,
        "skip_if": 'baseSrc.indexOf("?") >= 0 ? "&" : "?"',
        "old": (
            "      if (image.dataset.baseSrc !== baseSrc) {\n"
            "         image.dataset.baseSrc = baseSrc;\n"
            "         image.src = `${baseSrc}?t=${Date.now()}`;\n"
            "      }\n"
        ),
        "new": (
            "      // patch-overlay-calib-conflict: baseSrc 可能带 ?plain=1，时间戳要兼容 query。\n"
            "      if (image.dataset.baseSrc !== baseSrc) {\n"
            "         image.dataset.baseSrc = baseSrc;\n"
            '         image.src = `${baseSrc}${baseSrc.indexOf("?") >= 0 ? "&" : "?"}t=${Date.now()}`;\n'
            "      }\n"
        ),
    },
    {
        "label": "按钮：overlay 包始终可见",
        "expect": 1,
        "skip_if": "(item.has_calib || app.drawCalibByDefault || overlayBtn)",
        "old": "      if (btn && rawAvailable && (item.has_calib || app.drawCalibByDefault)) {\n",
        "new": (
            "      const overlayBtn = app.overlayEnabled === true && app.overlayReady === true;\n"
            "      if (btn && rawAvailable && (item.has_calib || app.drawCalibByDefault || overlayBtn)) {\n"
        ),
    },
    {
        "label": "按钮：overlay 包改为识别框开关",
        "expect": 1,
        "skip_if": 'btn.dataset.mode = "overlay";',
        "old": (
            "        if (btn.dataset.vk !== vk) {\n"
            "          btn.dataset.vk = vk;\n"
            '          btn.dataset.mode = app.drawCalibByDefault ? "calib" : "raw";\n'
            '          btn.textContent = app.drawCalibByDefault ? "恢复原图" : "绘制标定框";\n'
            "        }\n"
        ),
        "new": (
            "        if (btn.dataset.vk !== vk) {\n"
            "          btn.dataset.vk = vk;\n"
            "          // patch-overlay-calib-conflict: overlay 包里三框图已含标定框，\n"
            "          // 这个按钮降级为「识别框开关」，不再切 calib_image。\n"
            "          if (app.overlayEnabled === true && app.overlayReady === true) {\n"
            '            btn.dataset.mode = "overlay";\n'
            '            btn.textContent = app.overlayPlain === true ? "显示识别框" : "隐藏识别框";\n'
            "          } else {\n"
            '            btn.dataset.mode = app.drawCalibByDefault ? "calib" : "raw";\n'
            '            btn.textContent = app.drawCalibByDefault ? "恢复原图" : "绘制标定框";\n'
            "          }\n"
            "        }\n"
        ),
    },
    {
        "label": "按钮点击：overlay 分支切 plain 图",
        "expect": 1,
        "skip_if": 'if (btn.dataset.mode === "overlay") {',
        "old": (
            "      // 始终按原始字段拼接，避免从 image.src 里反解中文名导致二次编码。\n"
            '      const nextBase = btn.dataset.mode === "raw"\n'
        ),
        "new": (
            "      // === patch-overlay-calib-conflict ===\n"
            "      // overlay 包：按钮在「三框图 ↔ 同底图无框图」之间切，不碰 calib_image。\n"
            '      if (btn.dataset.mode === "overlay") {\n'
            "        app.overlayPlain = app.overlayPlain !== true;\n"
            '        btn.textContent = app.overlayPlain ? "显示识别框" : "隐藏识别框";\n'
            "        const base = `/api/overlay_image/${encodeURIComponent(category.algoType)}/"
            "${encodeURIComponent(item.imageName)}`;\n"
            "        const next = app.overlayPlain ? `${base}?plain=1` : base;\n"
            "        image.dataset.baseSrc = next;\n"
            '        image.src = `${next}${next.indexOf("?") >= 0 ? "&" : "?"}t=${Date.now()}`;\n'
            "        return;\n"
            "      }\n"
            "      // === /patch-overlay-calib-conflict ===\n"
            "      // 始终按原始字段拼接，避免从 image.src 里反解中文名导致二次编码。\n"
            '      const nextBase = btn.dataset.mode === "raw"\n'
        ),
    },
    {
        "label": "后端 render_overlay 支持 plain",
        "expect": 1,
        "skip_if": "def render_overlay(self, algo_type: str, image_name: str, plain: bool = False)",
        "old": (
            "    def render_overlay(self, algo_type: str, image_name: str) -> bytes | None:\n"
            '        """返回带三框的图片字节；命中缓存直接返回。"""\n'
            '        key = f"{algo_type}/{image_name}"\n'
            "        with self.overlay_lock:\n"
            "            cached = self.overlay_cache.get(key)\n"
            "        if cached is not None:\n"
            "            return cached\n"
            "\n"
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        base: Path | None = None\n"
            "        if record is not None and self.detail_root is not None:\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            candidate = self.image_tree / algo_type / image_name\n"
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        payload = render_overlay_image(base, record, algo_type)\n"
        ),
        "new": (
            "    def render_overlay(self, algo_type: str, image_name: str, plain: bool = False) -> bytes | None:\n"
            '        """返回带三框的图片字节；plain=True 返回同一底图但不画框。"""\n'
            '        key = f"{algo_type}/{image_name}" + ("|plain" if plain else "")\n'
            "        with self.overlay_lock:\n"
            "            cached = self.overlay_cache.get(key)\n"
            "        if cached is not None:\n"
            "            return cached\n"
            "\n"
            "        record = self._lookup_detail_record(algo_type, image_name)\n"
            "        base: Path | None = None\n"
            "        # patch-overlay-calib-conflict: plain 也要用 orig_images 原图（无框版），\n"
            "        # 只有「查不到记录」时才退回平台渲染图，避免出现干净图无标注的退化。\n"
            "        if self.detail_root is not None and (plain or record is not None):\n"
            '            candidate = self.detail_root / "orig_images" / algo_type / image_name\n'
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            candidate = self.image_tree / algo_type / image_name\n"
            "            if candidate.is_file():\n"
            "                base = candidate\n"
            "        if base is None:\n"
            "            return None\n"
            "\n"
            "        payload = render_overlay_image(base, None if plain else record, algo_type)\n"
        ),
    },
    {
        "label": "后端 serve_overlay_image 解析 plain",
        "expect": 1,
        "skip_if": 'plain = str((query.get("plain") or ["0"])[0]).lower()',
        "old": "        payload = session.render_overlay(algo_type, image_name)\n",
        "new": (
            "        # patch-overlay-calib-conflict: ?plain=1 返回同一底图但不画框\n"
            "        plain = False\n"
            "        try:\n"
            "            from urllib.parse import parse_qs, urlparse\n"
            "\n"
            "            query = parse_qs(urlparse(self.path).query)\n"
            '            plain = str((query.get("plain") or ["0"])[0]).lower() in ("1", "true", "yes", "on")\n'
            "        except Exception:\n"
            "            plain = False\n"
            "        payload = session.render_overlay(algo_type, image_name, plain)\n"
        ),
    },
]


def read_raw(path: Path):
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), has_bom, has_crlf


def write_raw(path: Path, text: str, has_bom: bool, has_crlf: bool):
    if has_crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def backup(path: Path):
    if not path.is_file():
        return
    target = BACKUP_DIR / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)


def _line_offsets(text: str) -> list[int]:
    offsets = [0]
    for index, char in enumerate(text):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def find_matches(text: str, old: str) -> list[tuple[int, int]]:
    """行级宽松匹配（忽略行尾空白），返回字符区间。"""
    text_lines = text.split("\n")
    old_lines = old.rstrip("\n").split("\n")
    count = len(old_lines)
    if count == 0:
        return []
    norm_old = [line.rstrip() for line in old_lines]
    offsets = _line_offsets(text)
    results: list[tuple[int, int]] = []
    for index in range(len(text_lines) - count + 1):
        if [text_lines[index + k].rstrip() for k in range(count)] == norm_old:
            start = offsets[index]
            end = offsets[index + count] if index + count < len(offsets) else len(text)
            results.append((start, end))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="修复 overlay 与标定模式的冲突")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[FILE] {INTERACTIVE}")
    if not INTERACTIVE.is_file():
        print("[ERROR] 未找到 interactive_mode.py")
        return 1

    text, has_bom, has_crlf = read_raw(INTERACTIVE)
    applied = skipped = errors = 0
    for patch in PATCHES:
        label = patch["label"]
        skip_if = patch.get("skip_if")
        if skip_if and skip_if in text:
            print(f"[SKIP] {label}（已应用）")
            skipped += 1
            continue
        matches = find_matches(text, patch["old"])
        if len(matches) != patch["expect"]:
            print(f"[ERROR] {label}（匹配 {len(matches)} 处，期望 {patch['expect']}）")
            errors += 1
            continue
        for start, end in reversed(matches):
            text = text[:start] + patch["new"] + text[end:]
        print(f"[OK]   {label}")
        applied += 1

    if errors:
        print(f"[ERROR] {errors} 个补丁锚点不匹配，未写入")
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
