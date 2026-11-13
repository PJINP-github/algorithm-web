#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch-detail-iou.py
为离线包 M/H 审核页添加"标定框 vs 推理框 IoU"袖珍显示（只显示，不参与导出）。

按 PATCH_GUIDE.md：
- 幂等：目标已存在则 SKIP
- 每个 (label, old, new) 三元组，old 必须恰好命中 1 次
- 自动备份到 tools/upload/.backup-detail-iou-<时间戳>/
- 保留原文件 BOM 与 CRLF/LF 行尾
- 不修改 Document/VERSION，不跑 cargo

用法：
    python patch-detail-iou.py --dry-run
    python patch-detail-iou.py
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path


def find_root(start: Path) -> Path:
    current = start.resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "Cargo.toml").is_file() and (candidate / "model").is_dir():
            return candidate
    raise RuntimeError(f"未找到项目根（需含 Cargo.toml 和 model/）: {start}")


ROOT = find_root(Path(__file__).resolve().parent)
INTERACTIVE = ROOT / "model" / "Offline_Package_Organization-tag-0.0.12+python" / "interactive_mode.py"
AUTHORITY = ROOT / "model" / "authority.yaml"
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-detail-iou-{datetime.now():%Y%m%d-%H%M%S}"


def read_raw(path: Path) -> tuple[str, bool, bool]:
    """返回 (normalized_text, has_bom, has_crlf)。normalized_text 中行尾统一为 \\n。"""
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    normalized = text.replace("\r\n", "\n")
    return normalized, has_bom, has_crlf


def write_raw(path: Path, text: str, has_bom: bool, has_crlf: bool) -> None:
    if has_crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def backup(path: Path) -> None:
    if not path.is_file():
        return
    rel = path.relative_to(ROOT)
    target = BACKUP_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)


def apply_patches(path: Path, patches: list[tuple[str, str, str]], dry_run: bool) -> bool:
    if not path.is_file():
        raise FileNotFoundError(f"目标文件不存在: {path}")
    text, has_bom, has_crlf = read_raw(path)
    changed = False
    for label, old, new in patches:
        old_n = old.replace("\r\n", "\n")
        new_n = new.replace("\r\n", "\n")
        if new_n in text:
            print(f"[SKIP] {path.name} :: {label}（目标已存在）")
            continue
        count = text.count(old_n)
        if count != 1:
            raise RuntimeError(
                f"{path}: 未匹配或重复匹配 [{label}]，命中 {count} 次（应为 1 次）。"
                f"请核对 old 字符串是否与当前文件一致（缩进/空格/行尾）。"
            )
        text = text.replace(old_n, new_n, 1)
        changed = True
        print(f"[OK]   {path.name} :: {label}")
    if not changed:
        print(f"[NOOP] {path.name} 无变更")
        return False
    if dry_run:
        print(f"[DRY]  {path.name} 未写入")
        return True
    backup(path)
    write_raw(path, text, has_bom, has_crlf)
    return True


# ============================================================
# interactive_mode.py 补丁
# ============================================================

