"""本地推理适配器测试。

这些测试只覆盖本地新增代码的稳定契约，不启动服务器部署路径，
也不依赖 ``tests/test_algo`` 中需要远程测试服务器和服务器模型目录的
测试数据。
"""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from local_inference import LocalInferenceEngine
from local_inference.engine import ModelCandidate
from local_inference.engine import LocalInferenceError
from local_inference.engine import _normalise_path
from local_web.server import RequestHandler
import portal_bridge


ROOT = Path(__file__).resolve().parents[1]


def make_engine() -> LocalInferenceEngine:
    """创建使用仓库默认描述文件和模型目录的本地引擎。"""
    return LocalInferenceEngine(root_dir=ROOT, device="cpu")


def make_candidate(path: Path, relative_path: str | None = None) -> ModelCandidate:
    """构造不需要真实权重内容的模型候选。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    return ModelCandidate(
        name=path.name,
        relative_path=relative_path or path.name,
        absolute_path=path,
        size=path.stat().st_size,
        suffix=path.suffix,
    )


def test_normalise_path_strips_windows_extended_prefixes():
    """Third-party loaders receive regular drive/UNC paths, not ``\\?\\`` paths."""
    drive_path = _normalise_path(r"\\?\D:\Code\18.algorithm-web\model\weights.pt")
    unc_path = _normalise_path(r"\\?\UNC\server\share\weights.pt")

    assert str(drive_path).replace("\\", "/") == (
        "D:/Code/18.algorithm-web/model/weights.pt"
    )
    assert str(unc_path).replace("\\", "/") == "//server/share/weights.pt"
    assert drive_path.suffix == ".pt"
    assert unc_path.suffix == ".pt"


def make_box(class_id: int, confidence: float, coordinates: list[float]):
    """构造足够模拟 Ultralytics Boxes 的最小测试对象。"""
    return SimpleNamespace(
        cls=SimpleNamespace(item=lambda: class_id),
        conf=SimpleNamespace(item=lambda: confidence),
        xyxy=np.asarray([coordinates], dtype=float),
    )


class FakeBoxes:
    """模拟可被 ``raw_result.boxes.cpu()`` 使用的检测框集合。"""

    def __init__(self, boxes):
        self._boxes = boxes

    def cpu(self):
        return self

    def __len__(self):
        return len(self._boxes)

    def __iter__(self):
        return iter(self._boxes)


def test_roi_accepts_web_and_server_shapes():
    """ROI 同时兼容网页四元组和原服务器八点坐标格式。"""
    engine = make_engine()
    assert engine._normalise_roi([30, 40, 10, 20], 100, 80) == [10, 20, 30, 40]
    assert engine._normalise_roi(
        {"points": [30, 40, 0, 0, 10, 20, 0, 0]}, 100, 80
    ) == [10, 20, 30, 40]
    assert engine._normalise_roi(
        [{"type": "rectangle", "points": [3, 4, 0, 0, 30, 40, 0, 0]}],
        100,
        80,
    ) == [3, 4, 30, 40]


def test_roi_is_clipped_and_rejects_tiny_area():
    """ROI 坐标会裁剪到图像内，过小区域会给出明确错误。"""
    engine = make_engine()
    assert engine._normalise_roi([-10, -2, 110, 90], 100, 80) == [0, 0, 100, 80]
    with pytest.raises(LocalInferenceError, match="太小"):
        engine._normalise_roi([1, 1, 2, 2], 100, 80)


def test_model_discovery_and_ability_catalog():
    """描述文件能力目录和本地模型扫描结果可正常生成。"""
    engine = make_engine()
    models = engine.discover_models()
    assert models
    assert models[0].absolute_path.suffix == ".pt"
    catalog = engine.ability_catalog()
    assert catalog["entries"]
    ids = {entry["id"] for entry in catalog["entries"]}
    assert {"light_pgdzsd_mn", "meter_byq_yw"} <= ids
    assert catalog["recommended_ability"]


def test_portal_bridge_selects_latest_dated_model(tmp_path):
    """自动映射多命中时优先选择文件名后缀日期最新的权重。"""
    old = make_candidate(tmp_path / "a.at-det-pg.m-yolov8det-pg+20260901.1.pt")
    latest = make_candidate(tmp_path / "b.at-det-pg.m-yolov8det-pg+20260912.71.pt")
    undated = make_candidate(tmp_path / "c.at-det-pg.m-yolov8det-pg.pt")
    assert portal_bridge.select_latest_model([undated, old, latest]) == latest


def test_portal_bridge_auto_mapping_compares_native_and_imported_models(tmp_path):
    """自动选择会合并通用目录和当前用户导入目录，再按版本取最新。"""
    native = make_candidate(
        tmp_path / "model" / "x.at-det-isolator.m-yolov8det-isolator+20260908.21.pt",
        "model/x.at-det-isolator.m-yolov8det-isolator+20260908.21.pt",
    )
    imported = make_candidate(
        tmp_path
        / "sources"
        / "temp"
        / "u1"
        / "x.at-det-isolator.m-yolov8det-isolator+20260906.21.pt",
        "sources/temp/u1/x.at-det-isolator.m-yolov8det-isolator+20260906.21.pt",
    )
    assert (
        portal_bridge.latest_model_for_substring(
            [imported, native], "at-det-isolator"
        )
        == native
    )

    native_ocr = make_candidate(
        tmp_path
        / "model"
        / "x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260901.58.pt",
        "model/x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260901.58.pt",
    )
    imported_ocr = make_candidate(
        tmp_path
        / "sources"
        / "temp"
        / "u1"
        / "x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260911.58.pt",
        "sources/temp/u1/x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260911.58.pt",
    )
    assert (
        portal_bridge.latest_model_for_substring(
            [native_ocr, imported_ocr], "at-dm-common-paddleocr"
        )
        == imported_ocr
    )


def test_portal_bridge_chain_uses_latest_dependency_from_both_directories(tmp_path):
    """最终 OCR 模型来自导入目录时，前置分割模型仍从两目录补齐最新版本。"""
    current = make_engine()
    final = make_candidate(
        tmp_path
        / "sources"
        / "temp"
        / "u1"
        / "x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260911.58.pt",
        "sources/temp/u1/x.at-dm-common-paddleocr.m-dm-ocr-meter-common-paddleocr+20260911.58.pt",
    )
    dependency = make_candidate(
        tmp_path
        / "model"
        / "x.at-dm-common.m-dm-seg-meter-common+20260904.55.pt",
        "model/x.at-dm-common.m-dm-seg-meter-common+20260904.55.pt",
    )
    portal_bridge.selected_ability(current, "meter_digital_led", final.name)
    overrides = portal_bridge.chain_overrides(
        current,
        "__portal_ocr__",
        final.relative_path,
        [final, dependency],
    )
    assert overrides == {"1": dependency.relative_path, "2": final.relative_path}


def test_portal_bridge_model_display_name_prefers_version_only(tmp_path):
    """自动模式模型选项优先显示版本时间，无版本时显示匹配到的模型字符串。"""
    dated = make_candidate(
        tmp_path
        / "E.at-det-pg.m-yolov8det-pg+20260912.71.pt"
    )
    undated = make_candidate(tmp_path / "E.at-det-pg.m-yolov8det-pg.pt")
    assert portal_bridge.model_display_name(dated) == "20260912.71"
    assert portal_bridge.model_display_name(undated) == "at-det-pg.m"


def test_portal_bridge_hides_chain_intermediate_models(tmp_path):
    """目录返回给网页的模型列表不包含配置链路里的中间模型。"""
    meter = make_candidate(
        tmp_path / "x.at-pmcnc-single.m-pmcnc-pose-meter-single+20260906.53.pt"
    )
    pointer = make_candidate(
        tmp_path / "x.at-pmcnc-single.m-pmcnc-pose-pointer-single+20260906.54.pt"
    )
    marks = make_candidate(
        tmp_path / "x.at-pmcnc-single.m-pmcnc-pose-marks-single+20260912.59.pt"
    )
    names = {
        candidate.name
        for candidate in portal_bridge.selectable_model_candidates([meter, pointer, marks])
    }
    assert meter.name not in names
    assert pointer.name not in names
    assert marks.name in names


def test_detection_extraction_uses_model_names_and_descriptor_filters():
    """检测结果使用模型类别名，并遵循能力的类别筛选和翻译配置。"""
    engine = make_engine()
    raw = SimpleNamespace(
        boxes=FakeBoxes(
            [
                make_box(0, 0.91, [10, 20, 40, 60]),
                make_box(7, 0.88, [50, 60, 90, 100]),
            ]
        ),
        names={0: "dzsd_m", 7: "kgg_ybh"},
    )
    ability = {
        "select_cls": ["dzsd_m"],
        "trans_cls": {"dzsd_m": "指示灯灭"},
    }
    stage = {"cls_names": {0: "wrong_descriptor_name"}}
    detections, raw_count = engine._extract_detections(raw, (100, 200), ability, stage)
    assert raw_count == 2
    assert len(detections) == 1
    assert detections[0]["class_name"] == "dzsd_m"
    assert detections[0]["display_name"] == "指示灯灭"
    assert detections[0]["bbox"] == [110, 220, 140, 260]


def test_src_chain_available_for_descriptor_abilities():
    """描述文件里的能力在本地都能定位到 src/base 与 src/algorithm。"""
    engine = make_engine()
    catalog = engine.ability_catalog()
    entries = {entry["id"]: entry for entry in catalog["entries"]}
    entry = entries["light_pgdzsd_mn"]
    assert entry["source_chain"] is True
    assert entry["supported"] is True
    assert entry["stages"][0]["executor"] == "src"
    assert entry["stages"][0]["patch"] == "light_pgzsd"
    multi = entries["meter_byq_yw"]
    assert [stage["patch"] for stage in multi["stages"]] == [
        "meter_p1",
        "meter_p2",
        "meter_p3_yw",
    ]


def test_src_chain_binds_base_and_patch_modules(tmp_path):
    """src 调用链按描述文件加载基类并把 patch_* 绑定为 infer。"""
    engine = make_engine()
    stage = {"base": "base_yolo", "patch": "light_pgzsd", "param": "demo"}
    name = engine._src_base_module_name(stage, Path("demo.pt"))
    assert name == "base_yolo_nv"
    assert engine._src_base_module_name(stage, Path("demo.om")) == "base_yolo_om"
    assert engine._src_patch_module_name(stage) == "light_pgzsd"
    module = engine._import_src_module("light_pgzsd")
    assert callable(getattr(module, "patch_infer", None))


def test_src_prv_config_matches_project_contract():
    """prv_config 补齐原脚本直接索引的 descriptor 与 params 字段。"""
    engine = make_engine()
    ability = engine._abilities["meter_byq_yw"]
    config = engine._build_prv_config(
        "meter_byq_yw",
        ability,
        [10, 20, 300, 400],
        {
            "points": [{"id": "m1", "x": 5, "y": 6, "value": 12.5}],
            "boxes": [],
            "box_adjustments": [],
        },
        {"conf": 0.4},
    )
    assert all(isinstance(key, int) for key in config["descriptor"]["pipeline"])
    assert config["descriptor"]["conf"] == 0.4
    params = config["params"]["meter_byq_yw"]
    assert params["roi"][0]["points"] == [10, 20, 0, 0, 300, 400, 0, 0]
    assert params["marks"] == [{"value": 12.5, "point": [5, 6]}]


def test_src_stage_state_and_empty_semantics():
    """EMPTY 结果按服务器语义中断流水线且不计入检测列表。"""
    engine = make_engine()
    result_types = engine._load_src_result_types()
    assert result_types is not None
    result_type, state_type, box_type = result_types
    empty_result = result_type(
        state=state_type.EMPTY,
        box_result=box_type(0, "", (0, 0), (10, 10), 1.0),
        prompt_str="正常",
        related_image="",
    )
    assert engine._src_stage_state([empty_result], state_type) == "empty"
    assert engine._src_result_objects([empty_result], result_type) == [empty_result]
    assert engine._src_result_objects(["not-a-result"], result_type) == []


def test_image_decoder_accepts_data_url():
    """网页接口可以解码标准图片 Data URL。"""
    image = np.zeros((8, 9, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    data_url = "data:image/png;base64," + base64.b64encode(encoded).decode("ascii")
    decoded = RequestHandler._decode_image(data_url)
    assert decoded.shape == (8, 9, 3)


def test_helpers_normalize_points_boxes_and_adjustments():
    """网页辅助信息会被规范化为可供流水线消费的结构。"""
    engine = make_engine()
    helpers = engine._normalise_helpers(
        {
            "points": [{"name": "center_pointer", "x": 4, "y": 5, "value": 10}],
            "boxes": [
                {
                    "id": "meter",
                    "bbox": [1, 2, 9, 10],
                    "stage": 2,
                }
            ],
            "box_adjustments": [
                {"stage": 1, "index": 0, "dx": 1, "dy": 2}
            ],
        },
        20,
        20,
    )
    assert helpers["points"] == [
        {"id": "center_pointer", "x": 4, "y": 5, "value": 10}
    ]
    assert helpers["boxes"][0]["bbox"] == [1, 2, 9, 10]
    assert helpers["boxes"][0]["stage"] == 2
    assert helpers["box_adjustments"][0]["dx"] == 1


def test_helpers_update_detection_geometry_and_manual_parent():
    """框修正、标定点和人工框会改变后续阶段可见的上下文。"""
    engine = make_engine()
    helpers = {
        "points": [{"id": "center_pointer", "x": 15, "y": 16}],
        "boxes": [
            {
                "id": "manual",
                "bbox": [20, 20, 40, 40],
                "class_name": "meter",
                "stage": 2,
                "use_as_parent": True,
            }
        ],
        "box_adjustments": [
            {"stage": 1, "index": 0, "dx": 2, "dy": 3}
        ],
    }
    detections = [
        {
            "class_name": "meter",
            "display_name": "meter",
            "bbox": [1, 2, 11, 12],
            "center": [6, 7],
            "confidence": 0.9,
        }
    ]
    adjusted = engine._apply_box_adjustments(detections, helpers, 1, 100, 100)
    adjusted = engine._apply_point_helpers(
        adjusted,
        helpers,
        1,
        {"kpt_names": ["center_pointer"]},
    )
    assert adjusted[0]["bbox"] == [3, 5, 13, 15]
    assert adjusted[0]["center"] == [15, 16]
    assert adjusted[0]["keypoints"]["center_pointer"]["manual"] is True
    parents = engine._manual_parent_boxes(helpers, 2)
    assert parents[0]["bbox"] == [20, 20, 40, 40]
    assert parents[0]["manual"] is True


def test_meter_interpolation_uses_calibration_points():
    """连续表计可用人工刻度点将指针角度换算为数值。"""
    engine = make_engine()
    value = engine._calculate_meter_value(
        (50, 50),
        (100, 50),
        [
            {"id": "1", "point": [100, 50], "value": 0},
            {"id": "2", "point": [50, 0], "value": 10},
        ],
        {},
        [],
    )
    assert value is not None
    assert value[0] == 0


def test_catalog_exposes_stage_executors_and_return_keys():
    """能力目录将多段执行器和阶段字段暴露给网页。"""
    engine = make_engine()
    catalog = engine.ability_catalog()
    entry = next(
        item for item in catalog["entries"] if item["id"] == "meter_digital_xl_lastA"
    )
    # 描述文件声明了 crop_by_roi，且第二阶段是 PaddleOCR 脚本。
    assert entry["stages"][0]["pre_process"] == ["crop_by_roi"]
    assert entry["stages"][1]["patch"] == "meter_digit_p2"
    assert entry["stages"][1]["base"] == "base_ppocr"
    assert entry["stages"][1]["executor"] == "src"
