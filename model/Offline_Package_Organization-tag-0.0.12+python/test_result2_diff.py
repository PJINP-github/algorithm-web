"""算法差异对比：result-2.xlsx 定位（配置路径失效时的候选搜索）与占位值过滤。"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from interactive_mode import (  # noqa: E402
    ReviewSession,
    is_meaningful_result2_algorithm,
    resolve_result2_xlsx,
    result2_algorithm_names,
    result2_xlsx_candidates,
)

HEADER = ["业务线", "项目名称", "工程组", "站点", "服务器状态", "算法状态", "达标率", "更新计划", "算法小类"]
ALGO_COLUMN = HEADER.index("算法小类")


def _write_result2(path: Path, rows: list[tuple[str, str]]) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(HEADER)
    for station, algorithm in rows:
        sheet.append(["发电", "项目", "工程一组", station, "", "", "", "", algorithm])
    workbook.save(path)


def _write_config(path: Path, *, configured: Path, search: list[Path]) -> None:
    lines = [
        "# 测试用最小配置",
        f"result2_xlsx_path: '{configured}'",
        "result2_xlsx_search_paths:",
    ]
    lines.extend(f"  - '{item}'" for item in search)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class PlaceholderTest(unittest.TestCase):
    def test_placeholder_values_are_not_algorithms(self) -> None:
        """'-'、'10个' 等占位/统计值不能当算法名。"""
        for value in ("-", "—", "/", "无", "10个", "0", "", None):
            self.assertFalse(is_meaningful_result2_algorithm(value), value)
        for value in ("SF6气压表读数", "mn屏柜空开状态", "避雷器泄露电流表读数"):
            self.assertTrue(is_meaningful_result2_algorithm(value), value)


class Result2ResolutionTest(unittest.TestCase):
    def test_placeholder_file_does_not_hide_usable_file(self) -> None:
        """更新的 result-2 只有 '-' 时，应继续往后找有算法明细的文件。"""
        with tempfile.TemporaryDirectory(prefix="result2_resolve_") as temp_name:
            temp = Path(temp_name)
            new_but_empty = temp / "result-2-new.xlsx"
            old_but_usable = temp / "result-2-old.xlsx"
            _write_result2(new_but_empty, [("墨香光伏 2026-11-20", "-")])
            _write_result2(old_but_usable, [("墨香光伏 2026-11-20", "数显电流表")])
            # 让「只有占位值」的文件确实更新
            os.utime(old_but_usable, (1_700_000_000, 1_700_000_000))

            config = temp / "config-test.yaml"
            _write_config(
                config,
                configured=temp / "missing" / "result-2.xlsx",
                search=[temp / "*.xlsx"],
            )
            resolved = resolve_result2_xlsx(config, "墨香光伏")
            self.assertIsNotNone(resolved)
            self.assertEqual(Path(resolved[0]).name, "result-2-old.xlsx")
            self.assertEqual(resolved[1], ["数显电流表"])

    def test_missing_station_returns_none(self) -> None:
        """站点不在任何候选文件里时返回 None（不产生假的差异）。"""
        with tempfile.TemporaryDirectory(prefix="result2_resolve_") as temp_name:
            temp = Path(temp_name)
            _write_result2(temp / "result-2-a.xlsx", [("墨香光伏 2026-11-20", "数显电流表")])
            config = temp / "config-test.yaml"
            _write_config(config, configured=temp / "result-2-a.xlsx", search=[])
            self.assertIsNone(resolve_result2_xlsx(config, "晓山青风电"))

    def test_candidates_put_configured_file_first(self) -> None:
        """配置路径存在时优先级最高。"""
        with tempfile.TemporaryDirectory(prefix="result2_resolve_") as temp_name:
            temp = Path(temp_name)
            configured = temp / "result-2-configured.xlsx"
            _write_result2(configured, [("墨香光伏", "数显电流表")])
            _write_result2(temp / "result-2-other.xlsx", [("墨香光伏", "数显电流表")])
            config = temp / "config-test.yaml"
            _write_config(config, configured=configured, search=[temp / "*.xlsx"])
            candidates = result2_xlsx_candidates(config)
            self.assertTrue(candidates)
            self.assertEqual(candidates[0].name, "result-2-configured.xlsx")

    def test_configured_path_is_used_even_if_oddly_named(self) -> None:
        """配置路径不叫 result-2*.xlsx 也要能用（只有搜索到的文件才按名字过滤）。"""
        with tempfile.TemporaryDirectory(prefix="result2_resolve_") as temp_name:
            temp = Path(temp_name)
            configured = temp / "本周算法汇总.xlsx"
            _write_result2(configured, [("墨香光伏", "数显电流表")])
            config = temp / "config-test.yaml"
            _write_config(config, configured=configured, search=[])
            names = result2_algorithm_names(configured, "墨香光伏")
            self.assertEqual(names, ["数显电流表"])


class AlgorithmDiffTest(unittest.TestCase):
    def _session(self, accuracy: dict, config: Path, labels: dict[str, str]) -> SimpleNamespace:
        # _compute_algorithm_diff 只用 accuracy / algo_type_labels / config_path
        return SimpleNamespace(accuracy=accuracy, config_path=config, algo_type_labels=labels)

    def test_diff_reports_added_and_missing(self) -> None:
        """清单多出的算法记为新增，周报多出的算法记为未补充。"""
        with tempfile.TemporaryDirectory(prefix="result2_diff_") as temp_name:
            temp = Path(temp_name)
            result2 = temp / "result-2.xlsx"
            _write_result2(
                result2,
                [
                    ("墨香光伏 2026-11-20", "屏柜旋钮把手状态"),
                    ("墨香光伏 2026-11-20", "周报独有算法"),
                ],
            )
            config = temp / "config-test.yaml"
            _write_config(config, configured=result2, search=[])

            accuracy = {
                "stationName": "墨香光伏",
                "data": {
                    "statistic": [
                        {"algoType": "switch_pgxnbs_p", "imagesData": []},
                        {"algoType": "brand_new_algo", "imagesData": []},
                    ]
                },
            }
            session = self._session(
                accuracy,
                config,
                {"switch_pgxnbs_p": "屏柜旋钮把手状态"},
            )
            added, missing = ReviewSession._compute_algorithm_diff(session)
            self.assertEqual(added, ["[brand_new_algo]"])
            self.assertEqual(missing, ["[周报独有算法]"])

    def test_diff_empty_when_only_placeholder_baseline(self) -> None:
        """result-2 只有 '-' 时不把全部算法误报成新增。"""
        with tempfile.TemporaryDirectory(prefix="result2_diff_") as temp_name:
            temp = Path(temp_name)
            result2 = temp / "result-2.xlsx"
            _write_result2(result2, [("墨香光伏 2026-11-20", "-")])
            config = temp / "config-test.yaml"
            _write_config(config, configured=result2, search=[])

            accuracy = {
                "stationName": "墨香光伏",
                "data": {"statistic": [{"algoType": "switch_pgxnbs_p", "imagesData": []}]},
            }
            session = self._session(accuracy, config, {"switch_pgxnbs_p": "屏柜旋钮把手状态"})
            with self.assertLogs(level=logging.INFO) as captured:
                added, missing = ReviewSession._compute_algorithm_diff(session)
            self.assertEqual((added, missing), ([], []))
            self.assertTrue(
                any("未找到含站点" in line for line in captured.output),
                captured.output,
            )


if __name__ == "__main__":
    unittest.main()
