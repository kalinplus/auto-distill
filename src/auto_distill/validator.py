"""Deterministic anti-hallucination validator for PersonIR files.

Verifies every cited evidence ID against workspace/events.jsonl before artifact
compilation, blocking fabricated IDs and misattributed group-chat verbatim quotes.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from pydantic import ValidationError

from auto_distill.models import Event, PersonIR, ValidationIssue, ValidationReport
from auto_distill.workspace import load_events_index

logger = logging.getLogger(__name__)


def _check_evidence_ids(
    evidence_ids: list[str],
    field_path: str,
    event_index: dict[str, Event],
    require_target: bool,
    errors: list[ValidationIssue],
    cited_ids: list[str],
) -> None:
    """Validate that cited event IDs exist and satisfy target-attribution constraints."""
    for eid in evidence_ids:
        cited_ids.append(eid)
        event = event_index.get(eid)
        if event is None:
            errors.append(
                ValidationIssue(
                    severity="error",
                    field_path=field_path,
                    message=f"Cited evidence_id '{eid}' does not exist in events.jsonl.",
                    evidence_id=eid,
                )
            )
            continue
        if require_target and not event.is_target:
            errors.append(
                ValidationIssue(
                    severity="error",
                    field_path=field_path,
                    message=(
                        f"Evidence '{eid}' belongs to '{event.sender_name}' (is_target=False) "
                        "and cannot be cited as target verbatim speech."
                    ),
                    evidence_id=eid,
                )
            )


def validate_person_ir(ir_path: Path, events_path: Path) -> ValidationReport:
    """Validate a PersonIR JSON file against source events.jsonl.

    Args:
        ir_path: Path to person_ir.json.
        events_path: Path to workspace/events.jsonl containing all canonical raw events.

    Returns:
        ValidationReport containing errors (which fail validation), non-fatal warnings,
        and citation counts. Schema or JSON parse errors are returned in the report
        rather than raising unhandled exceptions.
    """
    t0 = time.perf_counter()
    event_index = load_events_index(events_path)
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    try:
        raw_text = ir_path.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        ir = PersonIR.model_validate(payload)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        errors.append(
            ValidationIssue(
                severity="error",
                field_path="$",
                message=f"Failed to parse PersonIR: {exc}",
            )
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.warning("[VALIDATE] Parse error for %s in %.1f ms", ir_path, elapsed_ms)
        return ValidationReport(
            valid=False,
            errors=errors,
            warnings=warnings,
            cited_evidence_count=0,
            unique_evidence_count=0,
        )

    cited_ids: list[str] = []

    for idx, entry in enumerate(ir.biography):
        _check_evidence_ids(
            entry.evidence_ids,
            f"biography[{idx}].evidence_ids",
            event_index,
            require_target=(entry.evidence_level == "verbatim"),
            errors=errors,
            cited_ids=cited_ids,
        )

    for idx, entry in enumerate(ir.experiences):
        _check_evidence_ids(
            entry.evidence_ids,
            f"experiences[{idx}].evidence_ids",
            event_index,
            require_target=(entry.evidence_level == "verbatim"),
            errors=errors,
            cited_ids=cited_ids,
        )

    for idx, principle in enumerate(ir.values):
        for s_idx, sample in enumerate(principle.decision_samples):
            _check_evidence_ids(
                sample.evidence_ids,
                f"values[{idx}].decision_samples[{s_idx}].evidence_ids",
                event_index,
                require_target=(sample.evidence_level == "verbatim"),
                errors=errors,
                cited_ids=cited_ids,
            )

    for idx, quote in enumerate(ir.voice.sample_quotes):
        # Voice sample quotes represent how the target speaks, so all citations must be target.
        _check_evidence_ids(
            quote.evidence_ids,
            f"voice.sample_quotes[{idx}].evidence_ids",
            event_index,
            require_target=True,
            errors=errors,
            cited_ids=cited_ids,
        )

    for idx, conflict in enumerate(ir.conflicts):
        _check_evidence_ids(
            conflict.side_a_evidence_ids,
            f"conflicts[{idx}].side_a_evidence_ids",
            event_index,
            require_target=False,
            errors=errors,
            cited_ids=cited_ids,
        )
        _check_evidence_ids(
            conflict.side_b_evidence_ids,
            f"conflicts[{idx}].side_b_evidence_ids",
            event_index,
            require_target=False,
            errors=errors,
            cited_ids=cited_ids,
        )

    for idx, section in enumerate(ir.focus_sections):
        for f_idx, finding in enumerate(section.findings):
            _check_evidence_ids(
                finding.evidence_ids,
                f"focus_sections[{idx}].findings[{f_idx}].evidence_ids",
                event_index,
                require_target=(finding.evidence_level == "verbatim"),
                errors=errors,
                cited_ids=cited_ids,
            )

    present_topics = {section.topic for section in ir.focus_sections}
    for topic in ir.focus_topics:
        if topic not in present_topics:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    field_path="focus_sections",
                    message=f"Declared focus_topic '{topic}' has no matching FocusSection.",
                )
            )

    target_source_types = {ev.source_type for ev in event_index.values() if ev.is_target}
    if len(target_source_types) >= 2 and not ir.conflicts:
        warnings.append(
            ValidationIssue(
                severity="warning",
                field_path="conflicts",
                message=(
                    f"Target has events across {len(target_source_types)} source types "
                    "but conflicts is empty."
                ),
            )
        )

    unique_count = len(set(cited_ids))
    valid = len(errors) == 0
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[VALIDATE] valid=%s errors=%d warnings=%d cited=%d unique=%d in %.1f ms",
        valid,
        len(errors),
        len(warnings),
        len(cited_ids),
        unique_count,
        elapsed_ms,
    )
    return ValidationReport(
        valid=valid,
        errors=errors,
        warnings=warnings,
        cited_evidence_count=len(cited_ids),
        unique_evidence_count=unique_count,
    )
