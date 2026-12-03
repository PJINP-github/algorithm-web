# -*- coding: utf-8 -*-
"""ONNX 推理与渲染模块（离线包审核辅助聚焦）。

模型：YOLO11s 导出（imgsz=640, opset=12），classes=[green_frame, red_frame]
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    import onnxruntime as ort
except ImportError:
    ort = None


CLASS_NAMES = ["green_frame", "red_frame"]

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    str(Path(__file__).resolve().parent.parent / "trueno3_src-master-0.0.10" / "src" / "SimHei.ttf"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]


def _find_chinese_font() -> str | None:
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


class OnnxInferencer:
    def __init__(
        self,
        model_path: Path | str,
        input_size: int = 640,
        conf_thres: float = 0.35,
        nms_thres: float = 0.45,
    ) -> None:
        if ort is None:
            raise RuntimeError("未安装 onnxruntime，请运行: pip install onnxruntime")
        self.session = ort.InferenceSession(
            str(model_path), providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name
        self.input_size = int(input_size)
        self.conf_thres = float(conf_thres)
        self.nms_thres = float(nms_thres)

    def infer(self, image_bgr: np.ndarray) -> list[dict[str, Any]]:
        h, w = image_bgr.shape[:2]
        if h == 0 or w == 0:
            return []
        scale = min(self.input_size / w, self.input_size / h)
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        resized = cv2.resize(image_bgr, (nw, nh))
        canvas = np.full((self.input_size, self.input_size, 3), 114, dtype=np.uint8)
        dw = (self.input_size - nw) // 2
        dh = (self.input_size - nh) // 2
        canvas[dh:dh + nh, dw:dw + nw] = resized
        blob = canvas[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
        blob = np.expand_dims(blob, 0)
        outputs = self.session.run(None, {self.input_name: blob})
        pred = outputs[0]
        if pred.ndim == 3:
            pred = pred[0]
        if pred.shape[0] < pred.shape[1]:
            pred = pred.T
        if pred.shape[1] < 5:
            return []
        boxes = pred[:, :4].astype(np.float32)
        scores = pred[:, 4:].astype(np.float32)
        class_ids = np.argmax(scores, axis=1)
        confs = scores[np.arange(len(scores)), class_ids]
        mask = confs >= self.conf_thres
        boxes = boxes[mask]
        class_ids = class_ids[mask]
        confs = confs[mask]
        if len(boxes) == 0:
            return []
        xyxy = np.empty_like(boxes)
        xyxy[:, 0] = boxes[:, 0] - boxes[:, 2] / 2
        xyxy[:, 1] = boxes[:, 1] - boxes[:, 3] / 2
        xyxy[:, 2] = boxes[:, 0] + boxes[:, 2] / 2
        xyxy[:, 3] = boxes[:, 1] + boxes[:, 3] / 2
        xyxy[:, [0, 2]] = (xyxy[:, [0, 2]] - dw) / scale
        xyxy[:, [1, 3]] = (xyxy[:, [1, 3]] - dh) / scale
        keep = _nms(xyxy, confs, self.nms_thres)
        xyxy = xyxy[keep]
        class_ids = class_ids[keep]
        confs = confs[keep]
        results: list[dict[str, Any]] = []
        for box, cid, conf in zip(xyxy.tolist(), class_ids.tolist(), confs.tolist()):
            class_name = CLASS_NAMES[cid] if 0 <= cid < len(CLASS_NAMES) else str(cid)
            results.append({
                "bbox": [float(v) for v in box],
                "class_id": int(cid),
                "class_name": class_name,
                "confidence": float(conf),
            })
        return results


def _nms(boxes: np.ndarray, scores: np.ndarray, thres: float) -> list[int]:
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        ovr = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        inds = np.where(ovr <= thres)[0]
        order = order[inds + 1]
    return keep


def _hex_to_bgr(value: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return default
    try:
        r = int(text[0:2], 16)
        g = int(text[2:4], 16)
        b = int(text[4:6], 16)
        return (b, g, r)
    except ValueError:
        return default


def render_inference_image(
    image_bgr: np.ndarray,
    detections: list[dict[str, Any]],
    recognition_text: str,
    *,
    draw_boxes: bool = True,
    draw_recognition: bool = True,
    recognition_color: str = "#FFD700",
    box_color_green: str = "#00FF00",
    box_color_red: str = "#FF0000",
    line_width: int = 2,
    draw_pointName: bool = False,
    point_name: str = "",
    point_name_color: str = "#57d38c",
    pointName_position: str = "top_left",
) -> np.ndarray:
    """在图像上绘制检测框和识别文本（中文用 PIL 渲染）。

    draw_boxes 只控制「框线」这一层：关掉框线时，识别文字与点位名照常绘制，
    避免出现“关闭画框连带所有文字一起消失”的观感问题。
    """
    output = image_bgr.copy()
    green = _hex_to_bgr(box_color_green, (0, 255, 0))
    red = _hex_to_bgr(box_color_red, (0, 0, 255))
    recog_bgr = _hex_to_bgr(recognition_color, (0, 215, 255))
    pname_bgr = _hex_to_bgr(point_name_color, (140, 211, 87))
    lw = max(1, int(line_width))
    valid = []
    for det in detections:
        bbox = det.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x1, y1, x2, y2 = [int(round(v)) for v in bbox]
        class_name = str(det.get("class_name") or "")
        if class_name == "green_frame":
            color = green
        elif class_name == "red_frame":
            color = red
        else:
            color = (0, 255, 0)
        if draw_boxes:
            cv2.rectangle(output, (x1, y1), (x2, y2), color, lw)
        # 即使不画框，也要登记框位置作为文字锚点
        valid.append((x1, y1, x2, y2))
    if (draw_recognition and recognition_text and valid) or (draw_pointName and point_name and valid):
        pil_image = Image.fromarray(cv2.cvtColor(output, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(pil_image)
        font_path = _find_chinese_font()
        try:
            font = ImageFont.truetype(font_path, 28) if font_path else ImageFont.load_default()
        except Exception:
            font = ImageFont.load_default()
        r, g, b = recog_bgr[2], recog_bgr[1], recog_bgr[0]
        pr, pg, pb = pname_bgr[2], pname_bgr[1], pname_bgr[0]

        for (x1, y1, x2, y2) in valid:
            recog_w = 0
            # 画 recognition（顶部）
            if draw_recognition and recognition_text:
                text = str(recognition_text)
                try:
                    bbox_text = draw.textbbox((0, 0), text, font=font)
                    recog_w = bbox_text[2] - bbox_text[0]
                    th = bbox_text[3] - bbox_text[1]
                except Exception:
                    recog_w, th = len(text) * 20, 30
                text_x = max(0, x1)
                text_y = y1 + 4  # 框内顶部
                for dx in (-2, -1, 0, 1, 2):
                    for dy in (-2, -1, 0, 1, 2):
                        if dx == 0 and dy == 0:
                            continue
                        draw.text((text_x + dx, text_y + dy), text, font=font, fill=(0, 0, 0))
                draw.text((text_x, text_y), text, font=font, fill=(r, g, b))

            # 画 point_name（根据配置决定位置）
            if draw_pointName and point_name:
                text = str(point_name)
                try:
                    bbox_text = draw.textbbox((0, 0), text, font=font)
                    pname_w = bbox_text[2] - bbox_text[0]
                    th = bbox_text[3] - bbox_text[1]
                except Exception:
                    pname_w, th = len(text) * 20, 30

                if pointName_position == "bottom_left":
                    text_x = max(0, x1)
                    text_y = max(y1, y2 - th - 4)
                elif pointName_position == "top_right":
                    text_x = max(0, x2 - pname_w - 4)
                    text_y = y1 + 4
                else: # "top_left" (默认: recognition 后面空两格)
                    text_x = max(0, x1)
                    text_y = y1 + 4
                    if draw_recognition and recognition_text and recog_w > 0:
                        text_x += recog_w + 30

                for dx in (-2, -1, 0, 1, 2):
                    for dy in (-2, -1, 0, 1, 2):
                        if dx == 0 and dy == 0:
                            continue
                        draw.text((text_x + dx, text_y + dy), text, font=font, fill=(0, 0, 0))
                draw.text((text_x, text_y), text, font=font, fill=(pr, pg, pb))

        output = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    return output
