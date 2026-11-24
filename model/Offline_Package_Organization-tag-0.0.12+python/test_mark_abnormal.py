"""标注页「偏移/模糊/遮掩」一键判定为问题图片的行为测试。"""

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

from interactive_mode import (  # noqa: E402
    DEFAULT_WEB_HOTKEYS,
    ReviewSession,
    ReviewSessionOptions,
)


def build_session(root: Path) -> ReviewSession:
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    accuracy = {
        "data": {
            "stationSN": "E2026070071-999",
            "statistic": [
                {
                    "algoType": "algo",
                    "imagesData": [
                        {"pointCode": "p1", "imageName": "a.jpg", "recognition": "alpha", "auditStatus": 0},
                        {"pointCode": "p2", "imageName": "b.jpg", "recognition": "beta", "auditStatus": 0},
                        {"pointCode": "p3", "imageName": "c.jpg", "recognition": "gamma", "auditStatus": 0},
                    ],
                }
            ],
        }
    }
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(accuracy))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", "{}")
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            archive.writestr(f"image/algo/{name}", b"image")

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
    )
    return ReviewSession(package, root / "output", root / "session", **options.session_kwargs())


def items(session: ReviewSession) -> list[dict]:
    return session.accuracy["data"]["statistic"][0]["imagesData"]


class MarkAbnormalTest(unittest.TestCase):
    def test_click_reason_marks_problem_and_advances(self) -> None:
        """点击「模糊」：判定为问题图片(3) + 绑定原因 + 自动跳转下一个。"""
        with tempfile.TemporaryDirectory(prefix="mark_abnormal_") as temp_name:
            session = build_session(Path(temp_name))
            session.mark_abnormal("algo", 0, "模糊", advance=True, audit_status=3)

            first = items(session)[0]
            self.assertEqual(first["auditStatus"], 3)
            self.assertEqual(first["abnormal_type"], "模糊")
            self.assertEqual(session.image_index, 1)
            self.assertEqual(session.state()["categories"][0]["images"][0]["abnormal_type"], "模糊")

    def test_click_reason_from_correct_status(self) -> None:
        """原本「对(1)」的点位，点「遮掩」后也会被判定为问题图片(3)。"""
        with tempfile.TemporaryDirectory(prefix="mark_abnormal_") as temp_name:
            session = build_session(Path(temp_name))
            items(session)[1]["auditStatus"] = 1
            session.mark_abnormal("algo", 1, "遮掩", advance=False, audit_status=3)
            self.assertEqual(items(session)[1]["auditStatus"], 3)
            self.assertEqual(items(session)[1]["abnormal_type"], "遮掩")

    def test_hotkey_path_keeps_status(self) -> None:
        """快捷键切原因（不传 auditStatus）时不改标注状态。"""
        with tempfile.TemporaryDirectory(prefix="mark_abnormal_") as temp_name:
            session = build_session(Path(temp_name))
            session.mark_abnormal("algo", 2, "偏移")
            self.assertEqual(items(session)[2]["auditStatus"], 0)
            self.assertEqual(items(session)[2]["abnormal_type"], "偏移")

    def test_clear_reason_keeps_status(self) -> None:
        """再点一次已绑定原因 = 解除绑定，状态保持问题图片，不跳转。"""
        with tempfile.TemporaryDirectory(prefix="mark_abnormal_") as temp_name:
            session = build_session(Path(temp_name))
            session.mark_abnormal("algo", 0, "偏移", advance=False, audit_status=3)
            session.mark_abnormal("algo", 0, "", advance=False)
            self.assertEqual(items(session)[0]["auditStatus"], 3)
            self.assertNotIn("abnormal_type", items(session)[0])
            self.assertEqual(session.image_index, 0)

    def test_mistake_reason_is_problem_image(self) -> None:
        """第四个原因「失误」（人为操作失误）与其余三个完全同级：判定问题图片(3)。"""
        with tempfile.TemporaryDirectory(prefix="mark_abnormal_") as temp_name:
            session = build_session(Path(temp_name))
            session.mark_abnormal("algo", 0, "失误", advance=True, audit_status=3)
            first = items(session)[0]
            self.assertEqual(first["auditStatus"], 3)
            self.assertEqual(first["abnormal_type"], "失误")
            self.assertEqual(session.image_index, 1)


if __name__ == "__main__":
    unittest.main()
