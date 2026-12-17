"""Unit tests for core Pydantic v2 models in auto_distill.models.

Verifies timestamp normalization, slug constraints, and minimum-citation guards
on PersonIR before downstream slicing, validation, or artifact compilation.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from auto_distill.models import Event, PersonIR


def test_event_normalizes_naive_timestamp_to_utc() -> None:
    """Naive timestamps must be promoted to UTC so cross-source sorting never fails."""
    ev = Event(
        event_id="E1",
        source_type="direct_chat",
        channel_id="dm1",
        channel_name="DM",
        timestamp=datetime(2026, 5, 1, 12, 0, 0),
        sender_id="u1",
        sender_name="Alice",
        is_target=True,
        content="hello",
    )
    assert ev.timestamp.tzinfo == UTC


def test_person_ir_rejects_invalid_slug_and_empty_evidence() -> None:
    """Invalid slug formats and uncited sample_quotes must raise ValidationError."""
    base_payload = {
        "slug": "Invalid Slug!",
        "display_name": "测试者",
        "snapshot_date": "2026-06-15",
        "one_line_summary": "summary",
        "voice": {
            "tone_summary": "direct",
            "sample_quotes": [
                {
                    "statement": "sample",
                    "evidence_level": "verbatim",
                    "evidence_ids": ["E1"],
                }
            ],
        },
        "boundaries": {},
    }
    with pytest.raises(ValidationError):
        PersonIR.model_validate(base_payload)

    base_payload["slug"] = "valid-slug"
    base_payload["voice"]["sample_quotes"][0]["evidence_ids"] = []
    with pytest.raises(ValidationError):
        PersonIR.model_validate(base_payload)
