#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""device_config_probe.py — 门户上传后的即时核对探针（只依赖标准库）。

用途：用户一次上传「多个离线包 zip + 一个设备配置 xlsx」后，门户需要立刻在日志里
告诉用户：这份 xlsx 属于哪个变电站，以及每个 zip 自己的站点名是什么，方便确认配对。

为什么单独写一个脚本而不复用 interactive_mode.load_device_config_xlsx：
    上传核对发生在模式执行之前，不能为了读一列文本把 cv2 / PIL / onnx 这些重依赖
    拉起来；这里只用 zipfile + ElementTree，几百毫秒内返回。

用法（参数由 portal 传入）：
    python device_config_probe.py --xlsx <设备配置清单.xlsx> <包1.zip> [<包2.zip> ...]

输出：stdout 单行 JSON
    {
      "ok": true,
      "xlsx": {"file": "...", "stations": ["古徵风电场"], "stationText": "古徵风电场",
               "rows": 1413, "headerRow": 2},
      "packages": [{"package": "1_古徵风场_....zip", "station": "古徵风电场",
                    "matched": true}]
    }
出错时：{"ok": false, "error": "..."}，退出码仍为 0，交由调用方降级处理。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
STATION_HEADER = "变电站名称"
POINT_ID_HEADER = "设备点位ID"
POINT_NAME_HEADER = "设备点位名称"
# 站点名后缀：与 interactive_mode.normalize_station_key 保持同一口径
STATION_SUFFIXES = (
    "风电场",
    "光伏电站",
    "光伏站",
    "风力发电场",
    "升压站",
    "开关站",
    "变电所",
    "变电站",
    "风场",
    "电站",
    "光伏",
    "风电",
)


def _header_text(value: str) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _column_index(reference: str) -> int:
    """把 "N3" 这样的单元格地址解析成 1 起的列号（N -> 14）。"""
    index = 0
    for char in str(reference or ""):
        if char.isalpha():
            index = index * 26 + (ord(char.upper()) - 64)
        else:
            break
    return index


def _cell_text(cell: ET.Element, shared: list[str]) -> str:
    cell_type = cell.get("t") or ""
    if cell_type == "inlineStr":
        node = cell.find(f"{MAIN_NS}is/{MAIN_NS}t")
        return (node.text or "") if node is not None else ""
    node = cell.find(f"{MAIN_NS}v")
    raw = (node.text or "") if node is not None else ""
    if cell_type == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            return ""
    return raw


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        payload = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(payload)
    strings: list[str] = []
    for item in root.findall(f"{MAIN_NS}si"):
        strings.append("".join(node.text or "" for node in item.iter(f"{MAIN_NS}t")))
    return strings


def _sheet_paths(archive: zipfile.ZipFile) -> list[str]:
    names = [
        name
        for name in archive.namelist()
        if name.startswith("xl/worksheets/") and name.endswith(".xml")
    ]
    return sorted(names, key=lambda item: (len(item), item))


