"""Core Pydantic v2 data contracts for auto-distill.

Defines the normalized event stream, chunking/manifest metadata, five-dimension PersonIR
schema, and validation reporting structures shared across every pipeline stage.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SourceType = Literal["group_chat", "direct_chat", "moments", "document"]
EvidenceLevel = Literal["verbatim", "artifact", "inference"]


def normalize_timestamp(value: datetime) -> datetime:
    """Ensure a datetime is timezone-aware, defaulting naive values to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class Event(BaseModel):
    """Normalized single communication event from any input adapter."""

    event_id: str = Field(min_length=1)
    source_type: SourceType
    channel_id: str = Field(min_length=1)
    channel_name: str = Field(min_length=1)
    timestamp: datetime
    sender_id: str = Field(min_length=1)
    sender_name: str = Field(min_length=1)
    is_target: bool
    content: str
    reply_to_id: str | None = None
    reply_to_excerpt: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def _ensure_aware_timestamp(cls, value: datetime) -> datetime:
        """Normalize naive timestamps to UTC so cross-source sorting never raises TypeError."""
        return normalize_timestamp(value)


class ChannelStat(BaseModel):
    """Summary metrics for a single conversation channel or moments stream."""

    channel_id: str
    channel_name: str
    source_type: SourceType
    total_events: int = Field(ge=0)
    target_events: int = Field(ge=0)
    first_time: datetime
    last_time: datetime


class Chunk(BaseModel):
    """Token-bounded transcript slice prepared for agent or subagent reading."""

    chunk_id: str = Field(min_length=1)
    channel_id: str
    channel_name: str
    source_type: SourceType
    start_time: datetime
    end_time: datetime
    event_ids: list[str]
    target_event_count: int = Field(ge=0)
    estimated_chars: int = Field(ge=0)
    rendered_text: str


class ExtractConfig(BaseModel):
    """Persisted ingestion and slicing parameters used to reproduce incremental updates."""

    source: Literal["jsonl", "siwx"]
    input_path: str | None = None
    siwx_dir: str | None = None
    wxid: str | None = None
    include_sources: list[SourceType] = Field(
        default_factory=lambda: ["group_chat", "direct_chat", "moments"]
    )
    include_channels: list[str] = Field(default_factory=list)
    exclude_channels: list[str] = Field(default_factory=list)
    min_target_msgs: int = Field(default=1, ge=0)
    window_before: int = Field(default=2, ge=0)
    window_after: int = Field(default=2, ge=0)
    max_gap_minutes: int = Field(default=30, ge=0)
    max_chunk_chars: int = Field(default=8000, ge=1)
    max_chunk_events: int = Field(default=80, ge=1)
    min_target_chars: int = Field(default=0, ge=0)
    burst_gap_minutes: int = Field(default=3, ge=0)
    recent_days: int = Field(default=0, ge=0)
    recent_min_target_chars: int = Field(default=0, ge=0)
    compact_events: bool = False


class UpdateRecord(BaseModel):
    """Audit record for a single watermark-based incremental update."""

    delta_id: str = Field(min_length=1)
    updated_at: datetime
    previous_watermark: datetime | None = None
    new_watermark: datetime | None = None
    overlap_minutes: int = Field(default=60, ge=0)
    fetched_events: int = Field(ge=0)
    added_events: int = Field(ge=0)
    added_target_events: int = Field(ge=0)
    delta_sliced_events: int = Field(ge=0)
    delta_chunk_count: int = Field(ge=0)
    delta_dir: str = Field(min_length=1)


class Manifest(BaseModel):
    """Workspace extraction overview, source coverage stats, and watermark metadata."""

    schema_version: str = "1.0"
    person_slug: str
    person_name: str
    canonical_ids: list[str]
    generated_at: datetime
    watermark_end: datetime | None = None
    focus_topics: list[str] = Field(default_factory=list)
    source_stats: dict[str, dict[str, int]] = Field(default_factory=dict)
    channel_stats: list[ChannelStat] = Field(default_factory=list)
    chunk_count: int = Field(ge=0)
    total_events: int = Field(ge=0)
    sliced_events: int = Field(ge=0)
    target_events: int = Field(ge=0)
    extract_config: ExtractConfig | None = None
    update_history: list[UpdateRecord] = Field(default_factory=list)


