"""导出压缩包命名的收敛规则（去纯数字段 / 30 字上限回落到首组中文）。"""

from __future__ import annotations

import unittest
from pathlib import Path

from interactive_mode import EXPORT_NAME_LIMIT, limit_export_stem, reviewed_output_stem


class ExportNameLimitTest(unittest.TestCase):
    def test_numeric_segments_removed(self) -> None:
        """日期/时间戳/序号整段去掉，中文与 _m 保留。"""
        stem = "19_宁夏京能红墩子光伏站_202611240609~202611241141_巡视-离线包_m_20261124115041"
        self.assertEqual(
            limit_export_stem(stem),
            "宁夏京能红墩子光伏站_巡视-离线包_m",
        )

    def test_prefix_and_suffix_timestamps_removed(self) -> None:
        stem = "20250506115655_闵村光伏_algo_tool离线包_m_20261124153159"
        self.assertEqual(limit_export_stem(stem), "闵村光伏_algo_tool离线包_m")

    def test_over_limit_falls_back_to_first_chinese_run(self) -> None:
        stem = (
            "19_宁夏京能红墩子光伏站_啊撒旦飞洒发顺丰1_巡视-离线包_m_"
            "阿道夫嘎达嘎达嘎达嘎嘎嘎嘎嘎豆腐干山豆根士大夫给"
        )
        self.assertEqual(limit_export_stem(stem), "宁夏京能红墩子光伏站")

    def test_short_name_kept_verbatim(self) -> None:
        stem = "20261124170039_烟霞升压站_巡视-离线包"
        self.assertEqual(limit_export_stem(stem), "烟霞升压站_巡视-离线包")

    def test_voltage_segment_kept(self) -> None:
        """含字母的电压段不是纯数字，必须保留。"""
        stem = "新能源-烟霞-35kV设备室10_20261124170039_巡视-离线包"
        self.assertEqual(
            limit_export_stem(stem),
            "新能源-烟霞-35kV设备室10_巡视-离线包",
        )

    def test_decimal_and_range_segments(self) -> None:
        stem = "2026.11.24_闵村光伏_08:30~09:45_巡视"
        self.assertEqual(limit_export_stem(stem), "闵村光伏_巡视")

    def test_all_numeric_name_kept(self) -> None:
        """整名都是数字时不清空，超长才截断。"""
        stem = "20250506115655"
        self.assertEqual(limit_export_stem(stem), stem)
        long_numeric = "1" * 40
        self.assertEqual(len(limit_export_stem(long_numeric)), EXPORT_NAME_LIMIT)

    def test_limit_boundary(self) -> None:
        base = "宁" * 30
        self.assertEqual(limit_export_stem(f"19_{base}"), base)

    def test_long_contiguous_chinese_truncated(self) -> None:
        """整段中文超过 30 字时也要截断，不能整串带出去。"""
        stem = "宁" * 40
        self.assertEqual(len(limit_export_stem(stem)), EXPORT_NAME_LIMIT)

    def test_reviewed_stem_drops_unreviewed_marker(self) -> None:
        self.assertEqual(
            reviewed_output_stem(Path("19_宁夏京能红墩子光伏站_未审核.zip")),
            "19_宁夏京能红墩子光伏站_",
        )


if __name__ == "__main__":
    unittest.main()
