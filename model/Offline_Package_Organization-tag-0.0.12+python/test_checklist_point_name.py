"""classic 清单「点位名称」列：含 detail 的包优先用设备配置清单的「设备点位名称」。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import interactive_mode as im  # noqa: E402

POINT_CODE = "mx-00645"
DEVICE_NAME = "35kV配电柜35kV母线电压互感器微机消谐装置报警指示灯"


def make_session(detail_available: bool, mapping: dict[str, str]):
    session = object.__new__(im.ReviewSession)
    session.detail_zip = object() if detail_available else None
    session.device_point_map = dict(mapping)
    return session


class ChecklistPointNameTest(unittest.TestCase):
    def test_accuracy_point_name_wins_over_device_mapping(self) -> None:
        session = make_session(
            True, {im.normalize_point_key(POINT_CODE): DEVICE_NAME}
        )
        item = {"pointCode": POINT_CODE, "pointName": "accuracy 自带名称", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), "accuracy 自带名称")

    def test_detail_package_prefers_device_point_name(self) -> None:
        session = make_session(
            True, {im.normalize_point_key(POINT_CODE): DEVICE_NAME}
        )
        item = {"pointCode": POINT_CODE, "pointName": "", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), DEVICE_NAME)

    def test_detail_package_without_mapping_falls_back(self) -> None:
        session = make_session(True, {})
        item = {"pointCode": POINT_CODE, "pointName": "", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), POINT_CODE)

    def test_detail_package_unmatched_point_falls_back(self) -> None:
        session = make_session(True, {im.normalize_point_key("other"): "别处点位"})
        item = {"pointCode": POINT_CODE, "pointName": "", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), POINT_CODE)

    def test_package_without_detail_never_uses_device_mapping(self) -> None:
        session = make_session(
            False, {im.normalize_point_key(POINT_CODE): DEVICE_NAME}
        )
        item = {"pointCode": POINT_CODE, "pointName": "", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), POINT_CODE)

    def test_original_point_name_still_wins_when_no_device_name(self) -> None:
        session = make_session(True, {})
        item = {"pointCode": POINT_CODE, "pointName": "原生点位名", "imageName": "a.jpg"}
        self.assertEqual(session._checklist_point_name(item), "原生点位名")

    def test_filename_fallback_drops_extension(self) -> None:
        """连 pointCode 都没有时回退图片名，且不带扩展名。"""
        session = make_session(True, {})
        item = {"pointCode": "", "pointName": "", "imageName": "20261130_0001.jpg"}
        self.assertEqual(session._checklist_point_name(item), "20261130_0001")


def make_name_session(detail_available: bool, mapping: dict[str, str], items: list[dict]):
    session = object.__new__(im.ReviewSession)
    session.detail_zip = object() if detail_available else None
    session.device_point_map = dict(mapping)
    session.accuracy = {"data": {"statistic": [{"algoType": "t", "imagesData": items}]}}
    return session


class EnsurePointNamesTest(unittest.TestCase):
    def test_missing_names_degrade_instead_of_blocking(self) -> None:
        """pointName 为空且没有设备配置清单：只降级，不再抛错中断流程。"""
        session = make_name_session(
            True, {}, [{"pointCode": "c1", "pointName": "", "imageName": "a.jpg"}]
        )
        report = session.ensure_point_names()
        self.assertEqual(report["level"], "degraded")
        self.assertIn("降级", report["message"])
        self.assertEqual(
            session.point_name_probe(),
            {"total": 1, "empty": 1, "mapped": 0, "code": 1, "filename": 0, "missing": 0},
        )

    def test_detail_package_with_mapping_passes(self) -> None:
        session = make_name_session(
            True,
            {im.normalize_point_key("c1"): "设备名"},
            [{"pointCode": "c1", "pointName": "", "imageName": "a.jpg"}],
        )
        report = session.ensure_point_names()  # 不抛异常
        self.assertEqual(report["level"], "degraded")
        self.assertEqual(
            session.point_name_probe(),
            {"total": 1, "empty": 1, "mapped": 1, "code": 0, "filename": 0, "missing": 0},
        )
        self.assertIn("设备配置清单", report["message"])

    def test_detail_package_with_full_point_names_passes(self) -> None:
        session = make_name_session(
            True, {}, [{"pointCode": "c1", "pointName": "自带名称", "imageName": "a.jpg"}]
        )
        report = session.ensure_point_names()
        self.assertEqual(report["level"], "ok")
        self.assertEqual(
            session.point_name_probe(),
            {"total": 1, "empty": 0, "mapped": 0, "code": 0, "filename": 0, "missing": 0},
        )

    def test_package_without_detail_is_not_checked(self) -> None:
        session = make_name_session(
            False, {}, [{"pointCode": "c1", "pointName": "", "imageName": "a.jpg"}]
        )
        report = session.ensure_point_names()  # 无 detail 的包同样只降级
        self.assertEqual(report["level"], "degraded")

    def test_partial_mapping_still_continues(self) -> None:
        session = make_name_session(
            True,
            {im.normalize_point_key("c1"): "设备名"},
            [
                {"pointCode": "c1", "pointName": "", "imageName": "a.jpg"},
                {"pointCode": "c2", "pointName": "", "imageName": "b.jpg"},
            ],
        )
        report = session.ensure_point_names()
        self.assertEqual(report["level"], "degraded")
        self.assertEqual(
            session.point_name_probe(),
            {"total": 2, "empty": 2, "mapped": 1, "code": 1, "filename": 0, "missing": 0},
        )

    def test_item_without_code_or_filename_is_unnamed_but_continues(self) -> None:
        session = make_name_session(
            True, {}, [{"pointCode": "", "pointName": "", "imageName": ""}]
        )
        report = session.ensure_point_names()
        self.assertEqual(report["level"], "unnamed")
        self.assertEqual(report["missing"], 1)
        self.assertIn("未命名点位", report["message"])


class DiscoverDeviceConfigTest(unittest.TestCase):
    def test_finds_workbook_in_package_dir(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg.zip").write_bytes(b"x")
            target = root / "电力设备配置_测试站.xlsx"
            target.write_bytes(b"x")
            self.assertEqual(im.discover_device_config_near(root / "pkg.zip"), target)

    def test_finds_workbook_in_parent_dir(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sources"
            sub.mkdir()
            (sub / "pkg.zip").write_bytes(b"x")
            target = root / "某站设备配置清单.xlsx"
            target.write_bytes(b"x")
            self.assertEqual(im.discover_device_config_near(sub / "pkg.zip"), target)

    def test_returns_none_when_absent(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg.zip").write_bytes(b"x")
            self.assertIsNone(im.discover_device_config_near(root / "pkg.zip"))


if __name__ == "__main__":
    unittest.main()
