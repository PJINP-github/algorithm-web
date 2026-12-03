"""导出前刷新包内时间（accuracy.json / image.json）。

带不带 detail_*.zip 都要把 taskID / taskRunTime / statisticDate 刷成导出批次时间，
否则已审核包一直带着原始采集时间，下游按时间归档会认为包没更新。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from interactive_mode import (  # noqa: E402
    export_reviewed_package,
    refresh_accuracy_timestamps,
    refresh_image_timestamps,
)


OLD_TASK_ID = "20250507115112"
OLD_RUN_TIME = "2025-05-07 11:51:12"
OLD_DATE = "20250507"


def _accuracy_doc() -> dict:
    return {
        "stationName": "墨香光伏",
        "data": {
            "type": "inspect",
            "taskID": OLD_TASK_ID,
            "taskRunTime": OLD_RUN_TIME,
            "taskName": "筛选记录_20250507_115112",
            "statisticDate": OLD_DATE,
            "statistic": [
                {
                    "algoType": "light_pgdzsd_mn",
                    "imagesData": [
                        {"imageName": "a.jpg", "recognition": "亮", "auditStatus": 1},
                    ],
                }
            ],
        },
    }


def _image_doc() -> dict:
    return {
        "stationName": "墨香光伏",
        "taskID": OLD_TASK_ID,
        "taskRunTime": OLD_RUN_TIME,
        "taskName": "筛选记录_20250507_115112",
        "type": "inspect",
        "picType": "result",
    }


def _build_package(root: Path, with_detail: bool) -> Path:
    accuracy_zip = root / "accuracy_1.zip"
    image_zip = root / "image_result_1.zip"
    with zipfile.ZipFile(accuracy_zip, "w") as archive:
        archive.writestr("accuracy.json", json.dumps(_accuracy_doc(), ensure_ascii=False))
    with zipfile.ZipFile(image_zip, "w") as archive:
        archive.writestr("image.json", json.dumps(_image_doc(), ensure_ascii=False))
        archive.writestr("image/light_pgdzsd_mn/a.jpg", b"image")
    detail_zip = root / "detail_1.zip"
    with zipfile.ZipFile(detail_zip, "w") as archive:
        archive.writestr(
            "detail.json",
            json.dumps(
                {
                    "records": {
                        "light_pgdzsd_mn|a.jpg": {
                            "algo_type": "light_pgdzsd_mn",
                            "result_text": "第1个目标:红灯亮",
                        }
                    }
                },
                ensure_ascii=False,
            ),
        )
    package = root / "19_墨香光伏_20250507115112_巡视-离线包.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(accuracy_zip, accuracy_zip.name)
        archive.write(image_zip, image_zip.name)
        if with_detail:
            archive.write(detail_zip, detail_zip.name)
    return package


def _read_exported_json(package: Path, prefix: str, inner_name: str) -> dict:
    with zipfile.ZipFile(package) as outer:
        inner = next(name for name in outer.namelist() if name.lower().startswith(prefix))
        with outer.open(inner) as handle, zipfile.ZipFile(handle) as inner_zip:
            return json.loads(inner_zip.read(inner_name).decode("utf-8"))


class RefreshTimestampsUnitTest(unittest.TestCase):
    def test_accuracy_fields_refreshed(self) -> None:
        moment = datetime(2026, 11, 25, 13, 41, 7)
        accuracy = _accuracy_doc()
        accuracy["taskID"] = OLD_TASK_ID  # 根层也有一份时同步，但不新增根层 key
        values = refresh_accuracy_timestamps(accuracy, moment)
        self.assertEqual(values["taskID"], "20261125134107")
        self.assertEqual(values["taskRunTime"], "2026-11-25 13:41:07")
        self.assertEqual(values["statisticDate"], "20261125")
        data = accuracy["data"]
        self.assertEqual(data["taskID"], "20261125134107")
        self.assertEqual(data["taskRunTime"], "2026-11-25 13:41:07")
        self.assertEqual(data["statisticDate"], "20261125")
        self.assertEqual(accuracy["taskID"], "20261125134107")
        # 根层原本没有 statisticDate，不应凭空多出来
        self.assertNotIn("statisticDate", accuracy)
        # taskName 不归时间字段，保持原样
        self.assertEqual(data["taskName"], "筛选记录_20250507_115112")

    def test_accuracy_missing_date_is_added_in_data(self) -> None:
        accuracy = _accuracy_doc()
        data = accuracy["data"]
        data.pop("statisticDate")
        refresh_accuracy_timestamps(accuracy, datetime(2026, 1, 2, 3, 4, 5))
        self.assertEqual(data["statisticDate"], "20260102")

    def test_image_fields_refreshed(self) -> None:
        image_json = _image_doc()
        values = refresh_image_timestamps(image_json, datetime(2026, 11, 25, 13, 41, 7))
        self.assertEqual(image_json["taskID"], "20261125134107")
        self.assertEqual(image_json["taskRunTime"], "2026-11-25 13:41:07")
        self.assertEqual(values["statisticDate"], "20261125")
        # image.json 不带统计日期
        self.assertNotIn("statisticDate", image_json)


class ExportRefreshEndToEndTest(unittest.TestCase):
    def _export(self, root: Path, with_detail: bool) -> Path:
        package = _build_package(root, with_detail)
        before = datetime.now().replace(microsecond=0)
        exported = export_reviewed_package(
            package,
            root / "out",
            _accuracy_doc(),
            save_problem_images=False,
            keep_detail=with_detail,
        )
        after = datetime.now().replace(microsecond=0)
        accuracy = _read_exported_json(exported, "accuracy_", "accuracy.json")
        image = _read_exported_json(exported, "image_result_", "image.json")
        for doc in (accuracy["data"], image):
            task_id = doc["taskID"]
            run_time = doc["taskRunTime"]
            moment = datetime.strptime(task_id, "%Y%m%d%H%M%S")
            self.assertGreaterEqual(moment, before)
            self.assertLessEqual(moment, after)
            self.assertEqual(run_time, moment.strftime("%Y-%m-%d %H:%M:%S"))
            self.assertNotEqual(task_id, OLD_TASK_ID)
        self.assertEqual(
            accuracy["data"]["statisticDate"], accuracy["data"]["taskID"][:8]
        )
        return exported

    def test_export_without_detail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_time_plain_") as temp_name:
            self._export(Path(temp_name), with_detail=False)

    def test_export_with_detail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="export_time_detail_") as temp_name:
            exported = self._export(Path(temp_name), with_detail=True)
            with zipfile.ZipFile(exported) as archive:
                names = archive.namelist()
            self.assertTrue(any(name.startswith("detail_") for name in names))


if __name__ == "__main__":
    unittest.main()
