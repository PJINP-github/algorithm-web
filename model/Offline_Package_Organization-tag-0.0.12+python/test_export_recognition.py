"""detail 包导出：accuracy.json 的 recognition 以历史库为准，不再带 ok 占位值。

优先级：历史库（前端结果，已去「第N个目标:」「N.」前缀）> detail.json 显示文本 > 原值。
不带 detail_*.zip 的包完全不动。
"""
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

from annotation_db import AnnotationDatabase  # noqa: E402
from interactive_mode import (  # noqa: E402
    DEFAULT_WEB_HOTKEYS,
    ReviewSession,
    ReviewSessionOptions,
    apply_export_recognition,
    export_reviewed_package,
)


def _accuracy_doc() -> dict:
    return {
        "data": {
            "stationSN": "E2026070071-999",
            "taskID": "20250507115112",
            "statistic": [
                {
                    "algoType": "algo",
                    "imagesData": [
                        # p1：无 detail 文本，历史库有上一轮结果 → 应用历史库
                        {"pointCode": "p1", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 1},
                        # p2：无历史（本轮刚存 detail 文本） → 去前缀后用 detail 文本
                        {"pointCode": "p2", "imageName": "b.jpg", "recognition": "ok", "auditStatus": 1},
                        # p3：既无历史也无 detail → 保留原值，避免导出空结果
                        {"pointCode": "p3", "imageName": "c.jpg", "recognition": "ok", "auditStatus": 1},
                    ],
                }
            ],
        }
    }


def _build_package(root: Path, with_detail: bool) -> Path:
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(_accuracy_doc(), ensure_ascii=False))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr(
            "image.json",
            json.dumps({"taskID": "20250507115112", "taskRunTime": "2025-05-07 11:51:12"}),
        )
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            archive.writestr(f"image/algo/{name}", b"image")

    detail_zip = root / "detail_1.zip"
    with zipfile.ZipFile(detail_zip, "w") as archive:
        archive.writestr(
            "detail.json",
            json.dumps(
                {
                    "records": {
                        "algo|b.jpg": {
                            "algo_type": "algo",
                            "result_text": "第1个目标:柜门关闭",
                        }
                    }
                },
                ensure_ascii=False,
            ),
        )

    package = root / "package.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
        if with_detail:
            archive.write(detail_zip, detail_zip.name)
    return package


def _options(package: Path, database_path: Path | None) -> ReviewSessionOptions:
    return ReviewSessionOptions(
        config_path=ROOT / "config-1.yaml",
        database_path=database_path,
        state_dir=None,
        source_package=package,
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


def _read_exported_accuracy(package: Path) -> dict:
    with zipfile.ZipFile(package) as outer:
        name = next(n for n in outer.namelist() if n.lower().startswith("accuracy_"))
        with outer.open(name) as handle, zipfile.ZipFile(handle) as inner:
            return json.loads(inner.read("accuracy.json").decode("utf-8"))


class ApplyExportRecognitionTest(unittest.TestCase):
    def test_override_and_keep(self) -> None:
        accuracy = _accuracy_doc()
        mapping = {"p1": "历史结果", "p2": "  "}  # p2 空值 → 保留原值
        changed = apply_export_recognition(
            accuracy, lambda algo, item: mapping.get(item["pointCode"], "")
        )
        items = accuracy["data"]["statistic"][0]["imagesData"]
        self.assertEqual(changed, 1)
        self.assertEqual(items[0]["recognition"], "历史结果")
        self.assertEqual(items[1]["recognition"], "ok")
        self.assertEqual(items[2]["recognition"], "ok")

    def test_no_resolver_keeps_everything(self) -> None:
        accuracy = _accuracy_doc()
        self.assertEqual(apply_export_recognition(accuracy, None), 0)
        self.assertEqual(
            [item["recognition"] for item in accuracy["data"]["statistic"][0]["imagesData"]],
            ["ok", "ok", "ok"],
        )


class DetailExportRecognitionTest(unittest.TestCase):
    def test_db_then_detail_then_original(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_recog_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root, with_detail=True)
            database_path = root / "annotations.sqlite3"
            # 上一轮历史库里已有 p1 的结果；p2/p3 没有
            AnnotationDatabase(database_path).upsert("E2026070071-999", "p1", "上轮人工结果", 1)

            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **_options(package, database_path).session_kwargs(),
            )
            files = session.export()
            # 默认 export_keep_detail_zip=no：导出包不再带 detail_*.zip
            with zipfile.ZipFile(files.package) as outer:
                names = outer.namelist()
            self.assertFalse(any(name.startswith("detail_") for name in names), names)
            exported = _read_exported_accuracy(files.package)
            got = {
                item["pointCode"]: item["recognition"]
                for item in exported["data"]["statistic"][0]["imagesData"]
            }
            self.assertEqual(got["p1"], "上轮人工结果")  # 历史库优先
            self.assertEqual(got["p2"], "柜门关闭")  # detail 文本，去掉「第1个目标:」
            self.assertEqual(got["p3"], "ok")  # 两边都没有 → 保留原值
            # 内存同步，清单里也不会再出现 ok（p1/p2）
            memory = {
                item["pointCode"]: item["recognition"]
                for item in session.accuracy["data"]["statistic"][0]["imagesData"]
            }
            self.assertEqual(memory["p1"], "上轮人工结果")
            self.assertEqual(memory["p2"], "柜门关闭")

    def test_plain_package_keeps_recognition(self) -> None:
        """不带 detail 的包：即使库里有旧值，也不能改写 accuracy 的 recognition。"""
        with tempfile.TemporaryDirectory(prefix="export_recog_plain_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root, with_detail=False)
            database_path = root / "annotations.sqlite3"
            AnnotationDatabase(database_path).upsert("E2026070071-999", "p1", "库里的旧值", 1)

            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **_options(package, database_path).session_kwargs(),
            )
            self.assertIsNone(session._export_recognition_resolver())
            files = session.export()
            exported = _read_exported_accuracy(files.package)
            got = [
                item["recognition"]
                for item in exported["data"]["statistic"][0]["imagesData"]
            ]
            self.assertEqual(got, ["ok", "ok", "ok"])


