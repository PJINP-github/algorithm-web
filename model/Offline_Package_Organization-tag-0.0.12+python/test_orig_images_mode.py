"""辅助原图包 orig_images-*.zip 的导出范围（orig_images_export_mode）。"""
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
    ORIG_IMAGES_EXPORT_MODE_KEY,
    ReviewSession,
    ReviewSessionOptions,
    load_orig_images_export_mode,
)

ALGO = "light_pgdzsd_mn"
# (图片名, auditStatus, abnormal_type)
ITEMS = [
    ("ok.jpg", 1, ""),
    ("wrong.jpg", 2, ""),
    ("problem.jpg", 3, ""),
    ("offset.jpg", 3, "偏移"),
]


def _build_package(root: Path) -> Path:
    accuracy = {
        "stationName": "墨香光伏",
        "data": {
            "stationName": "墨香光伏",
            "statistic": [
                {
                    "algoType": ALGO,
                    "imagesData": [
                        {
                            "imageName": name,
                            "recognition": "ok",
                            "auditStatus": status,
                            **({"abnormal_type": abn} if abn else {}),
                        }
                        for name, status, abn in ITEMS
                    ],
                }
            ],
        },
    }
    detail = {
        "version": 1,
        "records": {
            f"{ALGO}|{name}": {"algo_type": ALGO, "result_text": "1.亮"}
            for name, _, _ in ITEMS
        },
    }

    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    detail_zip = root / "detail_1.zip"
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(accuracy))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", "{}")
        for name, _, _ in ITEMS:
            archive.writestr(f"image/{ALGO}/{name}", b"image")
    with zipfile.ZipFile(detail_zip, "w") as archive:
        archive.writestr("detail.json", json.dumps(detail))
        for name, _, _ in ITEMS:
            archive.writestr(f"orig_images/{ALGO}/{name}", b"orig")

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
        archive.write(detail_zip, detail_zip.name)
    return package


def _options(package: Path, mode: int) -> ReviewSessionOptions:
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
        orig_images_export_mode=mode,
    )


class OrigImagesExportModeTest(unittest.TestCase):
    def test_yaml_mode_parsing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="orig_mode_") as temp_name:
            config = Path(temp_name) / "config.yaml"
            config.write_text("show_auto_click: yes\n", encoding="utf-8")
            # 未配置 → 默认 0（只导出错误图片）
            self.assertEqual(load_orig_images_export_mode(config), 0)
            for raw, expected in (("0", 0), ("1", 1), ("2", 2), ("both", 2), ("no", 0)):
                config.write_text(
                    f"{ORIG_IMAGES_EXPORT_MODE_KEY}: {raw}\n", encoding="utf-8"
                )
                self.assertEqual(load_orig_images_export_mode(config), expected, raw)
            config.write_text(f"{ORIG_IMAGES_EXPORT_MODE_KEY}: 5\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_orig_images_export_mode(config)

    def _collected(self, mode: int) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="orig_mode_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root)
            session = ReviewSession(
                package, root / "output", root / "session", **_options(package, mode).session_kwargs()
            )
            return [
                name for _, name, _ in session._collect_orig_images_to_export()
            ]

    def test_mode_filters(self) -> None:
        # 0：只「错」
        self.assertEqual(self._collected(0), ["wrong.jpg"])
        # 1：只「问题图片」，含偏移/模糊/遮掩三对象
        self.assertEqual(self._collected(1), ["problem.jpg", "offset.jpg"])
        # 2：都导出
        self.assertEqual(
            self._collected(2), ["wrong.jpg", "problem.jpg", "offset.jpg"]
        )

    def test_zip_entries_follow_mode(self) -> None:
        for mode, expected in (
            (0, ["wrong.jpg"]),
            (1, ["offset.jpg", "problem.jpg"]),
            (2, ["offset.jpg", "problem.jpg", "wrong.jpg"]),
        ):
            with tempfile.TemporaryDirectory(prefix="orig_zip_") as temp_name:
                root = Path(temp_name)
                package = _build_package(root)
                session = ReviewSession(
                    package,
                    root / "output",
                    root / "session",
                    **_options(package, mode).session_kwargs(),
                )
                zip_path = session._zip_unmarked_error_orig_images(root / "output")
                self.assertIsNotNone(zip_path)
                with zipfile.ZipFile(zip_path) as archive:
                    names = sorted(
                        Path(name).name for name in archive.namelist()
                    )
                self.assertEqual(names, expected, mode)

    def test_no_match_returns_none(self) -> None:
        """mode 0 下若没有「错」的点位，不生成空包。"""
        with tempfile.TemporaryDirectory(prefix="orig_none_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root)
            session = ReviewSession(
                package, root / "output", root / "session", **_options(package, 1).session_kwargs()
            )
            for stat in session.accuracy["data"]["statistic"]:
                for item in stat["imagesData"]:
                    if item["auditStatus"] == 3:
                        item["auditStatus"] = 1
            self.assertIsNone(session._zip_unmarked_error_orig_images(root / "output"))


class OrigImagesDefaultTest(unittest.TestCase):
    def test_options_default_is_wrong_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="orig_default_") as temp_name:
            package = _build_package(Path(temp_name))
            kwargs = {
                key: value
                for key, value in _options(package, 0).session_kwargs().items()
                if key != "orig_images_export_mode"
            }
            options = ReviewSessionOptions(**kwargs)
            self.assertEqual(options.orig_images_export_mode, 0)
            self.assertEqual(options.session_kwargs()["orig_images_export_mode"], 0)


if __name__ == "__main__":
    unittest.main()
