from __future__ import annotations

import json

from ai_review_eval import evaluate, load_audit_decisions, load_jsonl, main
from ai_review_mcp import _submit_decisions


def test_evaluate_reports_metrics(tmp_path):
    golden = [
        {"id": "a", "v": "A"},
        {"id": "b", "v": "I"},
        {"id": "c", "v": "P", "r": "BLUR"},
        {"id": "d", "v": "P", "r": "OTHER"},
    ]
    predictions = [
        {"id": "a", "v": "A", "c": 0.93, "tokens": 40, "durationMs": 100},
        {"id": "b", "v": "I", "c": 0.92, "tokens": 40, "durationMs": 100},
        {"id": "c", "v": "P", "r": "BLUR", "c": 0.91, "tokens": 40, "durationMs": 100},
        {"id": "d", "v": "P", "r": "OFFSET", "c": 0.70, "tokens": 40, "durationMs": 100},
    ]
    report = evaluate(golden, predictions)
    assert report["compared"] == 4
    assert report["accuracy"] == 1.0
    assert report["reasonAccuracyOnProblem"] == 0.5
    assert report["autoSubmit"]["count"] == 3
    assert report["manualConfirm"]["count"] == 1
    assert report["token"]["perItem"] == 40.0
    assert report["latency"]["perItemMs"] == 100.0


def test_evaluate_handles_missing_and_low_confidence():
    report = evaluate(
        [{"id": "a", "v": "A"}, {"id": "b", "v": "I"}],
        [{"id": "a", "v": "A", "c": 0.55}],
    )
    assert report["missing"] == 1
    assert report["manualConfirm"]["count"] == 2
    assert report["autoSubmit"]["count"] == 0


def test_audit_decisions_are_evaluable(tmp_path):
    from test_ai_review_mcp import FakeSession

    session = FakeSession(tmp_path)
    _submit_decisions(
        session,
        {
            "decisions": [{"key": "人员闯入/a.jpg", "v": "A", "c": 0.93}],
            "dryRun": False,
            "confirm": True,
            "model": "test-model",
            "promptVersion": "v1",
            "tokenUsed": 80,
            "durationMs": 200,
        },
    )
    audit = tmp_path / "ai_mcp_audit.jsonl"
    predictions = load_audit_decisions(audit)
    assert len(predictions) == 1
    assert predictions[0]["id"] == "人员闯入/a.jpg"
    assert predictions[0]["tokens"] == 80
    report = evaluate(
        [{"id": "人员闯入/a.jpg", "v": "A"}], predictions
    )
    assert report["accuracy"] == 1.0
    assert report["token"]["total"] == 80


def test_eval_cli_writes_json(tmp_path):
    golden = tmp_path / "golden.jsonl"
    golden.write_text('{"id":"a","v":"A"}\n', encoding="utf-8")
    predictions = tmp_path / "pred.jsonl"
    predictions.write_text(
        '{"id":"a","v":"A","c":0.95,"tokens":10,"durationMs":20}\n',
        encoding="utf-8",
    )
    output = tmp_path / "report.json"
    code = main(
        [
            "--golden",
            str(golden),
            "--predictions",
            str(predictions),
            "--output",
            str(output),
        ]
    )
    assert code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["accuracy"] == 1.0