class ExportKeepDetailConfigTest(unittest.TestCase):
    """export_keep_detail_zip：默认关；config 写 yes 才在导出时保留 detail 包。"""

    def test_default_is_off(self) -> None:
        with tempfile.TemporaryDirectory(prefix="keep_detail_cfg_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root, with_detail=False)
            options = _options(package, None)
            self.assertFalse(options.export_keep_detail_zip)
            self.assertFalse(options.session_kwargs()["export_keep_detail_zip"])
            session = ReviewSession(
                package,
                root / "output",
                root / "session",
                **options.session_kwargs(),
            )
            self.assertFalse(session.export_keep_detail_zip)

    def test_config_yes_enables(self) -> None:
        from interactive_mode import EXPORT_KEEP_DETAIL_ZIP_KEY, load_yaml_bool

        with tempfile.TemporaryDirectory(prefix="keep_detail_yaml_") as temp_name:
            config = Path(temp_name) / "config.yaml"
            config.write_text(f"{EXPORT_KEEP_DETAIL_ZIP_KEY}: yes\n", encoding="utf-8")
            self.assertTrue(load_yaml_bool(config, EXPORT_KEEP_DETAIL_ZIP_KEY, False))
            config.write_text(f"{EXPORT_KEEP_DETAIL_ZIP_KEY}: no\n", encoding="utf-8")
            self.assertFalse(load_yaml_bool(config, EXPORT_KEEP_DETAIL_ZIP_KEY, False))
            config.write_text("show_auto_click: yes\n", encoding="utf-8")
            self.assertFalse(load_yaml_bool(config, EXPORT_KEEP_DETAIL_ZIP_KEY, False))


class ExportFunctionRecognitionTest(unittest.TestCase):
    def test_resolver_receives_algo_and_item(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_recog_fn_") as temp_name:
            root = Path(temp_name)
            package = _build_package(root, with_detail=False)
            exported = export_reviewed_package(
                package,
                root / "out",
                _accuracy_doc(),
                save_problem_images=False,
                recognition_resolver=lambda algo, item: f"{algo}:{item['pointCode']}",
            )
            got = {
                item["pointCode"]: item["recognition"]
                for item in _read_exported_accuracy(exported)["data"]["statistic"][0]["imagesData"]
            }
            self.assertEqual(got, {"p1": "algo:p1", "p2": "algo:p2", "p3": "algo:p3"})


if __name__ == "__main__":
    unittest.main()
