"""算法类别中文展示：表格「算法类型」与堆叠直方图 X 轴同源，标题带变电站名称。"""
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

# config-1.yaml mapping_rules 里真实存在的两条：中文名较长/混排
CN_LABELS = {
    "light_pgdzsd_mn": "mn屏柜大指示灯状态",
    "meter_digital_dlb": "数显电流表",
}


def _build_package(root: Path) -> Path:
    accuracy = {
        "stationName": "墨香光伏",
        "data": {
            "stationName": "墨香光伏",
            "statistic": [
                {
                    "algoType": "light_pgdzsd_mn",
                    "imagesData": [
                        {"imageName": "a.jpg", "recognition": "亮", "auditStatus": 1},
                        {"imageName": "b.jpg", "recognition": "灭", "auditStatus": 2},
                    ],
                },
                {
                    "algoType": "meter_digital_dlb",
                    "imagesData": [
                        {"imageName": "c.jpg", "recognition": "1.2", "auditStatus": 1},
                    ],
                },
                {
                    # 没有中文映射：回退显示原始 algoType
                    "algoType": "custom_algo_x",
                    "imagesData": [
                        {"imageName": "d.jpg", "recognition": "ok", "auditStatus": 3},
                    ],
                },
            ],
        },
    }
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(accuracy))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", "{}")
        for algo, name in (
            ("light_pgdzsd_mn", "a.jpg"),
            ("light_pgdzsd_mn", "b.jpg"),
            ("meter_digital_dlb", "c.jpg"),
            ("custom_algo_x", "d.jpg"),
        ):
            archive.writestr(f"image/{algo}/{name}", b"image")

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
    return package


def _options(package: Path) -> ReviewSessionOptions:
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
        algo_type_labels=dict(CN_LABELS),
        solution_rules=[],
        solution_options=[],
        responsible_rules=[],
    )


class AlgoLabelTest(unittest.TestCase):
    def _session(self, root: Path) -> ReviewSession:
        package = _build_package(root)
        return ReviewSession(
            package,
            root / "output",
            root / "session",
            **_options(package).session_kwargs(),
        )

    def test_display_label_prefers_chinese_and_falls_back(self) -> None:
        """有中文映射用中文，无映射回退 algoType。"""
        with tempfile.TemporaryDirectory(prefix="algo_label_") as temp_name:
            session = self._session(Path(temp_name))
            self.assertEqual(session._algo_display_label("light_pgdzsd_mn"), "mn屏柜大指示灯状态")
            self.assertEqual(session._algo_display_label("custom_algo_x"), "custom_algo_x")
            self.assertEqual(session._algo_display_label(""), "")
            self.assertEqual(session._algo_display_label(None), "")

    def test_classic_stats_sheet_uses_chinese_and_station_title(self) -> None:
        """classic「算法统计」表：标题带站点名，算法类型列显示中文。"""
        from openpyxl import Workbook, load_workbook

        with tempfile.TemporaryDirectory(prefix="algo_label_") as temp_name:
            root = Path(temp_name)
            session = self._session(root)
            workbook = Workbook()
            workbook.remove(workbook.active)
            session._write_algorithm_stats_sheet(workbook)
            path = root / "classic.xlsx"
            workbook.save(path)

            sheet = load_workbook(path)["算法统计"]
            self.assertEqual(sheet["A1"].value, "墨香光伏-算法准确率统计")
            names = [sheet.cell(row, 2).value for row in (4, 5, 6)]
            self.assertIn("mn屏柜大指示灯状态", names)
            self.assertIn("数显电流表", names)
            self.assertIn("custom_algo_x", names)

    def test_mode2_accuracy_sheet_uses_chinese_and_station_title(self) -> None:
        """mode2「算法准确率」表：标题带站点名，算法类型列显示中文。"""
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory(prefix="algo_label_") as temp_name:
            session = self._session(Path(temp_name))
            path = session._write_mode2_workbook()
            sheet = load_workbook(path)["算法准确率"]
            self.assertEqual(sheet["A1"].value, "墨香光伏-算法准确率统计")
            names = [sheet.cell(row, 2).value for row in (4, 5, 6)]
            self.assertIn("mn屏柜大指示灯状态", names)
            self.assertIn("数显电流表", names)
            self.assertIn("custom_algo_x", names)


if __name__ == "__main__":
    unittest.main()
