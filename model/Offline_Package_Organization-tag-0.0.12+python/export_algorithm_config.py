#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出离线包工具的"<stationName>-算法类别配置.xlsx"。

用法：
    python export_algorithm_config.py \
        --scan-dir /path/to/newwrap_or_output \
        --output-dir /path/to/job/output \
        --config /path/to/config-1.yaml \
        --result2 /path/to/result-2.xlsx \
        --result2-dir /path/to/weekly_work_dir

生成 3 个子表：
    1. 本次标注：算法英文ID + 中文名
    2. result-2独有：中文名(归一化) + 别名列表；为空时附带诊断信息
    3. 本次标注独有：中文名(归一化) + 本次标注英文ID
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from pathlib import Path


_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name, fallback='未知站点', max_length=120):
    text = str(name or '').strip()
    text = _INVALID_FILENAME_CHARS.sub('_', text)
    text = re.sub(r'\s+', ' ', text).strip(' ._')
    if not text:
        text = fallback
    return text[:max_length].rstrip(' ._') or fallback


def clean_site_name(name):
    if not name:
        return ''
    text = str(name).strip()
    text = re.sub(r'\s+\d{4}-\d{2}-\d{2}$', '', text)
    text = re.sub(r'[_\-]\d{8}$', '', text)
    return text.strip()


def normalize_algorithm_name(value):
    return re.sub(r'\s+', '', str(value or '')).strip()


def load_config_yaml(path):
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 config 需要 PyYAML：%s" % exc)
    with open(path, 'r', encoding='utf-8-sig') as f:
        return yaml.safe_load(f) or {}


def _iter_rules(config, key):
    rules = config.get(key) or []
    if not isinstance(rules, list):
        return
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        target = str(rule.get('target') or '').strip()
        if not target:
            continue
        matches = rule.get('matches') or []
        if isinstance(matches, str):
            matches = [matches]
        match_list = []
        for match in matches:
            mid = str(match or '').strip()
            if mid:
                match_list.append(mid)
        yield target, match_list


def load_mapping_rules(config):
    aliases = {}
    target_to_matches = {}
    for target, matches in _iter_rules(config, 'mapping_rules'):
        target_to_matches.setdefault(target, [])
        for mid in matches:
            aliases[mid] = target
            if mid not in target_to_matches[target]:
                target_to_matches[target].append(mid)
        aliases.setdefault(target, target)
    return aliases, target_to_matches


def load_result2_rules(config):
    aliases = {}
    target_to_matches = {}
    for target, matches in _iter_rules(config, 'result2_algorithm_mapping_rules'):
        target_to_matches.setdefault(target, [])
        for mid in matches:
            aliases[mid] = target
            if mid not in target_to_matches[target]:
                target_to_matches[target].append(mid)
        aliases.setdefault(target, target)
    return aliases, target_to_matches


def normalize_name(value, aliases):
    text = str(value or '').strip()
    if not text:
        return ''
    if text in aliases:
        return aliases[text]
    normalized = normalize_algorithm_name(text)
    if not normalized:
        return text
    for alias, target in aliases.items():
        if normalize_algorithm_name(alias) == normalized:
            return target
    return text


def find_accuracy_json_in_package(package_path):
    try:
        with zipfile.ZipFile(package_path) as outer:
            names = outer.namelist()
            inner_candidates = [
                n for n in names
                if Path(n).name.lower().startswith('accuracy_')
                and Path(n).suffix.lower() == '.zip'
            ]
            if not inner_candidates:
                for name in names:
                    if Path(name).name.lower() == 'accuracy.json':
                        return json.loads(outer.read(name).decode('utf-8-sig'))
                return None
            inner_bytes = outer.read(inner_candidates[0])
        with zipfile.ZipFile(io.BytesIO(inner_bytes)) as inner:
            for name in inner.namelist():
                if Path(name).name.lower() == 'accuracy.json':
                    return json.loads(inner.read(name).decode('utf-8-sig'))
        return None
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
        print(f"[WARN] 解析 accuracy.json 失败: {exc}", file=sys.stderr)
        return None


def find_metadata_value(node, target_key):
    target = target_key.casefold()
    def walk(n):
        if isinstance(n, dict):
            for key, child in n.items():
                if str(key).casefold() == target and child is not None:
                    text = str(child).strip()
                    if text:
                        return text
                found = walk(child)
                if found:
                    return found
        elif isinstance(n, list):
            for child in n:
                found = walk(child)
                if found:
                    return found
        return ''
    return walk(node)


def extract_algo_types(accuracy):
    result = []
    seen = set()
    stats = accuracy.get('data', {}).get('statistic') or []
    if not isinstance(stats, list):
        return result
    for stat in stats:
        if not isinstance(stat, dict):
            continue
        images = stat.get('imagesData') or []
        if not isinstance(images, list) or not images:
            continue
        algo = str(stat.get('algoType') or '').strip()
        if algo and algo not in seen:
            result.append(algo)
            seen.add(algo)
    return result


