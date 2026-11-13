#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py
离线包 M/H 审核页"标定框 vs 推理框"显示优化（覆盖度算法 + 标定框绘制 + 异常警告）。

满足 tools/upload/run.bat 的使用规则：
    python patch.py --dry-run   # 只检查匹配，不写文件
    python patch.py             # 正式写入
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
BACKUP_DIR = ROOT / "tools" / "upload" / f".backup-all-{datetime.now():%Y%m%d-%H%M%S}"


INTERACTIVE_PATCHES: list[tuple[str, str, str]] = [
    # 1) 替换 IoU 算法为覆盖度算法，并加入 warn_bad 判断
    (
        "替换 _detail_rect_iou 为覆盖度计算",
        """def _detail_rect_iou(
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
    
    # === patch-detail-iou-v2 ===
    # 如果交集的面积等于推理框的面积（且大于0），说明推理框被标定框完全包裹，直接算 1.0
    if inter > 0 and abs(inter - area_b) < 1e-3:
        return 1.0
    # === /patch-detail-iou-v2 ===
    
    union = area_a + area_b - inter
    if union <= 0:
        return 0.0
    return inter / union
""",
        """def _detail_coverage(
    mark: tuple[float, float, float, float],
    result: tuple[float, float, float, float],
) -> tuple[float, bool]:
    ax1, ay1, ax2, ay2 = mark
    bx1, by1, bx2, by2 = result
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1) # mark
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1) # result
    
    if area_b <= 0:
        return 0.0, False
        
    coverage = inter / area_b
    # 如果交集的面积等于推理框面积（完全在内部），强制 1.0 避免浮点误差
    if inter > 0 and abs(inter - area_b) < 1e-3:
        coverage = 1.0
        
    warn_bad = False
    # 如果推理框面积远大于标定框(>1.2倍)，且未完全包裹标定框(交集<标定框的90%)
    if area_b > area_a * 1.2 and inter < area_a * 0.9:
        warn_bad = True
        
    return coverage, warn_bad
""",
    ),
    # 2) 替换 _detail_iou_for_record 返回覆盖率和两个警告标志，并插入 _detail_raw_points
    (
        "替换 _detail_iou_for_record",
        """def _detail_iou_for_record(record: dict[str, Any], algo_type: str) -> float | None:
    mark = _detail_first_rect(_detail_mark_polygons(record, algo_type))
    result = _detail_first_rect(_detail_result_polygons(record))
    if mark is None or result is None:
        return None
    return _detail_rect_iou(mark, result)
""",
        """def _detail_raw_points(record: dict[str, Any], algo_type: str) -> list[list[int]] | None:
    polys = _detail_mark_polygons(record, algo_type)
    if not polys:
        return None
    p = polys[0]
    if isinstance(p, dict):
        p = p.get("points", [])
    if isinstance(p, list) and len(p) > 0 and isinstance(p[0], dict):
        return [[int(pt["x"]), int(pt["y"])] for pt in p]
    if isinstance(p, list) and len(p) >= 4 and not isinstance(p[0], (list, tuple)):
        return [[int(p[i]), int(p[i+1])] for i in range(0, len(p)-1, 2)]
    if isinstance(p, list) and len(p) >= 4 and isinstance(p[0], (list, tuple)):
        return [[int(pt[0]), int(pt[1])] for pt in p]
    return None


def _detail_iou_for_record(record: dict[str, Any], algo_type: str) -> tuple[float, bool, bool]:
    mark = _detail_first_rect(_detail_mark_polygons(record, algo_type))
    result = _detail_first_rect(_detail_result_polygons(record))
    if mark is None:
        return 0.0, False, False
    if result is None:
        return 0.0, False, True
    cov, warn_bad = _detail_coverage(mark, result)
    return cov, warn_bad, False
""",
    ),
    # 3) 更新 _decorate_detail_iou 填充新字段
    (
        "更新 _decorate_detail_iou",
        """                iou = _detail_iou_for_record(record, algo_type)
                if iou is None:
                    item.pop("detail_iou", None)
                    item.pop("detail_iou_hit", None)
                else:
                    item["detail_iou"] = round(float(iou), 4)
                    item["detail_iou_hit"] = bool(iou >= threshold)
""",
        """                iou, warn_bad, warn_no_res = _detail_iou_for_record(record, algo_type)
                item["detail_iou"] = round(float(iou), 4)
                item["detail_iou_hit"] = bool(iou >= threshold)
                item["detail_warn_bad"] = bool(warn_bad)
                item["detail_warn_no_res"] = bool(warn_no_res)
                item["has_calib"] = bool(_detail_raw_points(record, algo_type))
""",
    ),
    # 4) 后端路由增加 /api/calib_image
    (
        "do_GET 增加 /api/calib_image 路由",
        """        if parsed.path.startswith("/infer_image/"):
            self.serve_infer_image(parsed.path)
            return
        if parsed.path.startswith("/image/"):
            self.serve_image(parsed.path)
            return
""",
        """        if parsed.path.startswith("/infer_image/"):
            self.serve_infer_image(parsed.path)
            return
        if parsed.path.startswith("/api/calib_image/"):
            self.serve_calib_image(parsed.path)
            return
        if parsed.path.startswith("/image/"):
            self.serve_image(parsed.path)
            return
""",
    ),
    # 5) 后端实现 serve_calib_image
    (
        "实现 serve_calib_image",
        """    def serve_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4:
            self.send_json({"error": "图片路径无效"}, HTTPStatus.BAD_REQUEST)
            return
""",
        """    def serve_calib_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 5:
            self.send_json({"error": "标定图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        algo_type = unquote(parts[3])
        image_name = unquote(parts[4])
        if Path(algo_type).name != algo_type or Path(image_name).name != image_name:
            self.send_json({"error": "标定图路径无效"}, HTTPStatus.BAD_REQUEST)
            return
        session = self.server.workspace.session
        if session is None:
            self.send_json({"error": "当前没有可浏览的包"}, HTTPStatus.NOT_FOUND)
            return
        image_path = session.image_tree / algo_type / image_name
        if not image_path.is_file():
            self.send_json({"error": "图片不存在"}, HTTPStatus.NOT_FOUND)
            return
        
        record = session._lookup_detail_record(algo_type, image_name)
        pts = _detail_raw_points(record, algo_type) if record else None
        
        import cv2
        import numpy as np
        img = cv2.imread(str(image_path))
        if img is None:
            self.send_json({"error": "无法读取图片"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
            
        if pts:
            polygon = np.array(pts, np.int32).reshape((-1, 1, 2))
            cv2.polylines(img, [polygon], isClosed=True, color=(255, 150, 200), thickness=2)
            
        _, buffer = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        payload = buffer.tobytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def serve_image(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4:
            self.send_json({"error": "图片路径无效"}, HTTPStatus.BAD_REQUEST)
            return
""",
    ),
    # 6) CSS 样式修改
    (
        "修改 CSS：容器、按钮和警告",
        """    .detail-iou-badge {
      position: sticky;
      top: 0;
      z-index: 6;
      flex: 0 0 auto;
      min-height: 24px;
      height: 24px;
      line-height: 24px;
      padding: 0 2px;
      margin: 0;
      border-bottom: 1px solid var(--line);
      background: #141c24;
      color: var(--muted);
      font-size: 12px;
      white-space: nowrap;
      overflow: hidden;
      text-align: center;
    }
    .detail-iou-badge.hit { color: var(--green); font-weight: 700; }
    .detail-iou-badge.miss { color: var(--red); font-weight: 700; }
""",
        """    .detail-iou-container {
      position: sticky;
      top: 0;
      z-index: 6;
      flex: 0 0 auto;
      display: flex;
      flex-direction: column;
      border-bottom: 1px solid var(--line);
      background: #141c24;
    }
    .detail-iou-badge {
      min-height: 24px;
      height: 24px;
      line-height: 24px;
      padding: 0 2px;
      margin: 0;
      color: var(--muted);
      font-size: 12px;
      white-space: nowrap;
      text-align: center;
    }
    .detail-iou-badge.hit { color: var(--green); font-weight: 700; }
    .detail-iou-badge.miss { color: var(--red); font-weight: 700; }
    
    .detail-iou-btn {
      margin: 0;
      padding: 0;
      min-height: 24px;
      height: 24px;
      line-height: 24px;
      font-size: 11px;
      text-align: center;
      background: #1f2a35;
      border: none;
      border-top: 1px solid var(--line);
      color: var(--blue);
      cursor: pointer;
    }
    .detail-iou-btn:hover { background: #2a3846; }
    
    .detail-iou-warn {
      min-height: 24px;
      height: 24px;
      line-height: 24px;
      font-size: 11px;
      font-weight: 700;
      text-align: center;
      color: #ff5c5c;
      background: #2c1515;
    }
""",
    ),
    # 7) HTML 结构更新
    (
        "修改 HTML 结构",
        """        <div id="detailIouBadge" class="detail-iou-badge" hidden>—</div>
""",
        """        <div id="detailIouContainer" class="detail-iou-container" hidden>
            <div id="detailIouBadge" class="detail-iou-badge">—</div>
            <button id="toggleCalibButton" class="detail-iou-btn" hidden>绘制标定框</button>
            <div id="detailIouWarn" class="detail-iou-warn" hidden></div>
        </div>
""",
    ),
    # 8) JS 渲染逻辑（map 更新与按钮状态控制）
    (
        "更新 renderDetailIou JS 逻辑",
        """    /* === patch-detail-iou === */
    function renderDetailIou(item) {
      const badge = $("detailIouBadge");
      if (!badge) return;
      if (!item || typeof item.detail_iou !== "number") {
        badge.hidden = true;
        badge.textContent = "";
        badge.classList.remove("hit", "miss");
        return;
      }
      const score = Number(item.detail_iou).toFixed(2);
      const hit = item.detail_iou_hit === true;
      badge.hidden = false;
      badge.textContent = `map@50: ${score}`;
      badge.classList.toggle("hit", hit);
      badge.classList.toggle("miss", !hit);
    }
    /* === /patch-detail-iou === */
""",
        """    /* === patch-detail-iou === */
    function renderDetailIou(item) {
      const container = $("detailIouContainer");
      const badge = $("detailIouBadge");
      const btn = $("toggleCalibButton");
      const warn = $("detailIouWarn");
      if (!container) return;
      
      if (!item || typeof item.detail_iou !== "number") {
        container.hidden = true;
        return;
      }
      container.hidden = false;
      
      const percent = (item.detail_iou * 100).toFixed(1);
      const hit = item.detail_iou_hit === true;
      badge.textContent = `map@50: ${percent}%`;
      badge.classList.toggle("hit", hit);
      badge.classList.toggle("miss", !hit);
      
      if (item.has_calib) {
        btn.hidden = false;
        const vk = `${currentCategory()?.algoType}/${item.imageName}`;
        if (btn.dataset.vk !== vk) {
          btn.dataset.vk = vk;
          btn.dataset.mode = "raw";
          btn.textContent = "绘制标定框";
        }
      } else {
        btn.hidden = true;
      }
      
      if (item.detail_warn_no_res) {
        warn.hidden = false;
        warn.textContent = "[WARN:未检测推理框！]";
      } else if (item.detail_warn_bad) {
        warn.hidden = false;
        warn.textContent = "[WARN:覆盖不合理！]";
      } else {
        warn.hidden = true;
      }
    }
    
    $("toggleCalibButton").addEventListener("click", () => {
      const btn = $("toggleCalibButton");
      const image = $("mainImage");
      const category = currentCategory();
      const item = currentItem();
      if (!category || !item) return;
      
      const base = image.src.split("?")[0];
      const parts = base.split("/");
      const algoType = parts[parts.length-2];
      const imageName = parts[parts.length-1];
      
      if (btn.dataset.mode === "raw") {
        image.src = `/api/calib_image/${encodeURIComponent(algoType)}/${encodeURIComponent(imageName)}?t=${Date.now()}`;
        btn.textContent = "恢复原图";
        btn.dataset.mode = "calib";
      } else {
        image.src = `/image/${encodeURIComponent(algoType)}/${encodeURIComponent(imageName)}?t=${Date.now()}`;
        btn.textContent = "绘制标定框";
        btn.dataset.mode = "raw";
      }
    });
    /* === /patch-detail-iou === */
""",
    ),
    # 9) JS render 图片 src 逻辑更新（保留标定模式）
    (
        "更新 render 中 mainImage 的 src 赋值逻辑",
        """      const image = $("mainImage");
      const useInfer = item.inferred === true;
      image.src = useInfer
        ? `/infer_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`
        : `/image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;
      image.alt = item.pointName || item.imageName || "点位图片";
""",
        """      const image = $("mainImage");
      const useInfer = item.inferred === true;
      let baseSrc = useInfer
        ? `/infer_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`
        : `/image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;
      
      const btn = $("toggleCalibButton");
      if (btn && btn.dataset.mode === "calib" && !useInfer) {
         baseSrc = `/api/calib_image/${encodeURIComponent(category.algoType)}/${encodeURIComponent(item.imageName)}`;
      }
      image.src = `${baseSrc}?t=${Date.now()}`;
      image.alt = item.pointName || item.imageName || "点位图片";
""",
    ),
]


