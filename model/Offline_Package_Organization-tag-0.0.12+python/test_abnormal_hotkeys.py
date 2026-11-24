"""三对象（偏移/模糊/遮掩）快捷键与空格清空状态。"""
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
    HTML_PAGE,
    ReviewSession,
    ReviewSessionOptions,
    load_authority_abnormal_type_hotkeys,
)

ALGO = "light_pgdzsd_mn"


def _authority_tree(root: Path, body: str) -> Path:
    """造一个 model_root：root/model/<pkg> 与 root/model/authority.yaml。"""
    (root / "model").mkdir(parents=True, exist_ok=True)
    (root / "model" / "authority.yaml").write_text(body, encoding="utf-8")
    model_root = root / "model" / "Offline_Package_Test"
    model_root.mkdir(parents=True, exist_ok=True)
    return model_root


def _build_package(root: Path) -> Path:
    accuracy = {
        "stationName": "墨香光伏",
        "data": {
            "stationName": "墨香光伏",
            "statistic": [
                {
                    "algoType": ALGO,
                    "imagesData": [
                        {"imageName": "a.jpg", "recognition": "ok", "auditStatus": 0},
                        {"imageName": "b.jpg", "recognition": "ok", "auditStatus": 0},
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
        for name in ("a.jpg", "b.jpg"):
            archive.writestr(f"image/{ALGO}/{name}", b"image")

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
    return package


def _options(package: Path, **overrides) -> ReviewSessionOptions:
    kwargs = dict(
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
    kwargs.update(overrides)
    return ReviewSessionOptions(**kwargs)


class AbnormalHotkeyConfigTest(unittest.TestCase):
    def test_defaults_when_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="abn_hotkey_") as temp_name:
            root = Path(temp_name)
            model_root = _authority_tree(root, "Offline_Review:\n  ref_panel_width: 120\n")
            hotkeys = load_authority_abnormal_type_hotkeys(model_root)
            self.assertEqual(
                hotkeys,
                {"offset": "z", "blur": "x", "occlusion": "c", "mistake": "v", "clear": " "},
            )

    def test_custom_values_and_aliases(self) -> None:
        body = (
            "Offline_Review:\n"
            "  abnormal_hotkeys:\n"
            "    offset: 'a'\n"
            "    模糊: 'b'\n"
            "    occlusion: 'Q'\n"
            "  clear_status_hotkey: space\n"
        )
        with tempfile.TemporaryDirectory(prefix="abn_hotkey_") as temp_name:
            root = Path(temp_name)
            model_root = _authority_tree(root, body)
            hotkeys = load_authority_abnormal_type_hotkeys(model_root)
            self.assertEqual(hotkeys["offset"], "a")
            self.assertEqual(hotkeys["blur"], "b")  # 中文键名
            self.assertEqual(hotkeys["occlusion"], "Q")
            self.assertEqual(hotkeys["clear"], " ")  # space 关键字

    def test_empty_clear_disables(self) -> None:
        body = 'Offline_Review:\n  clear_status_hotkey: ""\n'
        with tempfile.TemporaryDirectory(prefix="abn_hotkey_") as temp_name:
            root = Path(temp_name)
            model_root = _authority_tree(root, body)
            hotkeys = load_authority_abnormal_type_hotkeys(model_root)
            self.assertEqual(hotkeys["clear"], "")

    def test_missing_authority_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="abn_hotkey_") as temp_name:
            model_root = Path(temp_name) / "model" / "Offline_Package_Test"
            model_root.mkdir(parents=True)
            hotkeys = load_authority_abnormal_type_hotkeys(model_root)
            self.assertEqual(hotkeys["offset"], "z")
            self.assertEqual(hotkeys["clear"], " ")


class AbnormalHotkeySessionTest(unittest.TestCase):
    def test_options_defaults_and_state(self) -> None:
        with tempfile.TemporaryDirectory(prefix="abn_state_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root)
            options = _options(
                package,
                abnormal_hotkey_offset="1",
                abnormal_hotkey_blur="2",
                abnormal_hotkey_occlusion="3",
                clear_status_hotkey="",
            )
            session = ReviewSession(
                package, root / "output", root / "session", **options.session_kwargs()
            )
            self.assertEqual(
                session.state()["abnormalHotkeys"],
                {"offset": "1", "blur": "2", "occlusion": "3", "mistake": "v", "clear": ""},
            )

    def test_options_default_values(self) -> None:
        with tempfile.TemporaryDirectory(prefix="abn_state_") as temp_name:
            package = _build_package(Path(temp_name))
            options = _options(package)
            self.assertEqual(options.abnormal_hotkey_offset, "z")
            self.assertEqual(options.abnormal_hotkey_blur, "x")
            self.assertEqual(options.abnormal_hotkey_occlusion, "c")
            self.assertEqual(options.abnormal_hotkey_mistake, "v")
            self.assertEqual(options.clear_status_hotkey, " ")

    def test_clear_status_resets_to_unmarked(self) -> None:
        """空格清空走 /api/mark auditStatus=0：状态回未标注且解绑原因。"""
        with tempfile.TemporaryDirectory(prefix="abn_clear_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root)
            session = ReviewSession(
                package, root / "output", root / "session", **_options(package).session_kwargs()
            )
            item = session.accuracy["data"]["statistic"][0]["imagesData"][0]
            item["auditStatus"] = 3
            item["abnormal_type"] = "偏移"

            session.mark(ALGO, 0, 0, advance=False)

            self.assertEqual(item["auditStatus"], 0)
            self.assertNotIn("abnormal_type", item)

    def test_page_wires_hotkeys_and_clear(self) -> None:
        self.assertIn("abnormalHotkeys", HTML_PAGE)
        self.assertIn("function abnormalTypeByHotkey", HTML_PAGE)
        # 点击与快捷键共用同一套绑定/解绑逻辑
        self.assertIn("toggleAbnormalType(btn.dataset.type)", HTML_PAGE)
        self.assertIn("toggleAbnormalType(typeByHotkey)", HTML_PAGE)
        # 空格清空：auditStatus 0 + 不跳转
        clear_index = HTML_PAGE.index("async function clearCurrentStatus()")
        segment = HTML_PAGE[clear_index : clear_index + 900]
        self.assertIn("auditStatus: 0", segment)
        self.assertIn("advance: false", segment)


if __name__ == "__main__":
    unittest.main()
