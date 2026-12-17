"""Pydantic v2 data contracts for the Topic View (话题视图 / Topic Lens).

Reuses canonical Event, ChannelStat, Chunk, HonestBoundary, and Validation structures
while modeling chronological topic evolution, speaker stances, shifts, and debates.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from auto_distill.models import (
    ChannelStat,
    EvidenceLevel,
    HonestBoundary,
)


class SpeakerStat(BaseModel):
    """Per-speaker participation metrics across matched topic anchors and thread context."""

    sender_id: str
    sender_name: str
    matched_events: int = Field(ge=0)
    thread_events: int = Field(ge=0)
    first_time: datetime
    last_time: datetime


class TopicManifest(BaseModel):
    """Topic workspace extraction overview, coverage stats, and speaker index."""

    schema_version: str = "1.0"
    topic_slug: str
    topic_name: str
    seed_keywords: list[str] = Field(default_factory=list)
    generated_at: datetime
    watermark_end: datetime | None = None
    source_stats: dict[str, dict[str, int]] = Field(default_factory=dict)
    channel_stats: list[ChannelStat] = Field(default_factory=list)
    speaker_stats: list[SpeakerStat] = Field(default_factory=list)
    chunk_count: int = Field(ge=0)
    total_events: int = Field(ge=0)
    matched_events: int = Field(ge=0)
    window_matched_events: int = Field(default=0, ge=0)
    sliced_events: int = Field(ge=0)
    thread_count: int = Field(ge=0)
    keyword_hits: dict[str, int] = Field(default_factory=dict)


class TopicEvidenceClaim(BaseModel):
    """Factual claim or concrete experience anchored to one or more source event IDs."""

    statement: str = Field(min_length=1)
    evidence_level: EvidenceLevel
    evidence_ids: list[str] = Field(min_length=1)
    speaker_ids: list[str] = Field(default_factory=list)
    date_hint: str | None = None


class TimelinePhase(BaseModel):
    """Distinct chronological stage in how the topic was discussed over time."""

    period: str = Field(min_length=1)
    phase_title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    key_events: list[TopicEvidenceClaim] = Field(min_length=1)
    shift_note: str | None = None


class SpeakerStance(BaseModel):
    """Observed stance, concrete experiences, and evolution for one speaker on the topic."""

    speaker_id: str = Field(min_length=1)
    speaker_name: str = Field(min_length=1)
    stance_summary: str = Field(min_length=1)
    claims: list[TopicEvidenceClaim] = Field(min_length=1)
    firsthand_experiences: list[TopicEvidenceClaim] = Field(default_factory=list)
    evolution_note: str | None = None


class DebatePoint(BaseModel):
    """Recurring disagreement or open debate contrasting two concrete positions."""

    question: str = Field(min_length=1)
    position_a: str = Field(min_length=1)
    position_a_evidence_ids: list[str] = Field(min_length=1)
    position_b: str = Field(min_length=1)
    position_b_evidence_ids: list[str] = Field(min_length=1)
    status: Literal["unresolved", "converged", "context_dependent"]
    note: str | None = None


class SpeakerShift(BaseModel):
    """Documented stance change by the same speaker between earlier and later dates."""

    speaker_id: str = Field(min_length=1)
    speaker_name: str = Field(min_length=1)
    earlier_period: str = Field(min_length=1)
    earlier_stance: str = Field(min_length=1)
    earlier_evidence_ids: list[str] = Field(min_length=1)
    later_period: str = Field(min_length=1)
    later_stance: str = Field(min_length=1)
    later_evidence_ids: list[str] = Field(min_length=1)
    trigger_note: str | None = None


class TopicIR(BaseModel):
    """Structured intermediate representation uniting topic reports and multi-speaker Skills."""

    schema_version: str = "1.0"
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,48}$")
    topic_name: str = Field(min_length=1)
    snapshot_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    seed_keywords: list[str] = Field(default_factory=list)
    one_line_summary: str = Field(min_length=1)
    timeline: list[TimelinePhase] = Field(min_length=1)
    speakers: list[SpeakerStance] = Field(min_length=1)
    debates: list[DebatePoint] = Field(default_factory=list)
    shifts: list[SpeakerShift] = Field(default_factory=list)
    consensus: list[TopicEvidenceClaim] = Field(default_factory=list)
    boundaries: HonestBoundary
