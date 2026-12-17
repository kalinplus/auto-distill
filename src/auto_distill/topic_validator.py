"""Deterministic anti-hallucination and speaker-attribution validator for TopicIR.

Ensures every cited evidence_id exists in events.jsonl and enforces strict speaker_id
matching on verbatim claims and stance shifts so opinions are never misattributed.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from pydantic import ValidationError

from auto_distill.models import Event, ValidationIssue, ValidationReport
from auto_distill.topic_models import TopicIR
from auto_distill.workspace import load_events_index

logger = logging.getLogger(__name__)


def _check_topic_ids(
    evidence_ids: list[str],
    field_path: str,
    event_index: dict[str, Event],
    expected_speakers: set[str] | None,
    errors: list[ValidationIssue],
    cited_ids: list[str],
) -> list[Event]:
    """Verify cited IDs exist and optionally match expected sender_ids."""
    matched_events: list[Event] = []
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
        matched_events.append(event)
        if expected_speakers is not None and event.sender_id not in expected_speakers:
            expected_str = ", ".join(sorted(expected_speakers))
            errors.append(
                ValidationIssue(
                    severity="error",
                    field_path=field_path,
                    message=(
                        f"Evidence '{eid}' was sent by '{event.sender_id}' ({event.sender_name}), "
                        f"not declared speaker(s) [{expected_str}]."
                    ),
                    evidence_id=eid,
                )
            )
    return matched_events


def validate_topic_ir(ir_path: Path, events_path: Path) -> ValidationReport:
    """Validate a TopicIR JSON file against canonical workspace/events.jsonl."""
    t0 = time.perf_counter()
    event_index = load_events_index(events_path)
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    try:
        payload = json.loads(ir_path.read_text(encoding="utf-8"))
        ir = TopicIR.model_validate(payload)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        errors.append(
            ValidationIssue(
                severity="error",
                field_path="$",
                message=f"Failed to parse TopicIR: {exc}",
            )
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.warning("[TOPIC-VALIDATE] Parse error for %s in %.1f ms", ir_path, elapsed_ms)
        return ValidationReport(
            valid=False,
            errors=errors,
            warnings=warnings,
            cited_evidence_count=0,
            unique_evidence_count=0,
        )

    cited_ids: list[str] = []

    for p_idx, phase in enumerate(ir.timeline):
        for k_idx, claim in enumerate(phase.key_events):
            expected = (
                set(claim.speaker_ids)
                if claim.speaker_ids and claim.evidence_level == "verbatim"
                else None
            )
            _check_topic_ids(
                claim.evidence_ids,
                f"timeline[{p_idx}].key_events[{k_idx}].evidence_ids",
                event_index,
                expected,
                errors,
                cited_ids,
            )

    for s_idx, speaker in enumerate(ir.speakers):
        expected_set = {speaker.speaker_id}
        for c_idx, claim in enumerate(speaker.claims):
            _check_topic_ids(
                claim.evidence_ids,
                f"speakers[{s_idx}].claims[{c_idx}].evidence_ids",
                event_index,
                expected_set if claim.evidence_level == "verbatim" else None,
                errors,
                cited_ids,
            )
        for e_idx, exp in enumerate(speaker.firsthand_experiences):
            _check_topic_ids(
                exp.evidence_ids,
                f"speakers[{s_idx}].firsthand_experiences[{e_idx}].evidence_ids",
                event_index,
                expected_set if exp.evidence_level == "verbatim" else None,
                errors,
                cited_ids,
            )

    for d_idx, debate in enumerate(ir.debates):
        _check_topic_ids(
            debate.position_a_evidence_ids,
            f"debates[{d_idx}].position_a_evidence_ids",
            event_index,
            None,
            errors,
            cited_ids,
        )
        _check_topic_ids(
            debate.position_b_evidence_ids,
            f"debates[{d_idx}].position_b_evidence_ids",
            event_index,
            None,
            errors,
            cited_ids,
        )

    for sh_idx, shift in enumerate(ir.shifts):
        expected_set = {shift.speaker_id}
        earlier_evs = _check_topic_ids(
            shift.earlier_evidence_ids,
            f"shifts[{sh_idx}].earlier_evidence_ids",
            event_index,
            expected_set,
            errors,
            cited_ids,
        )
        later_evs = _check_topic_ids(
            shift.later_evidence_ids,
            f"shifts[{sh_idx}].later_evidence_ids",
            event_index,
            expected_set,
            errors,
            cited_ids,
        )
        if earlier_evs and later_evs:
            min_earlier = min(ev.timestamp for ev in earlier_evs)
            max_later = max(ev.timestamp for ev in later_evs)
            if min_earlier > max_later:
                warnings.append(
                    ValidationIssue(
                        severity="warning",
                        field_path=f"shifts[{sh_idx}]",
                        message=(
                            f"Shift for '{shift.speaker_name}' has earlier timestamp "
                            f"({min_earlier.date()}) after later timestamp ({max_later.date()})."
                        ),
                    )
                )

    for c_idx, claim in enumerate(ir.consensus):
        expected = (
            set(claim.speaker_ids)
            if claim.speaker_ids and claim.evidence_level == "verbatim"
            else None
        )
        _check_topic_ids(
            claim.evidence_ids,
            f"consensus[{c_idx}].evidence_ids",
            event_index,
            expected,
            errors,
            cited_ids,
        )

    matched_evs = [ev for ev in event_index.values() if ev.metadata.get("topic_match")]
    span_evs = matched_evs or list(event_index.values())
    if len(span_evs) >= 2:
        span_days = (
            max(ev.timestamp for ev in span_evs) - min(ev.timestamp for ev in span_evs)
        ).days
        if span_days >= 90 and len(ir.timeline) < 2:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    field_path="timeline",
                    message=(
                        f"Matched evidence spans {span_days} days, "
                        "but timeline contains fewer than 2 phases."
                    ),
                )
            )

    unique_count = len(set(cited_ids))
    valid = len(errors) == 0
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-VALIDATE] valid=%s errors=%d warnings=%d cited=%d unique=%d in %.1f ms",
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