def load_result2_algorithm_classes(result2_path, station_name):
    """从 result-2.xlsx 中读取指定站点的算法小类。

    返回 (classes, reason)：classes 为命中的算法列表，reason 为空表示成功。
    """
    try:
        import openpyxl
    except ImportError:
        return [], "缺少 openpyxl 依赖，无法读取 result-2.xlsx"
    try:
        wb = openpyxl.load_workbook(result2_path, read_only=True, data_only=True)
    except Exception as exc:
        return [], f"读取 result-2.xlsx 失败: {exc}"
    try:
        ws = wb.active
        site_idx = None
        algo_idx = None
        for row in ws.iter_rows(min_row=1, max_row=8, values_only=True):
            for idx, val in enumerate(row):
                if val is None:
                    continue
                text = str(val).strip()
                if text == '站点' and site_idx is None:
                    site_idx = idx
                elif text == '算法小类' and algo_idx is None:
                    algo_idx = idx
            if site_idx is not None and algo_idx is not None:
                break
        if site_idx is None or algo_idx is None:
            missing = []
            if site_idx is None:
                missing.append('「站点」')
            if algo_idx is None:
                missing.append('「算法小类」')
            return [], f"result-2.xlsx 表头缺少 {'、'.join(missing)} 列（仅检查前 8 行）"

        target_clean = clean_site_name(str(station_name or '').strip())
        target_norm = target_clean.replace(' ', '')

        exact = []
        substring = []
        seen_exact = set()
        seen_sub = set()
        sample_sites = []
        total_rows = 0
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row is None:
                continue
            site_val = row[site_idx] if site_idx < len(row) else None
            algo_val = row[algo_idx] if algo_idx < len(row) else None
            if algo_val is None:
                continue
            algo_text = str(algo_val).strip()
            if not algo_text:
                continue
            total_rows += 1
            site_text = clean_site_name(str(site_val).strip()) if site_val is not None else ''
            if len(sample_sites) < 5 and site_text and site_text not in sample_sites:
                sample_sites.append(site_text)
            if not target_clean:
                if algo_text not in seen_sub:
                    substring.append(algo_text)
                    seen_sub.add(algo_text)
            elif site_text == target_clean or site_text.replace(' ', '') == target_norm:
                if algo_text not in seen_exact:
                    exact.append(algo_text)
                    seen_exact.add(algo_text)
            elif target_clean in site_text or (target_norm and target_norm in site_text.replace(' ', '')):
                if algo_text not in seen_sub:
                    substring.append(algo_text)
                    seen_sub.add(algo_text)

        if target_clean and exact:
            return exact, ""
        if target_clean and substring:
            return substring, ""
        if not target_clean:
            if substring:
                return substring, "未提取到站点名称，已使用 result-2.xlsx 全部算法小类作为兜底"
            return [], "未提取到站点名称，且 result-2.xlsx 中没有可用的算法小类"
        sample_text = "、".join(sample_sites) if sample_sites else "无"
        return [], (
            f"result-2.xlsx 中没有与站点 {target_clean!r} 匹配的记录"
            f"（共扫描 {total_rows} 行算法数据；示例站点：{sample_text}）"
        )
    finally:
        wb.close()


def write_workbook(output_path, sub1, sub2, sub3):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("生成 xlsx 需要 openpyxl：%s" % exc)

    wb = Workbook()
    thin = Side(style='thin', color='000000')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill('solid', fgColor='1F4E78')
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left = Alignment(horizontal='left', vertical='center', wrap_text=True)

    sheets = [
        ('本次标注', ['算法英文ID', '算法中文名'], sub1),
        ('result-2独有', ['算法中文名', 'result-2 别名'], sub2),
        ('本次标注独有', ['算法中文名', '本次标注英文ID'], sub3),
    ]
    first = True
    for title, headers, rows in sheets:
        if first:
            ws = wb.active
            ws.title = title
            first = False
        else:
            ws = wb.create_sheet(title)
        ws.append(headers)
        for row in rows:
            ws.append(row)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center
            cell.border = border
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.border = border
                cell.alignment = left
        for col_idx in range(1, ws.max_column + 1):
            max_len = 0
            for row_idx in range(1, ws.max_row + 1):
                v = ws.cell(row_idx, col_idx).value
                if v is None:
                    continue
                length = sum(2 if ord(ch) > 255 else 1 for ch in str(v))
                if length > max_len:
                    max_len = length
            ws.column_dimensions[get_column_letter(col_idx)].width = min(70, max(16, max_len + 4))
        ws.freeze_panes = 'A2'
        ws.sheet_view.showGridLines = False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)