INTERACTIVE_PATCHES: list[tuple[str, str, str]] = [
    (
        "is_complete_outer_zip 放宽：允许 detail_*.zip",
        """    except (OSError, zipfile.BadZipFile):
        return False
    return len(names) == 2 and all(OUTER_INNER_PATTERN.match(name) for name in names)
""",
        """    except (OSError, zipfile.BadZipFile):
        return False
    # === patch-detail-iou ===
    accuracy = [
        name for name in names
        if name.lower().startswith("accuracy_") and name.lower().endswith(".zip")
    ]
    image = [
        name for name in names
        if name.lower().startswith("image_result_") and name.lower().endswith(".zip")
    ]
    detail = [
        name for name in names
        if name.lower().startswith("detail_") and name.lower().endswith(".zip")
    ]
    if set(accuracy) | set(image) | set(detail) != set(names):
        return False
    return len(accuracy) == 1 and len(image) == 1 and len(detail) <= 1
    # === /patch-detail-iou ===
""",
    ),
    (
        "find_inner_zips 后新增 find_detail_zip",
        """def find_inner_zips(root: Path) -> tuple[Path, Path]:
    entries = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"]
    accuracy = [path for path in entries if path.name.lower().startswith("accuracy_")]
    image = [path for path in entries if path.name.lower().startswith("image_result_")]
    if len(accuracy) != 1 or len(image) != 1:
        raise ValueError(f"完整外层 ZIP 内层包数量错误: {root}")
    return accuracy[0], image[0]
""",
        """def find_inner_zips(root: Path) -> tuple[Path, Path]:
    entries = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"]
    accuracy = [path for path in entries if path.name.lower().startswith("accuracy_")]
    image = [path for path in entries if path.name.lower().startswith("image_result_")]
    if len(accuracy) != 1 or len(image) != 1:
        raise ValueError(f"完整外层 ZIP 内层包数量错误: {root}")
    return accuracy[0], image[0]


# === patch-detail-iou ===
def find_detail_zip(root: Path) -> Path | None:
    \"\"\"detail_*.zip 可选：至多一个，没有则返回 None。\"\"\"
    entries = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"]
    details = [path for path in entries if path.name.lower().startswith("detail_")]
    if not details:
        return None
    if len(details) > 1:
        raise ValueError(f"外层 ZIP 内包含多个 detail_*.zip: {details}")
    return details[0]
# === /patch-detail-iou ===
""",
    ),
    (
        "load_authority_ref_panel_width 后新增 detail_iou 阈值读取与 IoU 工具函数",
        """    try:
        return max(80, int(block.get("ref_panel_width", 120)))
    except (ValueError, TypeError):
        return 120
def _luminance(hex_color: str) -> float:
""",
        """    try:
        return max(80, int(block.get("ref_panel_width", 120)))
    except (ValueError, TypeError):
        return 120


# === patch-detail-iou ===
def load_authority_detail_iou_threshold(model_root: Path) -> float:
    \"\"\"从 model/authority.yaml 读取 Offline_Review.detail_iou_threshold。默认 0.5。\"\"\"
    project_root = Path(model_root).resolve().parent.parent
    authority_path = project_root / "model" / "authority.yaml"
    if not authority_path.is_file():
        return 0.5
    try:
        import yaml
        data = yaml.safe_load(authority_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return 0.5
    if not isinstance(data, dict):
        return 0.5
    block = data.get("Offline_Review") or {}
    if not isinstance(block, dict):
        return 0.5
    value = block.get("detail_iou_threshold", 0.5)
    try:
        threshold = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, threshold))


def _detail_area_rect(area: Any) -> tuple[float, float, float, float] | None:
    \"\"\"把区域规范化为外接矩形 (x1,y1,x2,y2)。
    支持：[x1,y1,x2,y2,...] 扁平坐标、[[x,y],...] 顶点、[{'x':..,'y':..},...]、
    {'areas': [...]} / {'points': [...]} 包装。
    \"\"\"
    if area is None:
        return None
    if isinstance(area, dict):
        for key in ("areas", "points", "bbox", "roi"):
            if key in area:
                return _detail_area_rect(area[key])
        return None
    if isinstance(area, (list, tuple)):
        if not area:
            return None
        first = area[0]
        if isinstance(first, (list, tuple)) and len(first) >= 2:
            xs: list[float] = []
            ys: list[float] = []
            for point in area:
                if isinstance(point, (list, tuple)) and len(point) >= 2:
                    try:
                        xs.append(float(point[0]))
                        ys.append(float(point[1]))
                    except (TypeError, ValueError):
                        return None
            if not xs:
                return None
            return (min(xs), min(ys), max(xs), max(ys))
        if isinstance(first, dict):
            xs = []
            ys = []
            for point in area:
                if isinstance(point, dict):
                    try:
                        xs.append(float(point.get("x")))
                        ys.append(float(point.get("y")))
                    except (TypeError, ValueError):
                        return None
            if not xs:
                return None
            return (min(xs), min(ys), max(xs), max(ys))
        flat: list[float] = []
        for value in area:
            try:
                flat.append(float(value))
            except (TypeError, ValueError):
                return None
        if len(flat) >= 4:
            return (
                min(flat[0::2]),
                min(flat[1::2]),
                max(flat[0::2]),
                max(flat[1::2]),
            )
    return None


def _detail_first_rect(candidates: list[Any]) -> tuple[float, float, float, float] | None:
    for candidate in candidates:
        rect = _detail_area_rect(candidate)
        if rect is not None and rect[2] > rect[0] and rect[3] > rect[1]:
            return rect
    return None


def _detail_mark_polygons(record: dict[str, Any], algo_type: str) -> list[Any]:
    \"\"\"标定框候选（按优先级）：
    1) record.req.parameter[algo_type].on_intersection_output[*].points
    2) record.areas（规范化副本）
    明确排除 record.marks / req.parameter[algo_type].marks（刻度点，不是框）。
    \"\"\"
    candidates: list[Any] = []
    req = record.get("req") if isinstance(record.get("req"), dict) else {}
    parameter = req.get("parameter") if isinstance(req.get("parameter"), dict) else {}
    block: Any = parameter.get(algo_type) if isinstance(parameter, dict) else None
    if not isinstance(block, dict):
        # 兼容 parameter 直接是 {"on_intersection_output": [...]} 的写法
        block = parameter if isinstance(parameter, dict) else None
    if isinstance(block, dict):
        for entry in block.get("on_intersection_output") or []:
            if isinstance(entry, dict) and entry.get("points") is not None:
                candidates.append(entry.get("points"))
    areas = record.get("areas")
    if isinstance(areas, list):
        for area in areas:
            candidates.append(area)
    return candidates


def _detail_result_polygons(record: dict[str, Any]) -> list[Any]:
    \"\"\"推理框候选（按优先级）：
    1) record.results[*].pos[*].areas
    2) record.res_raw.results[*].pos[*].areas
    \"\"\"
    candidates: list[Any] = []
    for key in ("results", "res_raw"):
        block = record.get(key)
        if not isinstance(block, dict):
            continue
        for result in block.get("results") or []:
            if not isinstance(result, dict):
                continue
            for pos in result.get("pos") or []:
                if isinstance(pos, dict) and pos.get("areas") is not None:
                    candidates.append(pos.get("areas"))
    return candidates


def _detail_rect_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    if union <= 0:
        return 0.0
    return inter / union


def _detail_iou_for_record(record: dict[str, Any], algo_type: str) -> float | None:
    mark = _detail_first_rect(_detail_mark_polygons(record, algo_type))
    result = _detail_first_rect(_detail_result_polygons(record))
    if mark is None or result is None:
        return None
    return _detail_rect_iou(mark, result)
# === /patch-detail-iou ===


def _luminance(hex_color: str) -> float:
""",
    ),
    (
        "ReviewSession.__init__ 解压 detail_*.zip 并读取 detail.json",
        """        self.accuracy_path = find_single_file(self.accuracy_root, "accuracy.json")
        self.image_json_path = find_single_file(self.image_root, "image.json")
        self.image_tree = self.image_root / "image"
        self.accuracy = load_json(self.accuracy_path)
""",
        """        self.accuracy_path = find_single_file(self.accuracy_root, "accuracy.json")
        self.image_json_path = find_single_file(self.image_root, "image.json")
        self.image_tree = self.image_root / "image"
        self.accuracy = load_json(self.accuracy_path)
        # === patch-detail-iou ===
        self.detail_iou_threshold = load_authority_detail_iou_threshold(
            Path(__file__).resolve().parent
        )
        self.detail_zip = find_detail_zip(self.outer_root)
        self.detail_records: dict[str, dict[str, Any]] = {}
        if self.detail_zip is not None:
            detail_root = temp_root / "detail"
            safe_extract(self.detail_zip, detail_root)
            try:
                detail_path = find_single_file(detail_root, "detail.json")
                detail_doc = load_json(detail_path)
                raw_records = detail_doc.get("records") if isinstance(detail_doc, dict) else None
                if isinstance(raw_records, dict):
                    self.detail_records = {
                        str(key): value
                        for key, value in raw_records.items()
                        if isinstance(value, dict)
                    }
                logging.info(
                    "m 模式 detail_*.zip 已读取: %s（%d 条记录，阈值 %.2f）",
                    self.detail_zip.name,
                    len(self.detail_records),
                    self.detail_iou_threshold,
                )
            except FileNotFoundError:
                logging.warning("m 模式 detail_*.zip 内缺少 detail.json，忽略重合度显示")
        # === /patch-detail-iou ===
""",
    ),
    (
        "export_reviewed_package 放宽输入校验（输出仍只含 2 个条目）",
        """        outer_names = [info.filename for info in outer.infolist() if not info.is_dir()]
        if len(outer_names) != 2:
            raise ValueError("输入外层 ZIP 必须只包含两个内层 ZIP")
""",
        """        outer_names = [info.filename for info in outer.infolist() if not info.is_dir()]
        # === patch-detail-iou ===
        # 允许输入含 detail_*.zip；导出时仍只写 accuracy_*.zip 和 image_result_*.zip。
        accuracy_names = [name for name in outer_names if name.lower().startswith("accuracy_")]
        image_names = [name for name in outer_names if name.lower().startswith("image_result_")]
        if len(accuracy_names) != 1 or len(image_names) != 1:
            raise ValueError(
                "输入外层 ZIP 必须包含一个 accuracy_*.zip 和一个 image_result_*.zip"
            )
        # === /patch-detail-iou ===
""",
    ),
    (
        "state() 调用 _decorate_detail_iou",
        """            self._decorate_inference(categories)
            return {
""",
        """            self._decorate_inference(categories)
            self._decorate_detail_iou(categories)
            return {
""",
    ),
    (
        "_decorate_inference 后新增 _decorate_detail_iou / _lookup_detail_record",
        """                else:
                    item["inferred"] = False
    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:
""",
        """                else:
                    item["inferred"] = False

    # === patch-detail-iou ===
    def _decorate_detail_iou(self, categories: list[dict[str, Any]]) -> None:
        \"\"\"为每个 item 注入 detail_iou / detail_iou_hit；detail 不存在时不注入。\"\"\"
        if not self.detail_records:
            for category in categories:
                for item in category.get("images") or []:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
            return
        threshold = self.detail_iou_threshold
        for category in categories:
            algo_type = str(category.get("algoType") or "")
            for item in category.get("images") or []:
                record = self._lookup_detail_record(
                    algo_type, str(item.get("imageName") or "")
                )
                if record is None:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
                    continue
                iou = _detail_iou_for_record(record, algo_type)
                if iou is None:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
                else:
                    item["detail_iou"] = round(float(iou), 4)
                    item["detail_iou_hit"] = bool(iou >= threshold)

    def _lookup_detail_record(
        self, algo_type: str, image_name: str
    ) -> dict[str, Any] | None:
        \"\"\"优先用 records[\\"<algoType>|<imageName>\\"] 直接查；
        否则按 algo_type + image_url 的 basename 做规范化匹配。\"\"\"
        key = f"{algo_type}|{image_name}"
        direct = self.detail_records.get(key)
        if isinstance(direct, dict):
            return direct
        target_algo = str(algo_type or "").strip().lower()
        target_name = str(image_name or "").strip().lower()
        if not target_algo and not target_name:
            return None
        target_stem = Path(target_name).stem
        for value in self.detail_records.values():
            if not isinstance(value, dict):
                continue
            record_algo = str(value.get("algo_type") or "").strip().lower()
            record_name = Path(str(value.get("image_url") or "")).name.lower()
            if record_algo != target_algo:
                continue
            if record_name == target_name or Path(record_name).stem == target_stem:
                return value
        return None
    # === /patch-detail-iou ===

    def infer_image_path(self, algo_type: str, image_name: str) -> Path | None:
""",
    ),
    (
        "import_package_stream 不再强制 Y 模式整理（保留 detail）",
        """            prepared_path = prepare_package_for_review(
                uploaded_path,
                self.rebuild_output_root,
                self.options.config_path,
                force_rebuild=True,
                database_path=self.options.database_path,
            )
""",
        """            prepared_path = prepare_package_for_review(
                uploaded_path,
                self.rebuild_output_root,
                self.options.config_path,
                # === patch-detail-iou ===
                # 已经是完整外层（含 detail）时直接进审核，避免 Y 模式整理丢失 detail。
                force_rebuild=False,
                # === /patch-detail-iou ===
                database_path=self.options.database_path,
            )
""",
    ),
    (
        "CSS：固定拖拽条 + 袖珍 badge",
        """    #calibrateButton { display: none !important; }
""",
        """    #calibrateButton { display: none !important; }
    /* === patch-detail-iou === */
    #refResize { display: none !important; }
    .detail-iou-badge {
      position: sticky;
      top: 0;
      z-index: 6;
      flex: 0 0 auto;
      min-height: 24px;
      height: 24px;
      line-height: 24px;
      padding: 0 8px;
      margin: 0;
      border-bottom: 1px solid var(--line);
      background: #141c24;
      color: var(--muted);
      font-size: 11px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      text-align: center;
    }
    .detail-iou-badge.hit { color: var(--green); font-weight: 700; }
    .detail-iou-badge.miss { color: var(--red); font-weight: 700; }
    /* === /patch-detail-iou === */
""",
    ),
    (
        "HTML：#refPanel 内插入袖珍 badge",
        """      <aside class="ref-panel" id="refPanel">
        <div class="ref-resize" id="refResize" title="拖拽调整宽度"></div>
      </aside>
""",
        """      <aside class="ref-panel" id="refPanel">
        <div class="ref-resize" id="refResize" title="拖拽调整宽度"></div>
        <div id="detailIouBadge" class="detail-iou-badge" hidden>—</div>
      </aside>
""",
    ),
    (
        "JS：render 正常分支刷新 badge",
        """      $("exportButton").hidden = !allDone();
      $("exportButton").classList.toggle("ready", allDone());
      refreshAutoClickUI();
    }
    function viewKey(category, item) {
""",
        """      $("exportButton").hidden = !allDone();
      $("exportButton").classList.toggle("ready", allDone());
      refreshAutoClickUI();
      renderDetailIou(item);
    }
    /* === patch-detail-iou === */
    function renderDetailIou(item) {
      const badge = $("detailIouBadge");
      if (!badge) return;
      if (!item || typeof item.detail_iou !== "number") {
        badge.hidden = true;
        badge.textContent = "";
        badge.classList.remove("hit", "miss");
        return;
      }
      const percent = (item.detail_iou * 100).toFixed(1);
      const hit = item.detail_iou_hit === true;
      badge.hidden = false;
      badge.textContent = `标定/推理重合 ${percent}%（${hit ? "命中" : "不重合"}）`;
      badge.classList.toggle("hit", hit);
      badge.classList.toggle("miss", !hit);
    }
    /* === /patch-detail-iou === */
    function viewKey(category, item) {
""",
    ),
    (
        "JS：render 空点位分支隐藏 badge",
        """        $("exportButton").hidden = !allDone();
        $("exportButton").classList.toggle("ready", allDone());
        refreshAutoClickUI();
        return;
      }
      const input = $("editRecognitionInput");
""",
        """        $("exportButton").hidden = !allDone();
        $("exportButton").classList.toggle("ready", allDone());
        refreshAutoClickUI();
        renderDetailIou(null);
        return;
      }
      const input = $("editRecognitionInput");
""",
    ),
]


