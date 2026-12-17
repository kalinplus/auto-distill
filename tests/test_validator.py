"""Unit tests for deterministic PersonIR anti-hallucination validation.

Uses synthetic fixtures plus fault-injection mutations to confirm dangling IDs,
misattributed group-chat quotes, and malformed IR inputs are caught reliably.
"""

from __future__ import annotations

import json
from pathlib import Path

from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.validator import validate_person_ir
from auto_distill.workspace import run_extract

FIXTURE_EVENTS = Path(__file__).parent / "fixtures" / "synthetic_events.jsonl"
FIXTURE_IR = Path(__file__).parent / "fixtures" / "synthetic_person_ir.json"


def _prepare_workspace(tmp_path: Path) -> Path:
    """Extract the synthetic fixture into an isolated temporary workspace."""
    ws = tmp_path / "ws"
    run_extract(
        adapter=JSONLAdapter(FIXTURE_EVENTS),
        person_slug="chen-mo",
        person_name="陈默",
        workspace_dir=ws,
        focus_topics=["AI 工程实践"],
    )
    return ws


def test_valid_synthetic_person_ir_passes(tmp_path: Path) -> None:
    """Baseline synthetic PersonIR passes validation with zero errors or warnings."""
    ws = _prepare_workspace(tmp_path)
    report = validate_person_ir(FIXTURE_IR, ws / "events.jsonl")
    assert report.valid is True
    assert report.errors == []
    assert report.warnings == []
    assert report.unique_evidence_count >= 10


def test_dangling_evidence_id_fails(tmp_path: Path) -> None:
    """Fault injection: citing a non-existent event_id must fail validation."""
    ws = _prepare_workspace(tmp_path)
    payload = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    payload["biography"][0]["evidence_ids"] = ["G1#9999_FAKE"]

    bad_ir = tmp_path / "bad_dangling.json"
    bad_ir.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    report = validate_person_ir(bad_ir, ws / "events.jsonl")
    assert report.valid is False
    assert any(err.evidence_id == "G1#9999_FAKE" for err in report.errors)


def test_non_target_verbatim_and_voice_quote_fail(tmp_path: Path) -> None:
    """Fault injection: attributing another group member's event as target speech fails."""
    ws = _prepare_workspace(tmp_path)
    payload = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    # G1#1004 belongs to 老周 (is_target=False)
    payload["experiences"][0]["evidence_ids"] = ["G1#1004"]
    payload["voice"]["sample_quotes"][0]["evidence_ids"] = ["G1#1007"]

    bad_ir = tmp_path / "bad_attribution.json"
    bad_ir.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    report = validate_person_ir(bad_ir, ws / "events.jsonl")
    assert report.valid is False
    assert len(report.errors) == 2


def test_missing_focus_topic_and_empty_conflicts_emit_warnings_only(tmp_path: Path) -> None:
    """Missing declared focus_topic and empty multi-source conflicts produce warnings only."""
    ws = _prepare_workspace(tmp_path)
    payload = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    payload["focus_topics"] = ["AI 工程实践", "未提取的专题"]
    payload["conflicts"] = []

    warn_ir = tmp_path / "warn_ir.json"
    warn_ir.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    report = validate_person_ir(warn_ir, ws / "events.jsonl")
    assert report.valid is True
    assert len(report.warnings) == 2


def test_malformed_ir_returns_validation_error_without_crashing(tmp_path: Path) -> None:
    """Malformed JSON yields valid=False with a structured parse error."""
    ws = _prepare_workspace(tmp_path)
    broken_ir = tmp_path / "broken.json"
    broken_ir.write_text("{not-valid-json", encoding="utf-8")

    report = validate_person_ir(broken_ir, ws / "events.jsonl")
    assert report.valid is False
    assert len(report.errors) == 1
