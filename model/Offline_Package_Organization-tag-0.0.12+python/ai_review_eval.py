"""Local evaluation harness for AI review decisions.

The script does not call a model. It scores a set of golden labels against
decisions produced by the MCP adapter (or a simulated AI run), and reports
token usage, misjudgement, manual-confirm rate and latency.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable

from ai_review_mcp import REASON_TO_LABEL, VERDICT_TO_STATUS

STATUS_TO_VERDICT = {1: "A", 2: "I", 3: "P"}
CLASSES = ("A", "I", "P")
AUTO_THRESHOLD = 0.90
SUGGEST_THRESHOLD = 0.65


def _verdict(value: Any) -> str:
    if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
        try:
            number = int(value)
        except (TypeError, ValueError):
            return "U"
        return STATUS_TO_VERDICT.get(number, "U")
    text = str(value or "").strip().upper()
    status = VERDICT_TO_STATUS.get(text)
    if status is None and text == "原因":
        return "P"
    return STATUS_TO_VERDICT.get(status or 0, "U")


def _reason(value: Any) -> str:
    text = str(value or "").strip().upper()
    return REASON_TO_LABEL.get(text, REASON_TO_LABEL.get(str(value or "").strip(), ""))


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            try:
                item = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number} 不是合法 JSON: {exc}") from exc
            if not isinstance(item, dict):
                raise ValueError(f"{path}:{line_number} 必须是 JSON 对象")
            records.append(item)
    return records


def load_audit_decisions(path: str | Path) -> list[dict[str, Any]]:
    """把 AI 提交审计日志转换成评测预测记录。

    同一批次的 tokenUsed / durationMs 均摊到该批每个判定，便于按张统计。
    """
    predictions: list[dict[str, Any]] = []
    for entry in load_jsonl(path):
        if entry.get("action") != "submit_decisions":
            continue
        plan = entry.get("plan") or []
        if not isinstance(plan, list) or not plan:
            continue
        try:
            tokens = int(entry.get("tokenUsed", 0) or 0) // len(plan)
            duration = int(entry.get("durationMs", 0) or 0) // len(plan)
        except (TypeError, ValueError):
            tokens = 0
            duration = 0
        for step in plan:
            if not isinstance(step, dict):
                continue
            predictions.append(
                {
                    "id": step.get("key") or step.get("itemId"),
                    "v": step.get("toStatus"),
                    "r": step.get("toReason"),
                    "c": step.get("confidence", 0),
                    "tokens": tokens,
                    "durationMs": duration,
                }
            )
    return predictions


def _index(records: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in records:
        key = str(item.get("id") or item.get("key") or "").strip()
        if not key:
            continue
        result[key] = item
    return result


def _precision_recall(tp: int, fp: int, fn: int) -> dict[str, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def evaluate(
    golden: Iterable[dict[str, Any]],
    predictions: Iterable[dict[str, Any]],
    auto_threshold: float = AUTO_THRESHOLD,
    suggest_threshold: float = SUGGEST_THRESHOLD,
) -> dict[str, Any]:
    """比较金标准与 AI 判定，返回汇总指标。"""
    predicted = _index(predictions)
    counts: dict[str, dict[str, int]] = {
        name: {"tp": 0, "fp": 0, "fn": 0} for name in CLASSES
    }
    correct = 0
    compared = 0
    reason_hits = 0
    reason_total = 0
    auto_total = 0
    auto_correct = 0
    manual_total = 0
    low_confidence = 0
    missing = 0
    total_tokens = 0
    total_duration_ms = 0

    for item in golden:
        key = str(item.get("id") or item.get("key") or "").strip()
        if not key:
            continue
        expected = _verdict(item.get("v", item.get("verdict")))
        if expected not in CLASSES:
            continue
        compared += 1
        prediction = predicted.get(key)
        if prediction is None:
            missing += 1
            actual = "U"
            confidence = 0.0
        else:
            actual = _verdict(prediction.get("v", prediction.get("verdict")))
            try:
                confidence = float(prediction.get("c", prediction.get("confidence", 0)) or 0)
            except (TypeError, ValueError):
                confidence = 0.0
            try:
                total_tokens += int(prediction.get("tokens", prediction.get("tokenUsed", 0)) or 0)
            except (TypeError, ValueError):
                pass
            try:
                total_duration_ms += int(
                    prediction.get("durationMs", prediction.get("duration_ms", 0)) or 0
                )
            except (TypeError, ValueError):
                pass

        if actual == expected:
            correct += 1
        for name in CLASSES:
            if expected == name and actual == name:
                counts[name]["tp"] += 1
            elif expected == name:
                counts[name]["fn"] += 1
            elif actual == name:
                counts[name]["fp"] += 1

        if expected == "P":
            expected_reason = _reason(item.get("r", item.get("reason"))) or "失误"
            actual_reason = (
                _reason(prediction.get("r", prediction.get("reason"))) if prediction else ""
            )
            if actual == "P":
                reason_total += 1
                if actual_reason == expected_reason:
                    reason_hits += 1

        if prediction is not None and confidence >= auto_threshold:
            auto_total += 1
            if actual == expected:
                auto_correct += 1
        else:
            manual_total += 1
        if confidence < suggest_threshold:
            low_confidence += 1

    per_class = {name: _precision_recall(**counts[name]) for name in CLASSES}
    macro_f1 = round(sum(value["f1"] for value in per_class.values()) / len(CLASSES), 4)
    auto_error_rate = round((auto_total - auto_correct) / auto_total, 4) if auto_total else 0.0
    return {
        "compared": compared,
        "correct": correct,
        "accuracy": round(correct / compared, 4) if compared else 0.0,
        "missing": missing,
        "macroF1": macro_f1,
        "perClass": per_class,
        "reasonAccuracyOnProblem": round(reason_hits / reason_total, 4) if reason_total else 0.0,
        "autoSubmit": {
            "threshold": auto_threshold,
            "count": auto_total,
            "errorRate": auto_error_rate,
        },
        "manualConfirm": {
            "count": manual_total,
            "rate": round(manual_total / compared, 4) if compared else 0.0,
            "suggestThreshold": suggest_threshold,
            "lowConfidenceCount": low_confidence,
        },
        "token": {
            "total": total_tokens,
            "perItem": round(total_tokens / compared, 2) if compared else 0.0,
        },
        "latency": {
            "totalMs": total_duration_ms,
            "perItemMs": round(total_duration_ms / compared, 2) if compared else 0.0,
        },
        "recommendation": (
            "开启高置信自动提交"
            if auto_total >= 10 and auto_error_rate <= 0.05 and manual_total / max(compared, 1) <= 0.3
            else "继续人工确认，扩大金标准样本后复评"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI 审核判定本地评测")
    parser.add_argument("--golden", required=True, help="金标准 JSONL：id/key, v/verdict, r/reason")
    parser.add_argument("--predictions", help="预测 JSONL：id/key, v, r, c, tokens, durationMs")
    parser.add_argument("--audit", help="AI MCP 审计 JSONL；提供时从审计日志读取预测")
    parser.add_argument("--output", help="可选：将指标写入 JSON 文件")
    parser.add_argument("--auto-threshold", type=float, default=AUTO_THRESHOLD)
    parser.add_argument("--suggest-threshold", type=float, default=SUGGEST_THRESHOLD)
    args = parser.parse_args(argv)

    if not args.predictions and not args.audit:
        parser.error("需要 --predictions 或 --audit")
    predictions = (
        load_audit_decisions(args.audit) if args.audit else load_jsonl(args.predictions)
    )
    result = evaluate(
        load_jsonl(args.golden),
        predictions,
        auto_threshold=args.auto_threshold,
        suggest_threshold=args.suggest_threshold,
    )
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    print(payload)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