# ============================================================
# authority.yaml 补丁
# ============================================================

AUTHORITY_PATCHES: list[tuple[str, str, str]] = [
    (
        "Offline_Review 增加 detail_iou_threshold",
        """  ref_panel_width: 120
""",
        """  ref_panel_width: 120
  # === patch-detail-iou ===
  # detail_*.zip 标定框/推理框 IoU 命中阈值（0~1），默认 0.5。
  detail_iou_threshold: 0.5
  # === /patch-detail-iou ===
""",
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="patch-detail-iou")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    print(f"[ROOT] {ROOT}")
    print(f"[TARGET] {INTERACTIVE}")
    print(f"[TARGET] {AUTHORITY}")
    if args.dry_run:
        print("[MODE] dry-run（不写文件）")
    try:
        apply_patches(INTERACTIVE, INTERACTIVE_PATCHES, args.dry_run)
        apply_patches(AUTHORITY, AUTHORITY_PATCHES, args.dry_run)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not args.dry_run:
        print(f"[BACKUP] {BACKUP_DIR}")
        print("[DONE] 补丁已写入；请手动验证（重启 m/h 模式，上传含 detail_*.zip 的包）。")
    else:
        print("[DRY-DONE] 所有 old 匹配通过；去掉 --dry-run 正式写入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())