class EvidenceClaim(BaseModel):
    """Factual claim or concrete decision sample anchored to one or more event IDs."""

    statement: str = Field(min_length=1)
    evidence_level: EvidenceLevel
    evidence_ids: list[str] = Field(min_length=1)
    date_hint: str | None = None
    context_note: str | None = None


class BiographyEntry(BaseModel):
    """Biographical event or background fact along the person's timeline."""

    period: str = Field(min_length=1)
    category: Literal["education", "career", "location", "milestone", "other"]
    statement: str = Field(min_length=1)
    evidence_level: EvidenceLevel
    evidence_ids: list[str] = Field(min_length=1)
    context_note: str | None = None


class ExperienceEntry(BaseModel):
    """Concrete experience, place visited, product used, or media consumed with verdict."""

    category: Literal["place", "product_tool", "media_book", "food_lifestyle", "other"]
    item: str = Field(min_length=1)
    verdict: str = Field(min_length=1)
    evidence_level: EvidenceLevel
    evidence_ids: list[str] = Field(min_length=1)
    date_hint: str | None = None


class ValuePrinciple(BaseModel):
    """Observed decision pattern or value stance backed by concrete decision samples."""

    domain: str = Field(min_length=1)
    pattern: str = Field(min_length=1)
    decision_samples: list[EvidenceClaim] = Field(min_length=1)
    anti_patterns: list[str] = Field(default_factory=list)


class VoiceProfile(BaseModel):
    """Expression DNA, linguistic rhythm, and representative verbatim quotes."""

    tone_summary: str = Field(min_length=1)
    speech_patterns: list[str] = Field(default_factory=list)
    catchphrases: list[str] = Field(default_factory=list)
    interaction_habits: list[str] = Field(default_factory=list)
    sample_quotes: list[EvidenceClaim] = Field(min_length=1)


class ConflictEntry(BaseModel):
    """Cross-context contrast, temporal shift, or unresolved tension across sources."""

    topic: str = Field(min_length=1)
    side_a: str = Field(min_length=1)
    side_a_evidence_ids: list[str] = Field(min_length=1)
    side_b: str = Field(min_length=1)
    side_b_evidence_ids: list[str] = Field(min_length=1)
    nature: Literal["cross_context", "temporal_shift", "tension"]
    note: str | None = None


class FocusSection(BaseModel):
    """High-recall thematic findings produced when focus_topics are specified."""

    topic: str = Field(min_length=1)
    findings: list[EvidenceClaim] = Field(min_length=1)


class HonestBoundary(BaseModel):
    """Explicit scope limits preventing downstream fabrication on unseen domains."""

    uncovered_domains: list[str] = Field(default_factory=list)
    low_confidence_areas: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class PersonIR(BaseModel):
    """Structured intermediate representation uniting report generation and Skill compilation."""

    schema_version: str = "1.0"
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,48}$")
    display_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    snapshot_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    one_line_summary: str = Field(min_length=1)
    focus_topics: list[str] = Field(default_factory=list)
    biography: list[BiographyEntry] = Field(default_factory=list)
    experiences: list[ExperienceEntry] = Field(default_factory=list)
    values: list[ValuePrinciple] = Field(default_factory=list)
    voice: VoiceProfile
    conflicts: list[ConflictEntry] = Field(default_factory=list)
    focus_sections: list[FocusSection] = Field(default_factory=list)
    boundaries: HonestBoundary


class ValidationIssue(BaseModel):
    """Single error or warning discovered while checking PersonIR against source events."""

    severity: Literal["error", "warning"]
    field_path: str
    message: str
    evidence_id: str | None = None


class ValidationReport(BaseModel):
    """Aggregate validation outcome before dual-artifact compilation."""

    valid: bool
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    cited_evidence_count: int = Field(ge=0)
    unique_evidence_count: int = Field(ge=0)