def parse_device_config_xlsx(path: Path) -> dict:
    """读出「变电站名称」列（去重）与明细行数，行为与 interactive_mode 的表头定位一致。"""
    with zipfile.ZipFile(path) as archive:
        shared = _read_shared_strings(archive)
        for sheet_path in _sheet_paths(archive):
            try:
                root = ET.fromstring(archive.read(sheet_path))
            except ET.ParseError:
                continue
            rows = root.findall(f".//{MAIN_NS}sheetData/{MAIN_NS}row")
            if not rows:
                continue
            station_col = None
            header_row_number = 0
            stations: list[str] = []
            seen: set[str] = set()
            point_rows = 0
            for row in rows:
                row_number = int(row.get("r") or 0)
                values: dict[int, str] = {}
                for cell in row.findall(f"{MAIN_NS}c"):
                    column = _column_index(cell.get("r") or "")
                    if column:
                        values[column] = _cell_text(cell, shared)
                if station_col is None:
                    if row_number > 20:
                        break
                    for column, text in values.items():
                        if _header_text(text).startswith(STATION_HEADER):
                            station_col = column
                            header_row_number = row_number
                            break
                    continue
                name = str(values.get(station_col) or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    stations.append(name)
                point_rows += 1
            if station_col is None:
                continue
            return {
                "file": path.name,
                "stations": stations,
                "stationText": "、".join(stations),
                "rows": point_rows,
                "headerRow": header_row_number,
                "sheet": Path(sheet_path).stem,
            }
    raise ValueError("未找到「变电站名称」表头，请确认文件是电力设备配置清单")


def _iter_accuracy_json(path: Path):
    """在离线包（外层 zip）里找 accuracy*.zip 内的 accuracy.json。"""
    with zipfile.ZipFile(path) as outer:
        for name in outer.namelist():
            if not name.lower().endswith(".zip"):
                continue
            stem = Path(name).stem.lower()
            if "accuracy" not in stem and "detail" not in stem:
                continue
            try:
                payload = outer.read(name)
            except (KeyError, zipfile.BadZipFile):
                continue
            try:
                import io

                with zipfile.ZipFile(io.BytesIO(payload)) as inner:
                    for inner_name in inner.namelist():
                        if inner_name.lower().endswith(".json"):
                            yield inner.read(inner_name)
                            break
            except zipfile.BadZipFile:
                continue


def _station_from(data: dict) -> str:
    for key in ("stationName", "station_name"):
        value = str(data.get(key) or "").strip()
        if value:
            return value
    nested = data.get("metadata")
    if isinstance(nested, dict):
        value = str(nested.get("stationName") or "").strip()
        if value:
            return value
    return ""


def package_station(path: Path) -> str:
    """取离线包自带的 stationName（accuracy.json / detail.json 顶层字段）。"""
    for payload in _iter_accuracy_json(path):
        try:
            data = json.loads(payload.decode("utf-8-sig", errors="ignore"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(data, dict):
            station = _station_from(data)
            if station:
                return station
    return ""


def package_summary(path: Path) -> dict:
    """站点名 + pointName 可用性，供门户在上传时就提示「缺名称且没带 xlsx」。"""
    summary = {
        "station": "",
        "pointTotal": 0,
        "pointNameEmpty": 0,
        "hasDetail": False,
    }
    try:
        with zipfile.ZipFile(path) as outer:
            summary["hasDetail"] = any(
                Path(name).stem.lower().startswith("detail") for name in outer.namelist()
            )
    except (OSError, zipfile.BadZipFile):
        return summary

    for payload in _iter_accuracy_json(path):
        try:
            data = json.loads(payload.decode("utf-8-sig", errors="ignore"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if not summary["station"]:
            summary["station"] = _station_from(data)
        container = data.get("data")
        statistics = container.get("statistic") if isinstance(container, dict) else None
        if not isinstance(statistics, list):
            continue
        for stat in statistics:
            if not isinstance(stat, dict):
                continue
            for item in stat.get("imagesData") or []:
                if not isinstance(item, dict):
                    continue
                summary["pointTotal"] += 1
                if not str(item.get("pointName") or "").strip():
                    summary["pointNameEmpty"] += 1
        break
    return summary


def normalize_station(value: str) -> str:
    key = re.sub(r"[\s_\-—–·、,，.。()（）/\\]+", "", str(value or ""))
    for suffix in sorted(STATION_SUFFIXES, key=len, reverse=True):
        if key.endswith(suffix) and len(key) > len(suffix):
            key = key[: -len(suffix)]
            break
    return key.lower()


def compare_station(station: str, stations: list[str]):
    target = normalize_station(station)
    if not target or not stations:
        return None
    for item in stations:
        key = normalize_station(item)
        if key and (key in target or target in key):
            return True
    return False


def emit(payload: dict) -> None:
    """固定输出 UTF-8 字节。

    调用方（Rust portal）按 UTF-8 解析 stdout；Windows 中文环境下 Python 默认用
    cp936 写管道，中文会变成乱码，所以这里绕过文本层直接写字节。
    """
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:  # 极端情况下没有 buffer，退回文本输出
        sys.stdout.write(raw.decode("utf-8", errors="replace"))
    else:
        stream.write(raw)
        stream.flush()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="门户上传核对：xlsx 变电站名称 vs 离线包站点")
    parser.add_argument("--xlsx", default="", help="设备配置清单 xlsx 路径")
    parser.add_argument("packages", nargs="*", help="离线包 zip 路径")
    options = parser.parse_args(argv)

    result: dict = {"ok": True, "xlsx": None, "packages": []}
    stations: list[str] = []
    if options.xlsx:
        try:
            parsed = parse_device_config_xlsx(Path(options.xlsx))
        except Exception as error:  # noqa: BLE001 - 核对失败不应阻断上传
            result["ok"] = False
            result["error"] = f"设备配置清单解析失败：{error}"
        else:
            result["xlsx"] = parsed
            stations = parsed["stations"]
    for item in options.packages:
        package_path = Path(item)
        try:
            summary = package_summary(package_path)
        except Exception:  # noqa: BLE001 - 损坏/非标准包时留空
            summary = {
                "station": "",
                "pointTotal": 0,
                "pointNameEmpty": 0,
                "hasDetail": False,
            }
        result["packages"].append(
            {
                "package": package_path.name,
                "station": summary["station"],
                "matched": compare_station(summary["station"], stations),
                "pointTotal": summary["pointTotal"],
                "pointNameEmpty": summary["pointNameEmpty"],
                "hasDetail": summary["hasDetail"],
            }
        )
    emit(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
