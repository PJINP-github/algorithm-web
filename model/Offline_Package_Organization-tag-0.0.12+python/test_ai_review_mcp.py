from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from ai_review_mcp import (
    REASON_TO_LABEL,
    VERDICT_TO_STATUS,
    _export_execute,
    _export_preview,
    _export_undo,
    _list_items,
    _session_version,
    _submit_decisions,
    _undo_batch,
    handle_mcp_request,
)


class FakeSession:
    def __init__(self, tmp_path):
        self.lock = threading.RLock()
        self.temp_root = tmp_path
        self.infer_results = {}
        self.detail_records = {}
        self.category_index = 0
        self.image_index = 0
        self.accuracy = {
            "data": {
                "statistic": [
                    {
                        "algoType": "人员闯入",
                        "imagesData": [
                            {"imageName": "a.jpg", "auditStatus": 0, "recognition": "人员"},
                            {"imageName": "b.jpg", "auditStatus": 1, "recognition": "人员"},
                        ],
                    }
                ]
            }
        }
        self.persisted = 0

    def _current_categories(self):
        return [
            {
                "algoType": stat["algoType"],
                "images": stat.get("imagesData") or [],
            }
            for stat in self.accuracy["data"]["statistic"]
        ]

    def _persist_state(self):
        self.persisted += 1

    def infer_image_path(self, algo_type, image_name):
        return None


class FakeWorkspace:
    def __init__(self, tmp_path):
        self.lock = threading.RLock()
        self.session = FakeSession(tmp_path)
        self.review_output_root = tmp_path / "out"
        self.rebuild_output_root = tmp_path / "rebuild"
        self.exported = None
        self.session.output_root = self.review_output_root
        self.review_output_root.mkdir(exist_ok=True)
        self.rebuild_output_root.mkdir(exist_ok=True)

    def export(self):
        package = self.review_output_root / "reviewed.zip"
        checklist = self.review_output_root / "checklist.xlsx"
        package.write_bytes(b"zip")
        checklist.write_bytes(b"xlsx")
        self.exported = SimpleNamespace(
            package=package, checklist=checklist, orig_images_zip=None
        )
        return self.exported


def test_verdict_and_reason_contract():
    assert VERDICT_TO_STATUS["A"] == 1
    assert VERDICT_TO_STATUS["I"] == 2
    assert VERDICT_TO_STATUS["P"] == 3
    assert VERDICT_TO_STATUS["U"] == 0
    assert REASON_TO_LABEL["OFFSET"] == "偏移"
    assert REASON_TO_LABEL["BLUR"] == "模糊"
    assert REASON_TO_LABEL["OCCLUSION"] == "遮掩"
    assert REASON_TO_LABEL["OTHER"] == "失误"


def test_list_items_defaults_to_unmarked(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    result = _list_items(workspace.session, {"limit": 10})
    assert result["total"] == 1
    assert result["items"][0]["key"] == "人员闯入/a.jpg"
    assert result["items"][0]["statusText"] == "未标注"


def test_submit_dry_run_then_apply_and_undo(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    session = workspace.session
    version = _session_version(session)
    decisions = [
        {"key": "人员闯入/a.jpg", "v": "P", "r": "OTHER", "c": 0.93},
        {"key": "人员闯入/b.jpg", "v": "I", "c": 0.91},
    ]

    preview = _submit_decisions(session, {"decisions": decisions, "dryRun": True})
    assert preview["dryRun"] is True
    assert preview["wouldApply"] == 2
    assert session.accuracy["data"]["statistic"][0]["imagesData"][0]["auditStatus"] == 0

    applied = _submit_decisions(
        session,
        {
            "decisions": decisions,
            "dryRun": False,
            "confirm": True,
            "expectedVersion": version,
        },
    )
    assert applied["applied"] == 2
    images = session.accuracy["data"]["statistic"][0]["imagesData"]
    assert images[0]["auditStatus"] == 3
    assert images[0]["abnormal_type"] == "失误"
    assert images[1]["auditStatus"] == 2
    assert "abnormal_type" not in images[1]
    assert session.persisted == 1
    assert _session_version(session) != version

    undone = _undo_batch(session, {"batchId": applied["batchId"]})
    assert undone["ok"] is True
    assert _session_version(session) == version
    assert session.accuracy["data"]["statistic"][0]["imagesData"][0]["auditStatus"] == 0


def test_submit_requires_confirm(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    try:
        _submit_decisions(
            workspace.session,
            {"decisions": [{"key": "人员闯入/a.jpg", "v": "A"}], "dryRun": False},
        )
    except ValueError as exc:
        assert "confirm=true" in str(exc)
    else:
        raise AssertionError("未要求 confirm")


def test_mcp_tools_list_and_export_preview(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    response = handle_mcp_request(workspace, {"id": 1, "method": "tools/list"})
    names = [tool["name"] for tool in response["result"]["tools"]]
    assert "review.list_items" in names
    assert "export.execute" in names

    preview = _export_preview(workspace, {"kind": "checklist"})
    assert preview["counts"]["unmarked"] == 1
    assert preview["canExport"] is False
    assert preview["confirmToken"]


def test_export_execute_requires_confirm_and_undo(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    session = workspace.session
    blocked_preview = _export_preview(workspace, {"kind": "checklist"})
    assert blocked_preview["canExport"] is False

    try:
        _export_execute(
            workspace,
            {"kind": "checklist", "confirmToken": blocked_preview["confirmToken"]},
        )
    except ValueError as exc:
        assert "未标注" in str(exc)
    else:
        raise AssertionError("未拦截未标注点位")

    _submit_decisions(
        session,
        {
            "decisions": [{"key": "人员闯入/a.jpg", "v": "A"}],
            "dryRun": False,
            "confirm": True,
        },
    )
    preview = _export_preview(workspace, {"kind": "checklist"})
    assert preview["canExport"] is True
    token = preview["confirmToken"]

    result = _export_execute(
        workspace,
        {
            "kind": "checklist",
            "confirmToken": token,
            "expectedVersion": preview["version"],
        },
    )
    assert result["ok"] is True
    assert (tmp_path / "out" / "checklist.xlsx").is_file()

    try:
        _export_execute(
            workspace,
            {
                "kind": "checklist",
                "confirmToken": token,
                "expectedVersion": preview["version"],
            },
        )
    except ValueError as exc:
        assert "无效" in str(exc)
    else:
        raise AssertionError("confirmToken 未失效")

    undone = _export_undo(workspace, {"batchId": result["batchId"]})
    assert undone["ok"] is True
    assert not (tmp_path / "out" / "checklist.xlsx").exists()
    assert workspace.exported is None


def test_submit_result_is_json_serializable(tmp_path):
    workspace = FakeWorkspace(tmp_path)
    response = handle_mcp_request(
        workspace,
        {
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "review.submit_decisions",
                "arguments": {
                    "decisions": [{"key": "人员闯入/a.jpg", "v": "A", "c": 0.99}],
                    "dryRun": True,
                },
            },
        },
    )
    text = response["result"]["content"][0]["text"]
    payload = json.loads(text)
    assert payload["dryRun"] is True
    assert payload["wouldApply"] == 1
