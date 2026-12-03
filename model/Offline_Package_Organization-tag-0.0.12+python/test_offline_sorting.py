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
    export_reviewed_package,
)
from rebuild_sources import mask_target_prefix  # noqa: E402


def _detail_options(package: Path) -> ReviewSessionOptions:
    """detail 包会话测试用的最小配置。"""
    return ReviewSessionOptions(
        config_path=ROOT / "config-1.yaml",
        database_path=None,
        state_dir=None,
        source_package=package,
        save_problem_images=False,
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


def _build_detail_package(root: Path, detail_records: dict, names: list[str]) -> Path:
    """构造 accuracy + image_result + detail 的最小离线包。"""
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    detail_zip = root / "detail_1.zip"
    accuracy = {
        "data": {
            "statistic": [
                {
                    "algoType": "algo",
                    "imagesData": [
                        {"imageName": name, "recognition": "ok", "auditStatus": 0}
                        for name in names
                    ],
                }
            ]
        }
    }
    detail = {"version": 1, "records": detail_records}
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(accuracy))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", "{}")
        for name in names:
            archive.writestr(f"image/algo/{name}", b"image")
    with zipfile.ZipFile(detail_zip, "w") as archive:
        archive.writestr("detail.json", json.dumps(detail))

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
        archive.write(detail_zip, detail_zip.name)
    return package


class ExportKeepsDetailTest(unittest.TestCase):
    """export_keep_detail_zip 开关：默认不保留 detail_*.zip，yes 时原样带出。"""

    def _exported(
        self, root: Path, package: Path, *, keep_detail: bool
    ) -> tuple[Path, ReviewSession]:
        session = ReviewSession(
            package,
            root / "out",
            root / "sess",
            **_detail_options(package).session_kwargs(),
        )
        for stat in session.accuracy["data"]["statistic"]:
            for item in stat["imagesData"]:
                item["auditStatus"] = 1
        exported = export_reviewed_package(
            package,
            root / "exported",
            session.accuracy,
            save_problem_images=False,
            source_accuracy_root=session.accuracy_root,
            source_image_root=session.image_root,
            detail_records=session.detail_records,
            keep_detail=keep_detail,
        )
        return exported, session

    def _build(self, root: Path) -> Path:
        return _build_detail_package(
            root,
            {
                "algo|a1.jpg": {"algo_type": "algo", "result_text": "第1个目标:红灯亮"},
                "algo|a2.jpg": {"algo_type": "algo", "result_text": "第1个目标:灯灭"},
            },
            ["a1.jpg", "a2.jpg"],
        )

    def test_detail_zip_dropped_by_default(self) -> None:
        """默认：导出包只有 accuracy_/image_result_ 两个内层 ZIP，不带 detail。"""
        with tempfile.TemporaryDirectory(prefix="offline_detail_export_") as temp_name:
            root = Path(temp_name)
            exported, _ = self._exported(root, self._build(root), keep_detail=False)
            names = zipfile.ZipFile(exported).namelist()
            self.assertFalse(any(name.startswith("detail_") for name in names), names)
            self.assertEqual(len(names), 2, names)

            reopened = ReviewSession(
                exported,
                root / "out2",
                root / "sess2",
                **_detail_options(exported).session_kwargs(),
            )
            self.assertFalse(reopened.detail_records)

    def test_detail_zip_survives_export_when_enabled(self) -> None:
        """config 里开 yes（keep_detail=True）：detail 包原样带出，重开仍能读到 result_text。"""
        with tempfile.TemporaryDirectory(prefix="offline_detail_keep_") as temp_name:
            root = Path(temp_name)
            package = self._build(root)
            exported, _ = self._exported(root, package, keep_detail=True)
            names = zipfile.ZipFile(exported).namelist()
            self.assertTrue(any(name.startswith("detail_") for name in names), names)
            self.assertEqual(len(names), 3, names)

            reopened = ReviewSession(
                exported,
                root / "out2",
                root / "sess2",
                **_detail_options(exported).session_kwargs(),
            )
            self.assertTrue(reopened.detail_records)
            # 重新打开后仍是 detail 的 result_text，而不是 accuracy 的占位值 ok
            self.assertEqual(
                reopened._get_mode2_recognition("algo", "a1.jpg", "ok"),
                "第1个目标:红灯亮",
            )


