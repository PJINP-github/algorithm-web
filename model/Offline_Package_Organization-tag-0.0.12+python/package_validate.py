#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate an offline package against Package_Validation rules in config yaml."""
import argparse
import fnmatch
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", required=True)
    parser.add_argument("--config", default="config-1.yaml")
    return parser.parse_args()


def safe_extract(zip_path, dest):
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = str(dest.resolve())
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name == "/":
                continue
            parts = Path(name).parts
            if any(p == ".." for p in parts) or Path(name).is_absolute():
                raise ValueError("unsafe entry: " + info.filename)
            target = (dest / name).resolve()
            if not str(target).startswith(dest_resolved):
                raise ValueError("escaped: " + info.filename)
            if info.is_dir() or name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)


def load_yaml_config(config_path):
    if yaml is None:
        return {}
    if not config_path.is_file():
        return {}
    try:
        return yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return {}


def find_field(node, field):
    parts = [p for p in field.split(".") if p]
    results = []

    def walk(current, idx):
        if idx >= len(parts):
            if current is not None:
                results.append(current)
            return
        key = parts[idx]
        if isinstance(current, dict):
            if key in current:
                walk(current[key], idx + 1)
            else:
                for value in current.values():
                    walk(value, idx)
        elif isinstance(current, list):
            for item in current:
                walk(item, idx)

    walk(node, 0)
    return results


def value_as_strings(value):
    if value is None:
        return [""]
    if isinstance(value, str):
        return [value]
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(value_as_strings(item))
        return out
    return [str(value)]


def check_rule(rule, file_name, doc):
    hits = []
    field = (rule.get("field") or "").strip()
    if not field:
        return hits
    values = find_field(doc, field)
    if not values:
        return hits
    deny_contains = rule.get("deny_contains") or []
    deny_equals = rule.get("deny_equals") or []
    deny_chars = rule.get("deny_chars") or []
    min_len = rule.get("min_length")
    max_len = rule.get("max_length")
    require_regex = (rule.get("require_regex") or "").strip()
    rule_name = rule.get("name") or "unnamed"
    custom_message = rule.get("message") or ""

    for raw in values:
        for text in value_as_strings(raw):
            reason = ""
            for needle in deny_contains:
                if needle and needle in text:
                    reason = "contains forbidden substring: " + needle
                    break
            if not reason:
                for needle in deny_equals:
                    if needle == text:
                        reason = "equals forbidden value: " + needle
                        break
            if not reason:
                for char in deny_chars:
                    if char and char in text:
                        reason = "contains forbidden char: " + char
                        break
            if not reason and min_len is not None and len(text) < int(min_len):
                reason = "length below " + str(min_len)
            if not reason and max_len is not None and len(text) > int(max_len):
                reason = "length above " + str(max_len)
            if not reason and require_regex:
                try:
                    if not re.fullmatch(require_regex, text):
                        reason = "does not match regex: " + require_regex
                except re.error:
                    reason = "invalid regex: " + require_regex
            if reason:
                hits.append({
                    "file": file_name,
                    "field": field,
                    "rule": rule_name,
                    "message": custom_message or reason,
                    "value_preview": text[:64],
                })
    return hits


def read_doc(path):
    suffix = path.suffix.lower()
    try:
        if suffix in (".yaml", ".yml"):
            if yaml is None:
                return None
            return yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        if suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    return None


def main():
    args = parse_args()
    package = Path(args.package)
    if not package.is_file():
        print(json.dumps({"ok": False, "hits": [{
            "file": str(package), "field": "", "rule": "package",
            "message": "package not found", "value_preview": ""
        }]}, ensure_ascii=False))
        return 0

    config_dir = Path(__file__).resolve().parent
    config_path = config_dir / args.config
    config = load_yaml_config(config_path)
    pv = config.get("Package_Validation") or {}
    if not pv.get("enabled", True):
        print(json.dumps({"ok": True, "hits": []}, ensure_ascii=False))
        return 0
    rules = pv.get("rules") or []
    if not rules:
        print(json.dumps({"ok": True, "hits": []}, ensure_ascii=False))
        return 0

    all_hits = []
    with tempfile.TemporaryDirectory(prefix="pkg_validate_") as tmp:
        tmp_path = Path(tmp)
        try:
            safe_extract(package, tmp_path)
        except Exception as exc:
            print(json.dumps({"ok": False, "hits": [{
                "file": str(package), "field": "", "rule": "unzip",
                "message": "unzip failed: " + str(exc), "value_preview": ""
            }]}, ensure_ascii=False))
            return 0

        for path in tmp_path.rglob("*"):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix not in (".yaml", ".yml", ".json"):
                continue
            rel = path.relative_to(tmp_path).as_posix()
            for rule in rules:
                glob_pattern = rule.get("file") or "*"
                if not (fnmatch.fnmatch(rel, glob_pattern)
                        or fnmatch.fnmatch(path.name, glob_pattern)):
                    continue
                doc = read_doc(path)
                if doc is None:
                    continue
                all_hits.extend(check_rule(rule, rel, doc))

    print(json.dumps({"ok": not all_hits, "hits": all_hits}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
