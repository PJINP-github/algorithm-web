"""历史标注库匹配兼容性测试（detail_*.zip 包）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from annotation_db import AnnotationDatabase


def build_accuracy(station_sn: str, items: list[dict]) -> dict:
    return {
        "data": {
            "stationSN": station_sn,
            "statistic": [{"algoType": "light_pgxzsd_mn", "imagesData": items}],
        }
    }


class HistoryMatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = AnnotationDatabase(Path(self._tmp.name) / "annotations.sqlite3")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detail_text_matches_placeholder_recognition(self) -> None:
        """历史库存 detail 文本（灯灭），accuracy 里只是 ok → 应命中。"""
        self.db.upsert("E2026070071-007", "mx-00005", "灯灭", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["第3个目标:灯灭"],
        )
        self.assertEqual(applied, 1)
        self.assertEqual(accuracy["data"]["statistic"][0]["imagesData"][0]["auditStatus"], 1)

    def test_target_prefix_ignored_on_both_sides(self) -> None:
        """历史值带「第N个目标:」前缀、当前文本不带（或反之）都应命中。"""
        self.db.upsert("E2026070071-007", "mx-00010", "第1个目标:红灯亮", 3)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00010", "imageName": "b.jpg", "recognition": "红灯亮", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["红灯亮"],
        )
        self.assertEqual(applied, 1)

    def test_real_content_difference_is_not_reused(self) -> None:
        """识别内容确实不同（绿灯亮 vs 灯灭）时不得复用。"""
        self.db.upsert("E2026070071-007", "mx-00005", "绿灯亮", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["第3个目标:灯灭"],
        )
        self.assertEqual(applied, 0)

    def test_non_detail_package_keeps_exact_behaviour(self) -> None:
        """不带 detail 的包：仍按原始文本精确比较。"""
        self.db.upsert("E2026070071-008", "ct-001", "未发现异常", 1)
        accuracy = build_accuracy(
            "E2026070071-008",
            [
                {"pointCode": "ct-001", "imageName": "c.jpg", "recognition": "未发现异常", "auditStatus": 0},
                {"pointCode": "ct-002", "imageName": "d.jpg", "recognition": "未发现异常", "auditStatus": 0},
            ],
        )
        applied = self.db.apply_to_accuracy(accuracy)
        self.assertEqual(applied, 1)
        confirmed = [i for i in accuracy["data"]["statistic"][0]["imagesData"] if i["auditStatus"] == 1]
        self.assertEqual([i["pointCode"] for i in confirmed], ["ct-001"])

    def test_station_sn_prefix_fallback(self) -> None:
        """accuracy 里 stationSN 少「-序号」后缀且唯一时，兼容到唯一子表。"""
        self.db.upsert("E2026070071-001", "ct-001", "未发现异常", 1)
        accuracy = build_accuracy(
            "E2026070071",
            [{"pointCode": "ct-001", "imageName": "e.jpg", "recognition": "未发现异常", "auditStatus": 0}],
        )
        self.assertEqual(self.db.apply_to_accuracy(accuracy), 1)

    def test_station_sn_fallback_skipped_when_ambiguous(self) -> None:
        """同项目下有多个子表时不做猜测。"""
        self.db.upsert("E2026070071-001", "ct-001", "未发现异常", 1)
        self.db.upsert("E2026070071-002", "ct-001", "未发现异常", 1)
        accuracy = build_accuracy(
            "E2026070071",
            [{"pointCode": "ct-001", "imageName": "e.jpg", "recognition": "未发现异常", "auditStatus": 0}],
        )
        self.assertEqual(self.db.apply_to_accuracy(accuracy), 0)

    def test_empty_history_recognition_not_reused_for_real_text(self) -> None:
        self.db.upsert("E2026070071-007", "mx-00099", "", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00099", "imageName": "f.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        self.assertEqual(self.db.apply_to_accuracy(accuracy), 0)

    def test_enum_prefix_and_normal_alias(self) -> None:
        """「1.正常」与历史库的「未发现异常」视为同一结果。"""
        self.db.upsert("E2026070071-007", "ct-001", "未发现异常", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "ct-001", "imageName": "g.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["1.正常"],
        )
        self.assertEqual(applied, 1)

    def test_enum_prefix_with_same_text(self) -> None:
        """仅序号不同（「1.其他型分合指示: 合」vs「其他型分合指示: 合」）应命中。"""
        self.db.upsert("E2026070071-007", "ct-002", "其他型分合指示: 合", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "ct-002", "imageName": "h.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["1.其他型分合指示: 合"],
        )
        self.assertEqual(applied, 1)

    def test_opposite_switch_state_not_reused(self) -> None:
        """状态确实不同（合闸 vs 向上/分闸）时不做猜测。"""
        self.db.upsert("E2026070071-007", "sw-001", "合闸", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "sw-001", "imageName": "i.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["1.向上"],
        )
        self.assertEqual(applied, 0)

    def test_decimal_reading_not_stripped_as_enum(self) -> None:
        """「00.00」这类读数不能被当成序号剥成「0.00」。"""
        self.db.upsert("E2026070071-007", "ct-003", "00.00", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "ct-003", "imageName": "j.jpg", "recognition": "0.00", "auditStatus": 0}],
        )
        self.assertEqual(self.db.apply_to_accuracy(accuracy), 0)

    # === patch-history-detail-key ===
    def test_strict_mode_releases_placeholder_history(self) -> None:
        """历史库存的是占位值 ok（旧口径），结果已变 → detail 包必须放开到未标注。"""
        self.db.upsert("E2026070071-007", "mx-00005", "ok", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["第1个目标:无压板"],
            strict_key=True,
        )
        self.assertEqual(applied, 0)
        self.assertEqual(accuracy["data"]["statistic"][0]["imagesData"][0]["auditStatus"], 0)

    def test_strict_mode_matches_detail_text_after_prefix_strip(self) -> None:
        """库里存「无压板」，当前 detail 是「第1个目标:无压板」→ 命中。"""
        self.db.upsert("E2026070071-007", "mx-00005", "无压板", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: ["第1个目标:无压板"],
            strict_key=True,
        )
        self.assertEqual(applied, 1)

    def test_strict_mode_without_detail_text_not_reused(self) -> None:
        """detail 里查不到文本时不得回落到 accuracy 的 ok。"""
        self.db.upsert("E2026070071-007", "mx-00005", "ok", 1)
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 0}],
        )
        applied = self.db.apply_to_accuracy(
            accuracy,
            recognition_variants=lambda algo, item: [],
            strict_key=True,
        )
        self.assertEqual(applied, 0)

    def test_store_recognition_drops_free_prefixes(self) -> None:
        """写入历史库前去掉「第x个目标:」「x.」，多目标逐段处理。"""
        accuracy = build_accuracy(
            "E2026070071-007",
            [
                {"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 1},
                {"pointCode": "mx-00006", "imageName": "b.jpg", "recognition": "ok", "auditStatus": 1},
            ],
        )
        texts = {
            "a.jpg": "第1个目标:无压板, 第2个目标:柜门关闭",
            "b.jpg": "1.合闸",
        }
        saved = self.db.upsert_marked_accuracy(
            accuracy,
            recognition_resolver=lambda algo, item: texts[str(item.get("imageName"))],
        )
        self.assertEqual(saved, 2)
        self.assertEqual(self.db.get("E2026070071-007", "mx-00005").recognition, "无压板, 柜门关闭")
        self.assertEqual(self.db.get("E2026070071-007", "mx-00006").recognition, "合闸")

    def test_store_skips_points_without_detail_text(self) -> None:
        """拿不到 detail 文本的点位不写库，避免存进占位值污染下一轮匹配。"""
        accuracy = build_accuracy(
            "E2026070071-007",
            [{"pointCode": "mx-00005", "imageName": "a.jpg", "recognition": "ok", "auditStatus": 1}],
        )
        saved = self.db.upsert_marked_accuracy(
            accuracy,
            recognition_resolver=lambda algo, item: "",
        )
        self.assertEqual(saved, 0)
        self.assertIsNone(self.db.get("E2026070071-007", "mx-00005"))
    # === /patch-history-detail-key ===


if __name__ == "__main__":
    unittest.main()