class OfflineSortingTest(unittest.TestCase):
    def test_review_session_clusters_recognition_in_complete_package(self) -> None:
        with tempfile.TemporaryDirectory(prefix="offline_sort_test_") as temp_name:
            root = Path(temp_name)
            accuracy_zip = root / "accuracy_1.zip"
            image_zip = root / "image_result_1.zip"
            accuracy = {
                "data": {
                    "statistic": [
                        {
                            "algoType": "algo",
                            "imagesData": [
                                {"imageName": "a1.jpg", "recognition": "alpha", "auditStatus": 0},
                                {"imageName": "b.jpg", "recognition": "beta", "auditStatus": 0},
                                {"imageName": "a2.jpg", "recognition": "alpha", "auditStatus": 0},
                                {"imageName": "empty.jpg", "recognition": "", "auditStatus": 0},
                            ],
                        }
                    ]
                }
            }
            with zipfile.ZipFile(accuracy_zip, "w") as archive:
                archive.writestr("accuracy.json", json.dumps(accuracy))
            with zipfile.ZipFile(image_zip, "w") as archive:
                archive.writestr("image.json", "{}")
                for name in ("a1.jpg", "b.jpg", "a2.jpg", "empty.jpg"):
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
            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **options.session_kwargs(),
            )

            names = [
                item["imageName"]
                for item in session.accuracy["data"]["statistic"][0]["imagesData"]
            ]
            self.assertEqual(names, ["a1.jpg", "a2.jpg", "b.jpg", "empty.jpg"])
            self.assertEqual(session.category_index, 0)
            self.assertEqual(session.image_index, 0)

    def test_detail_package_clusters_by_masked_target_prefix(self) -> None:
        """含 detail_*.zip 时：聚合键屏蔽「第N个目标:」，显示文本保持原样。"""
        with tempfile.TemporaryDirectory(prefix="offline_detail_sort_") as temp_name:
            root = Path(temp_name)
            package = _build_detail_package(
                root,
                {
                    "algo|a1.jpg": {"algo_type": "algo", "result_text": "第1个目标:红灯亮"},
                    "algo|b.jpg": {"algo_type": "algo", "result_text": "第3个目标:红灯亮"},
                    "algo|a2.jpg": {"algo_type": "algo", "result_text": "第1个目标:灯灭"},
                },
                ["a1.jpg", "a2.jpg", "b.jpg"],
            )
            options = _detail_options(package)
            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **options.session_kwargs(),
            )

            names = [
                item["imageName"]
                for item in session.accuracy["data"]["statistic"][0]["imagesData"]
            ]
            # 「第1个目标:红灯亮」与「第3个目标:红灯亮」聚到一起，灯灭排在后面
            self.assertEqual(names, ["a1.jpg", "b.jpg", "a2.jpg"])
            # 前端显示文本仍是原始的「第x个目标:xxx」
            self.assertEqual(
                session._get_mode2_recognition("algo", "a1.jpg", "ok"),
                "第1个目标:红灯亮",
            )
            self.assertEqual(
                session._get_mode2_recognition("algo", "b.jpg", "ok"),
                "第3个目标:红灯亮",
            )

    def test_detail_package_clusters_by_masked_enum_prefix(self) -> None:
        """含 detail_*.zip 时：「{1.红灯亮}」这类序号前缀也不参与聚合，显示保持原样。"""
        with tempfile.TemporaryDirectory(prefix="offline_detail_enum_") as temp_name:
            root = Path(temp_name)
            package = _build_detail_package(
                root,
                {
                    "algo|a1.jpg": {"algo_type": "algo", "result_text": "{1.红灯亮}"},
                    "algo|b.jpg": {"algo_type": "algo", "result_text": "{2.红灯亮}"},
                    "algo|a2.jpg": {"algo_type": "algo", "result_text": "{1.灯灭}"},
                },
                ["a1.jpg", "a2.jpg", "b.jpg"],
            )
            options = _detail_options(package)
            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **options.session_kwargs(),
            )

            names = [
                item["imageName"]
                for item in session.accuracy["data"]["statistic"][0]["imagesData"]
            ]
            self.assertEqual(names, ["a1.jpg", "b.jpg", "a2.jpg"])
            self.assertEqual(
                session._get_mode2_recognition("algo", "a1.jpg", "ok"),
                "{1.红灯亮}",
            )
            self.assertEqual(
                session._get_mode2_recognition("algo", "b.jpg", "ok"),
                "{2.红灯亮}",
            )


class MaskTargetPrefixTest(unittest.TestCase):
    def test_masks_target_prefix(self) -> None:
        self.assertEqual(mask_target_prefix("第1个目标:红灯亮"), "红灯亮")
        self.assertEqual(mask_target_prefix("{第2个目标:灯灭}"), "灯灭")

    def test_masks_enum_prefix(self) -> None:
        self.assertEqual(mask_target_prefix("{1.红灯亮}"), "红灯亮")
        self.assertEqual(mask_target_prefix("{2. 灯灭}"), "灯灭")
        self.assertEqual(mask_target_prefix("1.红灯亮"), "红灯亮")
        # 多层前缀（目标 + 序号）也能剥干净
        self.assertEqual(mask_target_prefix("第1个目标:1.合闸"), "合闸")

    def test_keeps_decimal_readings(self) -> None:
        self.assertEqual(mask_target_prefix("{1.5米}"), "{1.5米}")
        self.assertEqual(mask_target_prefix("00.00"), "00.00")

    def test_multi_segment_text(self) -> None:
        self.assertEqual(
            mask_target_prefix("{1.红灯亮, 2.灯灭}"),
            "红灯亮, 灯灭",
        )


if __name__ == "__main__":
    unittest.main()
