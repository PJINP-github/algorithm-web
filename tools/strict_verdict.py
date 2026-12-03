#!/usr/bin/env python3
"""严格判定依据：map@50 框重合 + 小pt模型结果 + agent 判定一致性。

设计原则（对应用户提出的三个校验点）：
1. 识别框 vs 标定框是否 map@50 重合；
   标定框缺失时，退化用小pt目标框作为参考框，并在依据中注明「代理」。
2. 识别框内对象是否满足小pt模型给出的识别结果：
   小pt目标框与识别框 IoU >= 0.5，且目标 name 与识别 value/desc 归一化后一致。
3. agent 判定是否与小pt模型结论一致；**agent 原判是第一依据**：
   明确的负面判定（不准确/问题图片）不得被小pt模型升级为「准确」，
   模型结论只作佐证；只有 agent 未审核或判准确时，模型校验失败才降级。

任何一步失败都不会直接判「准确」；缺少全部独立参考时判「待人工」，
避免过去的「没有分析依据也判准确」问题。
"""
from __future__ import annotations

import json
import re
from typing import Any

STATUS_TEXT = {0: "待人工", 1: "准确", 2: "不准确", 3: "问题图片"}
IOU_THRESHOLD = 0.5


def bbox(points: Any) -> tuple[float, float, float, float] | None:
    """把多种框表示统一成 (x1,y1,x2,y2)。

    支持：
      - res_raw.results[].pos[].areas = [{"x","y"}, {"x","y"}]
      - targets[].box = [[x,y], [x,y], [x,y], [x,y]]
      - areas = [[[x,y], ...]]  或  [x1,y1,x2,y1,x2,y2,y1,y2]（扁平）
    """
    xs: list[float] = []
    ys: list[float] = []

    def take(p: Any) -> None:
        if isinstance(p, dict):
            x, y = p.get("x"), p.get("y")
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            x, y = p[0], p[1]
        else:
            return
        try:
            xs.append(float(x))
            ys.append(float(y))
        except (TypeError, ValueError):
            return

    if not points:
        return None
    # 扁平坐标数组：[x1,y1,x2,y1,x2,y2,y1,y2]
    if (isinstance(points, (list, tuple)) and len(points) >= 4
            and all(isinstance(v, (int, float)) for v in points)):
        for i in range(0, len(points) - 1, 2):
            take([points[i], points[i + 1]])
    elif isinstance(points, dict):
        take(points)
    elif isinstance(points, (list, tuple)):
        for item in points:
            if isinstance(item, dict) and "areas" in item:
                for sub in item.get("areas") or []:
                    take(sub)
            elif isinstance(item, (list, tuple)) and item and isinstance(item[0], (list, tuple, dict)):
                for sub in item:
                    take(sub)
            elif isinstance(item, (list, tuple)) and len(item) == 2 and not isinstance(item[0], (list, tuple, dict)):
                # 扁平坐标 [x1,y1,x2,y2,...]，按对读取
                for i in range(0, len(item) - 1, 2):
                    take([item[i], item[i + 1]])
            else:
                take(item)
    if not xs or not ys:
        return None
    x1, x2 = min(xs), max(xs)
    y1, y2 = min(ys), max(ys)
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def iou(a: tuple[float, float, float, float] | None,
        b: tuple[float, float, float, float] | None) -> float | None:
    """标准 IoU（交集 / 并集），与 map@50 的 0.5 阈值配套。"""
    if not a or not b:
        return None
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def fmt_box(box: tuple[float, float, float, float] | None) -> str:
    if not box:
        return "无"
    return f"({box[0]:.0f},{box[1]:.0f})-({box[2]:.0f},{box[3]:.0f})"