def find_latest_zip(scan_dir):
    scan_dir = Path(scan_dir)
    if not scan_dir.is_dir():
        return None
    candidates = [p for p in scan_dir.rglob('*.zip') if p.is_file()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return candidates[0]


def build_output_path(output_dir, station_name):
    safe = sanitize_filename(station_name, fallback='') if station_name else ''
    filename = f"{safe}-算法类别配置.xlsx" if safe else "算法类别配置.xlsx"
    return Path(output_dir) / filename


def main(argv=None):
    parser = argparse.ArgumentParser(description='导出 <stationName>-算法类别配置.xlsx')
    parser.add_argument('--package', default='')
    parser.add_argument('--scan-dir', default='')
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--result2', default='')
    parser.add_argument('--result2-dir', default='')
    args = parser.parse_args(argv)

    output_dir = Path(args.output_dir)
    config_path = Path(args.config)
    if not config_path.is_file():
        print(f"[ERROR] config 文件不存在: {config_path}", file=sys.stderr)
        return 1

    try:
        config = load_config_yaml(config_path)
    except Exception as exc:
        print(f"[ERROR] 读取 config 失败: {exc}", file=sys.stderr)
        return 1

    mapping_aliases, mapping_target_to_matches = load_mapping_rules(config)
    r2_aliases, r2_target_to_matches = load_result2_rules(config)

    package_path = None
    if args.package and Path(args.package).is_file():
        package_path = Path(args.package)
    elif args.scan_dir:
        package_path = find_latest_zip(args.scan_dir)

    result2_path = None
    if args.result2 and Path(args.result2).is_file():
        result2_path = Path(args.result2)
    elif args.result2_dir:
        candidate = Path(args.result2_dir) / 'result-2.xlsx'
        if candidate.is_file():
            result2_path = candidate

    accuracy = None
    if package_path:
        accuracy = find_accuracy_json_in_package(package_path)

    station_name = ''
    algo_types = []
    if accuracy:
        station_name = (
            find_metadata_value(accuracy, 'stationName')
            or find_metadata_value(accuracy, 'stationSN')
        )
        algo_types = extract_algo_types(accuracy)

    output_path = build_output_path(output_dir, station_name)

    sub1_rows = []
    algo_norm_map = {}
    for algo in algo_types:
        cn = normalize_name(algo, mapping_aliases)
        sub1_rows.append([algo, cn])
        algo_norm_map[cn] = algo

    r2_classes = []
    r2_reason = ""
    if not result2_path:
        if args.result2:
            r2_reason = f"指定的 result-2.xlsx 不存在: {args.result2}"
        elif args.result2_dir:
            r2_reason = f"目录 {args.result2_dir} 中没有 result-2.xlsx"
        else:
            r2_reason = "未提供 --result2 或 --result2-dir 参数"
    elif not station_name:
        r2_reason = "accuracy.json 中未提取到 stationName/stationSN，无法匹配站点"
    else:
        r2_classes, r2_reason = load_result2_algorithm_classes(result2_path, station_name)

    r2_norm_map = {}
    for cls in r2_classes:
        norm = normalize_name(cls, r2_aliases)
        r2_norm_map.setdefault(norm, []).append(cls)

    algo_norm_set = set(algo_norm_map.keys())
    r2_norm_set = set(r2_norm_map.keys())

    sub2_rows = []
    diff = sorted(r2_norm_set - algo_norm_set)
    if diff:
        for norm in diff:
            matches = r2_target_to_matches.get(norm, [])
            if not matches:
                matches = r2_norm_map.get(norm, [])
            deduped = []
            seen = set()
            for m in matches:
                if m and m not in seen:
                    deduped.append(m)
                    seen.add(m)
            sub2_rows.append([norm, '、'.join(deduped)])
    else:
        if r2_reason:
            diag = r2_reason
        else:
            diag = (
                f"result-2.xlsx 中所有算法小类已全部被本次标注覆盖"
                f"（本次标注 {len(algo_norm_set)} 个，result-2 {len(r2_norm_set)} 个）"
            )
        sub2_rows.append(["（无独有算法）", diag])

    sub3_rows = []
    diff3 = sorted(algo_norm_set - r2_norm_set)
    for norm in diff3:
        original = algo_norm_map.get(norm, '')
        if original == norm:
            sub3_rows.append([norm, ''])
        else:
            matches = mapping_target_to_matches.get(norm, [])
            if not matches:
                matches = [original] if original else []
            sub3_rows.append([norm, '、'.join(matches)])
    if not diff3:
        if r2_reason:
            sub3_rows.append(["（无独有算法）", f"result-2.xlsx 数据不可用：{r2_reason}"])
        else:
            sub3_rows.append([
                "（无独有算法）",
                f"result-2.xlsx 已覆盖本次标注全部算法（{len(algo_norm_set)} 个）",
            ])

    write_workbook(output_path, sub1_rows, sub2_rows, sub3_rows)
    print(f"[OK] 已生成 {output_path}")
    print(
        f"     本次标注: {len(sub1_rows)} 行, "
        f"result-2独有: {len(sub2_rows)} 行, "
        f"本次标注独有: {len(sub3_rows)} 行"
    )
    if r2_reason:
        print(f"     result-2独有 为空原因: {r2_reason}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
