"""「错」与三状态（偏移/模糊/遮掩）互斥：判定为错误即自动清空原因。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import interactive_mode  # noqa: E402
from interactive_mode import (  # noqa: E402
    DEFAULT_WEB_HOTKEYS,
    HTML_PAGE,
    ReviewSession,
    ReviewSessionOptions,
)

ALGO = "algo"


def build_session(root: Path) -> ReviewSession:
    accuracy = {
        "stationName": "墨香光伏",
        "data": {
            "stationName": "墨香光伏",
            "statistic": [
                {
                    "algoType": ALGO,
                    "imagesData": [
                        {"pointCode": "p1", "imageName": "a.jpg", "recognition": "alpha", "auditStatus": 0},
                        {"pointCode": "p2", "imageName": "b.jpg", "recognition": "beta", "auditStatus": 0},
                        {"pointCode": "p3", "imageName": "c.jpg", "recognition": "gamma", "auditStatus": 0},
                    ],
                }
            ],
        },
    }
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(accuracy))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", "{}")
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            archive.writestr(f"image/{ALGO}/{name}", b"image")

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)

    options = ReviewSessionOptions(
        config_path=ROOT / "config-1.yaml",
        database_path=None,
        state_dir=None,
        source_package=None,
        save_problem_images=True,
        show_algorithm_diff_in_report=False,
        recognition_red_keywords=[],
        point_name_red_keywords=[],
        point_name_end_open=False,
        point_name_end_characters=0,
        point_name_end_character_color="",
        default_zoom=1.0,
        auto_click_times_ms=[1000],
        show_auto_click=False,
        show_mark_all_correct=False,
        show_mark_same_recognition=False,
        exit_after_export=False,
        web_hotkeys=DEFAULT_WEB_HOTKEYS.copy(),
        newkeywords=[],
        default_wrong_keywords=[],
        default_problem_keywords=[],
        extra_xlsx_recognition_enabled=False,
        extra_xlsx_recognition_keywords=[],
        show_algorithm_normal=False,
        checklist_image_width_enabled=False,
        algo_type_labels={},
        solution_rules=[],
        solution_options=[],
        responsible_rules=[],
        review_snapshot_enabled=True,
    )
    return ReviewSession(package, root / "output", root / "session", **options.session_kwargs())


def items(session: ReviewSession) -> list[dict]:
    return session.accuracy["data"]["statistic"][0]["imagesData"]


class AbnormalScopeTest(unittest.TestCase):
    def test_mark_wrong_clears_reason(self) -> None:
        """已绑定「偏移」的点位再判定为「错(2)」，原因自动清空。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            session = build_session(Path(temp_name))
            items(session)[0].update({"auditStatus": 3, "abnormal_type": "偏移"})

            session.mark(ALGO, 0, 2, advance=False)

            self.assertEqual(items(session)[0]["auditStatus"], 2)
            self.assertNotIn("abnormal_type", items(session)[0])
            # 前端拿到的 state 里也不应带三状态
            self.assertNotIn("abnormal_type", session.state()["categories"][0]["images"][0])

    def test_mark_problem_keeps_reason(self) -> None:
        """问题图片(3) 与三状态共存：标记为问题图片时原因保留。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            session = build_session(Path(temp_name))
            items(session)[1].update({"auditStatus": 2, "abnormal_type": "模糊"})

            session.mark(ALGO, 1, 3, advance=False)

            self.assertEqual(items(session)[1]["auditStatus"], 3)

    def test_mark_same_recognition_wrong_clears_reason(self) -> None:
        """批量把同类识别结果标记为「错」时，同样清空三状态。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            session = build_session(Path(temp_name))
            # 未确认 + 已绑原因（快捷键切原因路径）→ 批量判错后原因被清
            items(session)[0].update({"auditStatus": 0, "abnormal_type": "遮掩"})
            items(session)[1].update({"auditStatus": 0, "abnormal_type": "偏移"})

            session.mark_same_recognition(ALGO, "alpha", 2)

            self.assertNotIn("abnormal_type", items(session)[0])
            self.assertEqual(items(session)[0]["auditStatus"], 2)
            self.assertEqual(items(session)[1]["abnormal_type"], "偏移")

    def test_mark_abnormal_wrong_status_rejects_reason(self) -> None:
        """显式传 auditStatus=2 时不再绑定原因（错误的点位不属于三状态）。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            session = build_session(Path(temp_name))
            session.mark_abnormal(ALGO, 2, "偏移", advance=False, audit_status=2)

            self.assertEqual(items(session)[2]["auditStatus"], 2)
            self.assertNotIn("abnormal_type", items(session)[2])

    def test_restore_cleans_legacy_wrong_reason_combo(self) -> None:
        """历史会话里「错 + 偏移」的脏组合，重开会话时被清理。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            root = Path(temp_name)
            session = build_session(root)
            items(session)[0].update({"auditStatus": 2, "abnormal_type": "偏移"})
            items(session)[1].update({"auditStatus": 3, "abnormal_type": "模糊"})
            session._persist_state()

            restored = build_session(root)

            self.assertNotIn("abnormal_type", items(restored)[0])
            self.assertEqual(items(restored)[0]["auditStatus"], 2)
            self.assertEqual(items(restored)[1]["abnormal_type"], "模糊")

    def test_auto_offset_skips_wrong_status(self) -> None:
        """自动补「偏移」只作用于问题图片(3)，不再落到「错(2)」上。"""
        with tempfile.TemporaryDirectory(prefix="abn_scope_") as temp_name:
            session = build_session(Path(temp_name))
            items(session)[0]["auditStatus"] = 2
            items(session)[1]["auditStatus"] = 3
            session.auto_offset_threshold = 0.5
            session._lookup_detail_record = lambda algo_type, image_name: {"ok": True}
            original = interactive_mode._detail_iou_for_record
            interactive_mode._detail_iou_for_record = lambda record, algo_type: (0.1, False, False)
            try:
                session._apply_auto_abnormal()
            finally:
                interactive_mode._detail_iou_for_record = original

            self.assertNotIn("abnormal_type", items(session)[0])
            self.assertEqual(items(session)[1]["abnormal_type"], "偏移")

    def test_page_clears_reason_on_wrong(self) -> None:
        """前端判错时立即清空三状态，且「未处理异常」只针对问题图片。"""
        self.assertIn("if (auditStatus !== 3)", HTML_PAGE)
        self.assertIn("it.auditStatus === 3 && !it.abnormal_type", HTML_PAGE)


if __name__ == "__main__":
    unittest.main()