def norm_value(value: Any) -> str:
    """归一化读数：去空白、全角转半角、去掉前导零与末尾无意义的 .0。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = "".join(chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else c for c in text)
    text = re.sub(r"\s+", "", text)
    m = re.fullmatch(r"([+-]?)0*(\d+)(?:\.0+)?", text)
    if m:
        return (m.group(1) if m.group(1) == "-" else "") + m.group(2)
    return text


def semantic_labels(rec: dict, main: dict) -> set[str]:
    """收集语义标签：result_text / result_desc / desc 中冒号后的中文状态词。

    坪上等包的 res_raw.results[].desc 是 "outer_rect"，value 是数字编码
    （如 {"1": "2"}），真正语义在小pt目标的 name 与 result_text 里，
    例如 "第1个目标:红灯亮" / "屏柜旋钮把手状态: 向上"。
    """
    labels: set[str] = set()
    texts = [str(rec.get(k) or "") for k in ("result_text", "result_desc")]
    texts.append(str(main.get("desc") or ""))
    for text in texts:
        for piece in re.split(r"[:：]", text):
            item = norm_value(piece)
            if item and item not in ("ok", "outer_rect"):
                labels.add(item)
    return labels


def value_semantics(value: str, targets: list[dict]) -> set[str]:
    """把数字编码 value 还原成小pt语义标签。

    坪上多目标算法的 value 形如 {"1":"3","2":"1","3":"1"}，targets[i].idx 对应
    同一编号、name 是"亮绿灯"/"指示灯灭"等语义；单目标 value 形如 "3"。
    """
    names: set[str] = set()
    if not targets:
        return names
    text = str(value or "").strip()
    parsed: dict[str, Any] | None = None
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                parsed = {str(k): v for k, v in obj.items()}
        except (ValueError, TypeError):
            parsed = None
    if parsed is not None:
        for t in targets:
            idx = str(t.get("idx") or "").strip()
            if idx and idx in parsed:
                name = norm_value(t.get("name"))
                if name:
                    names.add(name)
        return names
    norm = norm_value(text)
    if norm and len(targets) == 1:
        name = norm_value(targets[0].get("name"))
        if name:
            names.add(name)
    return names


def containment(inner: tuple[float, float, float, float] | None,
                outer: tuple[float, float, float, float] | None) -> float:
    """识别框被参考框包含的比例（交集面积 / 识别框面积）。"""
    if not inner or not outer:
        return 0.0
    ix1, iy1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix2, iy2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area = (inner[2] - inner[0]) * (inner[3] - inner[1])
    return inter / area if area > 0 else 0.0


def _calibration_box(rec: dict) -> tuple[tuple[float, float, float, float] | None, str]:
    """标定框：areas 优先，其次 req.parameter[algo].on_intersection_output.points。

    marks / algo_points / roi 均不是标定框，明确排除。
    """
    box = bbox(rec.get("areas"))
    if box:
        return box, "标定框(areas)"
    parameter = ((rec.get("req") or {}).get("parameter") or {})
    for value in parameter.values():
        if not isinstance(value, dict):
            continue
        block = value.get("on_intersection_output") or []
        for entry in block:
            if isinstance(entry, dict):
                box = bbox(entry.get("points"))
                if box:
                    return box, "标定框(on_intersection_output)"
    return None, "无标定框"


def choose_target(rec: dict, rec_box: tuple[float, float, float, float] | None) -> dict | None:
    """选与识别框重合度最高（次选置信度最高）的小pt目标。"""
    targets = [t for t in (rec.get("targets") or []) if isinstance(t, dict)]
    if not targets:
        return None
    def score(t: dict) -> tuple[float, float]:
        overlap = iou(rec_box, bbox(t.get("box"))) or 0.0
        try:
            conf = float(t.get("conf") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        return overlap, conf
    return max(targets, key=score)


def decide_strict(
    rec: dict | None,
    algo: str,
    point: str,
    low_conf: float = 0.80,
    agent_status: int = 0,
    allow_no_reference_accurate: bool = False,
) -> dict[str, Any]:
    """返回严格判定结果字典。"""
    try:
        prior_status = int(agent_status or 0)
    except (TypeError, ValueError):
        prior_status = 0

    if not rec:
        return dict(status=prior_status if prior_status in (2, 3) else 0, reason="",
                    recognition="无分析结果", confidence=0.0,
                    map50="不适用", small_pt="无小pt目标", consistency="无法核对",
                    basis="未找到该点位的算法识别详情，无法给出判定依据，判待人工复核。")

    results = [x for x in (rec.get("results") or []) if isinstance(x, dict)]
    if not results:
        pts = rec.get("algo_points") or []
        loc = ",".join(f"{p.get('name')}({p.get('x')},{p.get('y')})"
                       for p in pts[:4] if isinstance(p, dict))
        return dict(status=prior_status if prior_status in (2, 3) else 3, reason="NO_RESULT",
                    recognition="无分析结果", confidence=0.0,
                    map50="不适用", small_pt="无小pt目标", consistency="无结果可核对",
                    basis=(f"算法未返回结果（res_raw.results 为空），无法确认框内对象是否符合点位要求。"
                           f"{('定位点:' + loc) if loc else ''}"))

    main = max(results, key=lambda x: float(x.get("conf") or 0))
    try:
        conf = float(main.get("conf") or 0)
    except (TypeError, ValueError):
        conf = 0.0
    value = str(main.get("value") or "").strip()
    desc = str(main.get("desc") or rec.get("result_text") or "").strip()
    recognition = desc or value or "无识别值"
    rec_box = bbox(main.get("pos"))
    labels = semantic_labels(rec, main)
    rec_area = ((rec_box[2] - rec_box[0]) * (rec_box[3] - rec_box[1])) if rec_box else 0
    # 外观类全图正常判定：识别框覆盖整张图，标定框只是局部 ROI，不做 map@50 比较。
    full_frame_normal = (
        norm_value(desc) == "正常" and rec_area >= 0.9 * 1920 * 1080
    )

    calib_box, calib_src = _calibration_box(rec)
    target = choose_target(rec, rec_box)
    target_box = bbox(target.get("box")) if target else None

    # ① map@50：标定框优先，缺失时以小pt目标框作代理
    ref_box, ref_src = calib_box, calib_src
    if ref_box is None and target_box:
        ref_box, ref_src = target_box, "小pt目标框代理（标定框缺失）"
    map_score = iou(rec_box, ref_box)
    cover = containment(rec_box, ref_box)
    if full_frame_normal:
        map_text = "不适用（全图正常判定）"
        map_ok = True
    elif map_score is None:
        map_text = "不适用"
        map_ok = True
    elif map_score >= IOU_THRESHOLD:
        map_text = f"{map_score:.2f}（{ref_src}）"
        map_ok = True
    elif cover >= 0.90:
        # 标定框是宽松 ROI（多目标检测常见），识别框完整落在 ROI 内即视为框重合有效。
        map_text = f"{map_score:.2f}（{ref_src}；识别框包含于标定框 {cover:.0%}）"
        map_ok = True
    else:
        map_text = f"{map_score:.2f}（{ref_src}）"
        map_ok = False

    # ② 小pt模型结果校验
    targets = [t for t in (rec.get("targets") or []) if isinstance(t, dict)]
    target_boxes = [bbox(t.get("box")) for t in targets]
    target_boxes = [b for b in target_boxes if b]
    union_box = (
        min(b[0] for b in target_boxes), min(b[1] for b in target_boxes),
        max(b[2] for b in target_boxes), max(b[3] for b in target_boxes),
    ) if target_boxes else None
    union_iou = iou(rec_box, union_box)
    if target:
        tname = str(target.get("name") or "").strip()
        tconf = target.get("conf")
        nv = {norm_value(value), norm_value(desc)} | labels | value_semantics(value, targets)
        name_match = bool(norm_value(tname)) and norm_value(tname) in nv
        t_iou = iou(rec_box, target_box)
        box_ok = (
            full_frame_normal
            or (t_iou or 0) >= IOU_THRESHOLD
            or (union_iou or 0) >= IOU_THRESHOLD
            or containment(rec_box, union_box) >= 0.90
        )
        small_ok = bool(name_match and box_ok)
        try:
            tconf_text = f"{float(tconf):.2f}"
        except (TypeError, ValueError):
            tconf_text = "-"
        box_text = "全图正常免框校验" if full_frame_normal else (
            f"框重合 {t_iou:.2f}" if t_iou is not None else "框无效"
        )
        if union_iou is not None and not full_frame_normal:
            box_text += f"；多目标并集重合 {union_iou:.2f}"
        small_pt = (f"目标'{tname}'（{tconf_text}）；{box_text}；"
                    f"结果{'一致' if name_match else '不一致'}")
    else:
        tname, t_iou, tconf_text = "", None, "-"
        name_match, small_ok, box_ok = False, False, False
        small_pt = "无小pt目标"

    # ③ 综合模型结论
    failures: list[str] = []
    if conf < low_conf:
        failures.append(f"置信度 {conf:.2f} 低于 {low_conf:.2f}")
    if not map_ok:
        failures.append(f"框重合 map@50={map_score:.2f} 低于 0.50，且识别框未包含于标定框（{ref_src}）")
    if target:
        if not box_ok:
            failures.append(f"识别框与小pt目标框重合 {t_iou:.2f}（并集 {union_iou:.2f}）低于 0.50")
        if not name_match:
            failures.append(f"小pt目标'{tname}'与识别结果'{value or desc}'及语义标签{sorted(labels)}不一致")

    no_reference = (calib_box is None and target is None)
    if failures:
        model_status = 2
        if conf < low_conf:
            reason = "LOW_CONF"
        elif target and not name_match:
            reason = "SMALL_PT_MISMATCH"
        elif target and not box_ok:
            reason = "BOX_OFFSET"
        else:
            reason = "BOX_M50"
    elif no_reference and not allow_no_reference_accurate:
        model_status = 0
        reason = "NO_REFERENCE"
    else:
        model_status = 1
        reason = ""

    # agent 判定是第一依据：负面判定（2 不准确 / 3 问题图片）不得被模型结论升级为准确。
    # 小pt目标框在标定框缺失时只是代理参考，不能作为推翻 agent 负面判定的独立证据。
    prior_num = prior_status
    prior = STATUS_TEXT.get(prior_num, "未审核")
    model_conclusion = STATUS_TEXT[model_status]
    final_status = model_status
    if prior_num in (2, 3):
        final_status = prior_num
        if not failures:
            reason = "AGENT_INCORRECT" if prior_num == 2 else "AGENT_PROBLEM"
    elif prior_num == 1 and no_reference and not allow_no_reference_accurate:
        final_status = 0  # agent 判准确但无任何独立参考，仍转人工

    # 三方一致性说明
    if prior_num in (2, 3):
        consistency = (
            f"agent原判{prior}（第一依据，优先保留）；小pt模型结论{model_conclusion}"
            f"{'，客观校验失败' if failures else '，客观校验通过仅作佐证'}，不覆盖agent判定"
        )
    elif no_reference:
        consistency = f"agent原判{prior}；无独立参考，模型判{model_conclusion}（待人工）"
    elif prior_num == 0:
        consistency = f"agent未预判；小pt模型结论{model_conclusion}"
    elif prior == model_conclusion:
        consistency = f"agent判定{prior}；与小pt模型一致"
    else:
        consistency = f"agent原判{prior}；小pt模型判{model_conclusion}（不一致，已按模型结论降级）"

    if prior_num in (2, 3) and not failures:
        summary = f"agent原判{prior}优先；模型校验通过仅作佐证，不升级为准确"
    elif failures:
        summary = "；".join(failures)
    elif no_reference:
        summary = "无标定框与小pt目标，无法独立核验，转人工"
    else:
        summary = "三项校验均通过"

    basis = (
        f"算法类型 {algo or rec.get('algo_type') or ''}；识别结果={recognition}（value={value or '-'}）；"
        f"置信度 {conf:.2f}；识别框{fmt_box(rec_box)}。"
        f"① 框重合：参考框 {fmt_box(ref_box)}（{ref_src}），map@50={map_text}。"
        f"② 小pt模型：{small_pt}。"
        f"③ {consistency}。"
        f"综合：{summary}。"
        f"点位「{point}」。"
    )
    return dict(status=final_status, reason=reason, recognition=recognition, confidence=conf,
                map50=map_text, small_pt=small_pt, consistency=consistency, basis=basis)
