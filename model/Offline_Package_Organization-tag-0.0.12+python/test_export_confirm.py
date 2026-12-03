"""导出前异常点位提示开关（export_confirm_abnormal）。"""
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
    EXPORT_CONFIRM_ABNORMAL_KEY,
    HTML_PAGE,
    ReviewSession,
    ReviewSessionOptions,
    load_yaml_bool,
)


def _build_package(root: Path) -> Path:
    accuracy = {
        "stationName": "墨香光伏",
        "data": {
            "stationName": "墨香光伏",
            "statistic": [
                {
                    "algoType": "light_pgdzsd_mn",
                    "imagesData": [
                        {"imageName": "a.jpg", "recognition": "亮", "auditStatus": 0},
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
        archive.writestr("image/light_pgdzsd_mn/a.jpg", b"image")

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
    return package


def _options(package: Path, export_confirm_abnormal: bool = True) -> ReviewSessionOptions:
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
        export_confirm_abnormal=export_confirm_abnormal,
    )


class ExportConfirmAbnormalTest(unittest.TestCase):
    def test_yaml_flag_parsing_and_default(self) -> None:
        """缺省取默认值（保持原有提示行为）；no/yes 正常解析。"""
        with tempfile.TemporaryDirectory(prefix="export_confirm_") as temp_name:
            config = Path(temp_name) / "config.yaml"
            config.write_text("show_auto_click: yes\n", encoding="utf-8")
            self.assertTrue(load_yaml_bool(config, EXPORT_CONFIRM_ABNORMAL_KEY, True))

            config.write_text(
                f"{EXPORT_CONFIRM_ABNORMAL_KEY}: no\n", encoding="utf-8"
            )
            self.assertFalse(load_yaml_bool(config, EXPORT_CONFIRM_ABNORMAL_KEY, True))

            config.write_text(
                f"{EXPORT_CONFIRM_ABNORMAL_KEY}: yes\n", encoding="utf-8"
            )
            self.assertTrue(load_yaml_bool(config, EXPORT_CONFIRM_ABNORMAL_KEY, False))

    def test_options_default_is_true(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_confirm_") as temp_name:
            package = _build_package(Path(temp_name))
            options = ReviewSessionOptions(
                **{
                    key: value
                    for key, value in _options(package).session_kwargs().items()
                    if key != "export_confirm_abnormal"
                }
            )
            self.assertTrue(options.export_confirm_abnormal)
            self.assertTrue(options.session_kwargs()["export_confirm_abnormal"])

    def test_state_exposes_flag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_confirm_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root)
            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **_options(package, export_confirm_abnormal=False).session_kwargs(),
            )
            self.assertFalse(session.state()["exportConfirmAbnormal"])

    def test_page_skips_warn_when_disabled(self) -> None:
        """no 时导出流程不弹 [WARN:存在异常点位]，整段异常判定被开关包裹。

        该提示语另有「问题图片未选三状态」的即时提醒（与导出开关无关），
        因此这里只校验 exportPackage() 内部：开关判断必须早于提示。
        """
        self.assertIn("if (app.exportConfirmAbnormal) {", HTML_PAGE)
        self.assertIn('showNotice("[WARN:存在异常点位]"', HTML_PAGE)
        export_start = HTML_PAGE.index("async function exportPackage() {")
        export_end = HTML_PAGE.index('$("topStats").addEventListener', export_start)
        export_body = HTML_PAGE[export_start:export_end]
        gate_index = export_body.index("if (app.exportConfirmAbnormal) {")
        warn_index = export_body.index('showNotice("[WARN:存在异常点位]"')
        self.assertLess(gate_index, warn_index)


if __name__ == "__main__":
    unittest.main()