def read_raw(path: Path) -> tuple[str, bool, bool]:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), has_bom, has_crlf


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
    target = BACKUP_DIR / path.relative_to(ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)


def apply_patches(
    path: Path, patches: list[tuple[str, str, str]], dry_run: bool
) -> tuple[int, int, int]:
    if not path.is_file():
        print(f"[ERROR] 目标文件不存在: {path}")
        return 0, 0, 1
    text, has_bom, has_crlf = read_raw(path)
    applied = 0
    skipped = 0
    errors = 0
    for label, old, new in patches:
        old_n = old.replace("\r\n", "\n")
        new_n = new.replace("\r\n", "\n")
        if new_n in text:
            print(f"[SKIP] {path.name} :: {label} (已存在)")
            skipped += 1
            continue
        count = text.count(old_n)
        if count != 1:
            print(f"[ERROR] {path.name} :: {label} (old 命中 {count} 次，应为 1 次)")
            errors += 1
            continue
        text = text.replace(old_n, new_n, 1)
        print(f"[OK]   {path.name} :: {label}")
        applied += 1
    if errors > 0:
        print(f"[ERROR] {path.name} 有 {errors} 个补丁失败，整文件未写入")
        return applied, skipped, errors
    if applied == 0:
        print(f"[NOOP] {path.name} 无变更")
        return 0, skipped, 0
    if dry_run:
        print(f"[DRY]  {path.name} 未写入（dry-run）")
        return applied, skipped, 0
    backup(path)
    write_raw(path, text, has_bom, has_crlf)
    return applied, skipped, 0


def main() -> int:
    parser = argparse.ArgumentParser(description="detail-iou-v3 补丁")
    parser.add_argument("--dry-run", action="store_true", help="只检查匹配，不写文件")
    args = parser.parse_args()
    print(f"[ROOT] {ROOT}")
    print(f"[MODE] {'dry-run' if args.dry_run else 'execute'}")
    
    applied, skipped, errors = apply_patches(INTERACTIVE, INTERACTIVE_PATCHES, args.dry_run)
    
    if errors > 0:
        print(f"[ERROR] 共 {errors} 个补丁失败，未写入任何文件")
        return 1
    if args.dry_run:
        print("[DRY-DONE] 所有 old 匹配通过")
    else:
        if applied > 0:
            print(f"[BACKUP] {BACKUP_DIR}")
            print("[DONE] 补丁已写入")
        else:
            print("[DONE] 无需变更")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())