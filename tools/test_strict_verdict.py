"""严格判定的回归测试：map@50 + 小pt模型 + agent 一致性。"""
from __future__ import annotations

import pytest

from strict_verdict import bbox, decide_strict, iou, norm_value, value_semantics


def test_bbox_supports_three_shapes():
    assert bbox([{"x": 1037, "y": 529}, {"x": 1082, "y": 568}]) == (1037, 529, 1082, 568)
    assert bbox([[1037, 529], [1082, 529], [1082, 568], [1037, 568]]) == (1037, 529, 1082, 568)
    assert bbox([1070, 441, 1014, 699, 1113, 742, 1233, 575]) == (1014, 441, 1233, 742)


def test_iou_half_overlap():
    assert iou((0, 0, 10, 10), (5, 5, 15, 15)) == pytest.approx(1.0 / 7)
    assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert iou(None, (0, 0, 1, 1)) is None


def test_norm_value_strips_leading_zeros():
    assert norm_value("003") == norm_value("3") == "3"
    assert norm_value(" 0.34 ") == "0.34"
    assert norm_value("正常") == "正常"


def test_meter_small_pt_consistent_is_accurate():
    rec = {
        "algo_type": "meter_digital_blqgl",
        "results": [{"value": "3", "desc": "避雷器滚轮计数器读数: 3", "conf": 0.875,
                     "pos": [{"areas": [{"x": 1037, "y": 529}, {"x": 1082, "y": 568}]}]}],
        "targets": [{"name": "3", "conf": 0.875,
                     "box": [[1037, 529], [1082, 529], [1082, 568], [1037, 568]]}],
        "areas": [],
    }
    out = decide_strict(rec, "meter_digital_blqgl", "蔚门二线C相避雷器放电计数器读数",
                        agent_status=1)
    assert out["status"] == 1
    assert "小pt目标框代理" in out["map50"]
    assert "结果一致" in out["small_pt"]
    assert "与小pt模型一致" in out["consistency"]


def test_calibration_box_mismatch_is_incorrect():
    rec = {
        "algo_type": "meter_yzty_dw",
        "results": [{"value": "12", "desc": "有载调压档位表读数: 12", "conf": 0.86,
                     "pos": [{"areas": [{"x": 242, "y": 9}, {"x": 273, "y": 33}]}]}],
        "targets": [],
        "areas": [[[711, 239], [1082, 240], [1138, 414], [1156, 569], [1007, 691]]],
    }
    out = decide_strict(rec, "meter_yzty_dw", "1#主变C相机构箱档位读数", agent_status=1)
    assert out["status"] == 2
    assert out["reason"] == "BOX_M50"
    assert "已按模型结论降级" in out["consistency"]


def test_no_reference_is_pending_not_accurate():
    rec = {
        "algo_type": "meter_ct_pt",
        "results": [{"value": "0.34", "desc": "CT_PT油位窗读数: hgq_ywc", "conf": 0.58,
                     "pos": [{"areas": [{"x": 965, "y": 299}, {"x": 1107, "y": 855}]}]}],
        "targets": [],
        "areas": [],
    }
    out = decide_strict(rec, "meter_ct_pt", "66kV1号主变压器601电压互感器B相油位表读数")
    assert out["reason"] == "LOW_CONF"  # 低置信优先于无参考
    rec["results"][0]["conf"] = 0.9
    out = decide_strict(rec, "meter_ct_pt", "测试点位")
    assert out["status"] == 0
    assert out["reason"] == "NO_REFERENCE"


def test_no_result_is_problem_image():
    out = decide_strict({"results": [], "areas": [], "targets": []}, "switch_fh_wz", "测试点位")
    assert out["status"] == 3
    assert out["reason"] == "NO_RESULT"


def test_agent_negative_verdict_is_primary():
    """agent 原判问题图片/不准确时，即使小pt代理框与结果一致也不得升级为准确。"""
    rec = {
        "algo_type": "meter_digital_blqgl",
        "results": [{"value": "7", "desc": "避雷器滚轮计数器读数: 7", "conf": 0.83,
                     "pos": [{"areas": [{"x": 995, "y": 623}, {"x": 1050, "y": 672}]}]}],
        "targets": [{"name": "7", "conf": 0.83,
                     "box": [[995, 623], [1050, 623], [1050, 672], [995, 672]]}],
        "areas": [],
    }
    out = decide_strict(rec, "meter_digital_blqgl", "门头沟避雷器放电计数器读数",
                        agent_status=3)
    assert out["status"] == 3
    assert out["reason"] == "AGENT_PROBLEM"
    assert "第一依据" in out["consistency"]
    assert "不覆盖agent判定" in out["consistency"]

    out = decide_strict(rec, "meter_digital_blqgl", "门头沟避雷器放电计数器读数",
                        agent_status=2)
    assert out["status"] == 2
    assert out["reason"] == "AGENT_INCORRECT"


def test_numeric_codes_decode_to_small_pt_labels():
    targets = [{"idx": "1", "name": "亮绿灯"}, {"idx": "2", "name": "指示灯灭"}]
    assert value_semantics('{"1": "3", "2": "1"}', targets) == {"亮绿灯", "指示灯灭"}
    assert value_semantics("3", [{"name": "向上"}]) == {"向上"}


def test_full_frame_normal_skips_map50():
    rec = {
        "algo_type": "all_qxsb",
        "results": [{"value": "0", "desc": "正常", "conf": 1.0,
                     "pos": [{"areas": [{"x": 0, "y": 0}, {"x": 1920, "y": 1080}]}]}],
        "areas": [[[100, 100], [400, 100], [400, 400], [100, 400]]],
        "targets": [{"name": "正常", "conf": 1.0,
                     "box": [[100, 100], [400, 100], [400, 400], [100, 400]]}],
        "result_text": "正常",
    }
    out = decide_strict(rec, "all_qxsb", "外观检查", agent_status=0)
    assert out["status"] == 1
    assert "全图正常判定" in out["map50"]


def test_containment_in_loose_roi_is_valid():
    rec = {
        "algo_type": "switch_pgxnbs_p",
        "results": [{"value": "4", "desc": "屏柜旋钮把手状态: 左上", "conf": 0.89,
                     "pos": [{"areas": [{"x": 810, "y": 398}, {"x": 1008, "y": 602}]}]}],
        "areas": [[[745, 390], [1075, 390], [1075, 644], [745, 644]]],
        "targets": [{"name": "左上", "conf": 0.89,
                     "box": [[810, 398], [1008, 398], [1008, 602], [810, 602]]}],
        "result_text": "屏柜旋钮把手状态: 左上",
    }
    out = decide_strict(rec, "switch_pgxnbs_p", "旋钮把手", agent_status=0)
    assert out["status"] == 1
    assert "包含于标定框" in out["map50"]


def test_agent_accurate_without_reference_is_pending():
    rec = {
        "results": [{"value": "8", "desc": "读数: 8", "conf": 0.92,
                     "pos": [{"areas": [{"x": 10, "y": 10}, {"x": 60, "y": 60}]}]}],
        "targets": [], "areas": [],
    }
    out = decide_strict(rec, "meter_digital_blqgl", "测试点位", agent_status=1)
    assert out["status"] == 0
    assert out["reason"] == "NO_REFERENCE"
