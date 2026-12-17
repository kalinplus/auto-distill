"""Deterministic cross-snapshot diffing and changelog rendering for PersonIR files."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, Field

from auto_distill.models import (
    BiographyEntry,
    ConflictEntry,
    Event,
    EvidenceClaim,
    ExperienceEntry,
    PersonIR,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class ScalarChange(BaseModel):
    """Single scalar metadata or summary field change between two IR snapshots."""

    field: str
    old: str
    new: str


class ListDiff(BaseModel):
    """Ordered set difference for flat string lists."""

    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """Return True when neither additions nor removals occurred."""
        return not self.added and not self.removed


class ClaimChange(BaseModel):
    """Added, removed, or modified EvidenceClaim entry."""

    status: Literal["added", "removed", "modified"]
    old_statement: str | None = None
    new_statement: str | None = None
    old_date_hint: str | None = None
    new_date_hint: str | None = None
    added_evidence_ids: list[str] = Field(default_factory=list)
    removed_evidence_ids: list[str] = Field(default_factory=list)


class BiographyChange(BaseModel):
    """Added, removed, or modified BiographyEntry."""

    status: Literal["added", "removed", "modified"]
    category: str
    old_period: str | None = None
    new_period: str | None = None
    old_statement: str | None = None
    new_statement: str | None = None
    added_evidence_ids: list[str] = Field(default_factory=list)
    removed_evidence_ids: list[str] = Field(default_factory=list)


class ExperienceChange(BaseModel):
    """Added, removed, or modified ExperienceEntry."""

    status: Literal["added", "removed", "modified"]
    category: str
    old_item: str | None = None
    new_item: str | None = None
    old_verdict: str | None = None
    new_verdict: str | None = None
    old_date_hint: str | None = None
    new_date_hint: str | None = None
    added_evidence_ids: list[str] = Field(default_factory=list)
    removed_evidence_ids: list[str] = Field(default_factory=list)


class ValuePrincipleChange(BaseModel):
    """Added, removed, or modified ValuePrinciple domain."""

    status: Literal["added", "removed", "modified"]
    domain: str
    old_pattern: str | None = None
    new_pattern: str | None = None
    sample_changes: list[ClaimChange] = Field(default_factory=list)
    anti_patterns: ListDiff = Field(default_factory=ListDiff)


class VoiceDiff(BaseModel):
    """Diff across VoiceProfile summary, patterns, catchphrases, habits, and quotes."""

    tone_summary_changed: ScalarChange | None = None
    speech_patterns: ListDiff = Field(default_factory=ListDiff)
    catchphrases: ListDiff = Field(default_factory=ListDiff)
    interaction_habits: ListDiff = Field(default_factory=ListDiff)
    quote_changes: list[ClaimChange] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """Return True when voice has no differences."""
        return (
            self.tone_summary_changed is None
            and self.speech_patterns.is_empty
            and self.catchphrases.is_empty
            and self.interaction_habits.is_empty
            and not self.quote_changes
        )


class ConflictChange(BaseModel):
    """Added, removed, or modified ConflictEntry."""

    status: Literal["added", "removed", "modified"]
    old_topic: str | None = None
    new_topic: str | None = None
    old_nature: str | None = None
    new_nature: str | None = None
    old_side_a: str | None = None
    new_side_a: str | None = None
    old_side_b: str | None = None
    new_side_b: str | None = None
    added_evidence_ids: list[str] = Field(default_factory=list)
    removed_evidence_ids: list[str] = Field(default_factory=list)


class FocusSectionChange(BaseModel):
    """Added, removed, or modified FocusSection topic."""

    status: Literal["added", "removed", "modified"]
    topic: str
    finding_changes: list[ClaimChange] = Field(default_factory=list)


class BoundariesDiff(BaseModel):
    """Diff across HonestBoundary sections."""

    uncovered_domains: ListDiff = Field(default_factory=ListDiff)
    low_confidence_areas: ListDiff = Field(default_factory=ListDiff)
    caveats: ListDiff = Field(default_factory=ListDiff)

    @property
    def is_empty(self) -> bool:
        """Return True when no boundary entries changed."""
        return (
            self.uncovered_domains.is_empty
            and self.low_confidence_areas.is_empty
            and self.caveats.is_empty
        )


class PersonIRDiff(BaseModel):
    """Complete semantic diff between two PersonIR snapshots."""

    slug: str
    display_name: str
    old_snapshot_date: str
    new_snapshot_date: str
    has_changes: bool
    metadata_changes: list[ScalarChange] = Field(default_factory=list)
    aliases_diff: ListDiff = Field(default_factory=ListDiff)
    focus_topics_diff: ListDiff = Field(default_factory=ListDiff)
    old_unique_evidence_count: int
    new_unique_evidence_count: int
    added_evidence_ids: list[str] = Field(default_factory=list)
    removed_evidence_ids: list[str] = Field(default_factory=list)
    biography_changes: list[BiographyChange] = Field(default_factory=list)
    experience_changes: list[ExperienceChange] = Field(default_factory=list)
    value_changes: list[ValuePrincipleChange] = Field(default_factory=list)
    voice_diff: VoiceDiff = Field(default_factory=VoiceDiff)
    conflict_changes: list[ConflictChange] = Field(default_factory=list)
    focus_section_changes: list[FocusSectionChange] = Field(default_factory=list)
    boundaries_diff: BoundariesDiff = Field(default_factory=BoundariesDiff)


def _collect_cited_ids(ir: PersonIR) -> set[str]:
    """Collect all unique cited evidence IDs referenced in a PersonIR."""
    ids: set[str] = set()
    for bio in ir.biography:
        ids.update(bio.evidence_ids)
    for exp in ir.experiences:
        ids.update(exp.evidence_ids)
    for val in ir.values:
        for sample in val.decision_samples:
            ids.update(sample.evidence_ids)
    for quote in ir.voice.sample_quotes:
        ids.update(quote.evidence_ids)
    for conflict in ir.conflicts:
        ids.update(conflict.side_a_evidence_ids)
        ids.update(conflict.side_b_evidence_ids)
    for section in ir.focus_sections:
        for finding in section.findings:
            ids.update(finding.evidence_ids)
    return ids


def _diff_str_list(old_items: list[str], new_items: list[str]) -> ListDiff:
    """Compute order-preserving string additions and removals."""
    old_set = set(old_items)
    new_set = set(new_items)
    added: list[str] = []
    seen_add: set[str] = set()
    for item in new_items:
        if item not in old_set and item not in seen_add:
            added.append(item)
            seen_add.add(item)

    removed: list[str] = []
    seen_rem: set[str] = set()
    for item in old_items:
        if item not in new_set and item not in seen_rem:
            removed.append(item)
            seen_rem.add(item)

    return ListDiff(added=added, removed=removed)


def _pair_entries(
    old_items: list[_T],
    new_items: list[_T],
    exact_key_fn: Callable[[_T], object],
    group_key_fn: Callable[[_T], object],
    evidence_ids_fn: Callable[[_T], set[str]],
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Pair items across snapshots via exact key match first, then evidence overlap."""
    used_old: set[int] = set()
    used_new: set[int] = set()
    matched: list[tuple[int, int]] = []

    new_by_key: dict[object, list[int]] = {}
    for j, item in enumerate(new_items):
        new_by_key.setdefault(exact_key_fn(item), []).append(j)

    # Pass 1: greedy 1-to-1 exact key matching.
    for i, old_item in enumerate(old_items):
        candidates = new_by_key.get(exact_key_fn(old_item), [])
        for j in candidates:
            if j not in used_new:
                matched.append((i, j))
                used_old.add(i)
                used_new.add(j)
                break

    # Pass 2: among unmatched items sharing group_key, match by highest evidence Jaccard.
    scored_pairs: list[tuple[float, int, int]] = []
    for i, old_item in enumerate(old_items):
        if i in used_old:
            continue
        old_group = group_key_fn(old_item)
        old_eids = evidence_ids_fn(old_item)
        if not old_eids:
            continue
        for j, new_item in enumerate(new_items):
            if j in used_new or group_key_fn(new_item) != old_group:
                continue
            new_eids = evidence_ids_fn(new_item)
            inter = len(old_eids & new_eids)
            if inter > 0:
                jaccard = inter / len(old_eids | new_eids)
                scored_pairs.append((jaccard, i, j))

    scored_pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    for _score, i, j in scored_pairs:
        if i in used_old or j in used_new:
            continue
        matched.append((i, j))
        used_old.add(i)
        used_new.add(j)

    removed_indices = [i for i in range(len(old_items)) if i not in used_old]
    added_indices = [j for j in range(len(new_items)) if j not in used_new]
    return matched, removed_indices, added_indices


def _id_delta(old_ids: list[str], new_ids: list[str]) -> tuple[list[str], list[str]]:
    """Return sorted (added_ids, removed_ids) between two ID lists."""
    old_set = set(old_ids)
    new_set = set(new_ids)
    return sorted(new_set - old_set), sorted(old_set - new_set)


def _diff_claims(
    old_claims: list[EvidenceClaim], new_claims: list[EvidenceClaim]
) -> list[ClaimChange]:
    """Diff two EvidenceClaim lists using statement pairing then evidence overlap."""
    matched, rem_idx, add_idx = _pair_entries(
        old_claims,
        new_claims,
        exact_key_fn=lambda c: c.statement,
        group_key_fn=lambda _c: "claim",
        evidence_ids_fn=lambda c: set(c.evidence_ids),
    )
    changes: list[ClaimChange] = []
    for i, j in matched:
        o, n = old_claims[i], new_claims[j]
        if o.model_dump() != n.model_dump():
            added_ids, removed_ids = _id_delta(o.evidence_ids, n.evidence_ids)
            changes.append(
                ClaimChange(
                    status="modified",
                    old_statement=o.statement,
                    new_statement=n.statement,
                    old_date_hint=o.date_hint,
                    new_date_hint=n.date_hint,
                    added_evidence_ids=added_ids,
                    removed_evidence_ids=removed_ids,
                )
            )
    for j in add_idx:
        n = new_claims[j]
        changes.append(
            ClaimChange(
                status="added",
                new_statement=n.statement,
                new_date_hint=n.date_hint,
                added_evidence_ids=sorted(set(n.evidence_ids)),
            )
        )
    for i in rem_idx:
        o = old_claims[i]
        changes.append(
            ClaimChange(
                status="removed",
                old_statement=o.statement,
                old_date_hint=o.date_hint,
                removed_evidence_ids=sorted(set(o.evidence_ids)),
            )
        )
    return changes


def _diff_biography(
    old_list: list[BiographyEntry], new_list: list[BiographyEntry]
) -> list[BiographyChange]:
    """Diff BiographyEntry lists."""
    matched, rem_idx, add_idx = _pair_entries(
        old_list,
        new_list,
        exact_key_fn=lambda b: (b.category, b.period, b.statement),
        group_key_fn=lambda b: b.category,
        evidence_ids_fn=lambda b: set(b.evidence_ids),
    )
    changes: list[BiographyChange] = []
    for i, j in matched:
        o, n = old_list[i], new_list[j]
        if o.model_dump() != n.model_dump():
            added_ids, removed_ids = _id_delta(o.evidence_ids, n.evidence_ids)
            changes.append(
                BiographyChange(
                    status="modified",
                    category=n.category,
                    old_period=o.period,
                    new_period=n.period,
                    old_statement=o.statement,
                    new_statement=n.statement,
                    added_evidence_ids=added_ids,
                    removed_evidence_ids=removed_ids,
                )
            )
    for j in add_idx:
        n = new_list[j]
        changes.append(
            BiographyChange(
                status="added",
                category=n.category,
                new_period=n.period,
                new_statement=n.statement,
                added_evidence_ids=sorted(set(n.evidence_ids)),
            )
        )
    for i in rem_idx:
        o = old_list[i]
        changes.append(
            BiographyChange(
                status="removed",
                category=o.category,
                old_period=o.period,
                old_statement=o.statement,
                removed_evidence_ids=sorted(set(o.evidence_ids)),
            )
        )
    return changes


def _diff_experiences(
    old_list: list[ExperienceEntry], new_list: list[ExperienceEntry]
) -> list[ExperienceChange]:
    """Diff ExperienceEntry lists."""
    matched, rem_idx, add_idx = _pair_entries(
        old_list,
        new_list,
        exact_key_fn=lambda e: (e.category, e.item),
        group_key_fn=lambda e: e.category,
        evidence_ids_fn=lambda e: set(e.evidence_ids),
    )
    changes: list[ExperienceChange] = []
    for i, j in matched:
        o, n = old_list[i], new_list[j]
        if o.model_dump() != n.model_dump():
            added_ids, removed_ids = _id_delta(o.evidence_ids, n.evidence_ids)
            changes.append(
                ExperienceChange(
                    status="modified",
                    category=n.category,
                    old_item=o.item,
                    new_item=n.item,
                    old_verdict=o.verdict,
                    new_verdict=n.verdict,
                    old_date_hint=o.date_hint,
                    new_date_hint=n.date_hint,
                    added_evidence_ids=added_ids,
                    removed_evidence_ids=removed_ids,
                )
            )
    for j in add_idx:
        n = new_list[j]
        changes.append(
            ExperienceChange(
                status="added",
                category=n.category,
                new_item=n.item,
                new_verdict=n.verdict,
                new_date_hint=n.date_hint,
                added_evidence_ids=sorted(set(n.evidence_ids)),
            )
        )
    for i in rem_idx:
        o = old_list[i]
        changes.append(
            ExperienceChange(
                status="removed",
                category=o.category,
                old_item=o.item,
                old_verdict=o.verdict,
                old_date_hint=o.date_hint,
                removed_evidence_ids=sorted(set(o.evidence_ids)),
            )
        )
    return changes


def _diff_conflicts(
    old_list: list[ConflictEntry], new_list: list[ConflictEntry]
) -> list[ConflictChange]:
    """Diff ConflictEntry lists."""
    matched, rem_idx, add_idx = _pair_entries(
        old_list,
        new_list,
        exact_key_fn=lambda c: c.topic,
        group_key_fn=lambda c: c.nature,
        evidence_ids_fn=lambda c: set(c.side_a_evidence_ids) | set(c.side_b_evidence_ids),
    )
    changes: list[ConflictChange] = []
    for i, j in matched:
        o, n = old_list[i], new_list[j]
        if o.model_dump() != n.model_dump():
            added_ids, removed_ids = _id_delta(
                o.side_a_evidence_ids + o.side_b_evidence_ids,
                n.side_a_evidence_ids + n.side_b_evidence_ids,
            )
            changes.append(
                ConflictChange(
                    status="modified",
                    old_topic=o.topic,
                    new_topic=n.topic,
                    old_nature=o.nature,
                    new_nature=n.nature,
                    old_side_a=o.side_a,
                    new_side_a=n.side_a,
                    old_side_b=o.side_b,
                    new_side_b=n.side_b,
                    added_evidence_ids=added_ids,
                    removed_evidence_ids=removed_ids,
                )
            )
    for j in add_idx:
        n = new_list[j]
        changes.append(
            ConflictChange(
                status="added",
                new_topic=n.topic,
                new_nature=n.nature,
                new_side_a=n.side_a,
                new_side_b=n.side_b,
                added_evidence_ids=sorted(set(n.side_a_evidence_ids) | set(n.side_b_evidence_ids)),
            )
        )
    for i in rem_idx:
        o = old_list[i]
        changes.append(
            ConflictChange(
                status="removed",
                old_topic=o.topic,
                old_nature=o.nature,
                old_side_a=o.side_a,
                old_side_b=o.side_b,
                removed_evidence_ids=sorted(
                    set(o.side_a_evidence_ids) | set(o.side_b_evidence_ids)
                ),
            )
        )
    return changes


def diff_person_ir(old_ir: PersonIR, new_ir: PersonIR) -> PersonIRDiff:
    """Compute a structured semantic diff between two PersonIR snapshots."""
    t0 = time.perf_counter()

    metadata_changes: list[ScalarChange] = []
    for field_name in ("display_name", "snapshot_date", "one_line_summary"):
        old_val = getattr(old_ir, field_name)
        new_val = getattr(new_ir, field_name)
        if old_val != new_val:
            metadata_changes.append(ScalarChange(field=field_name, old=old_val, new=new_val))

    aliases_diff = _diff_str_list(old_ir.aliases, new_ir.aliases)
    focus_topics_diff = _diff_str_list(old_ir.focus_topics, new_ir.focus_topics)

    old_eids = _collect_cited_ids(old_ir)
    new_eids = _collect_cited_ids(new_ir)
    added_eids = sorted(new_eids - old_eids)
    removed_eids = sorted(old_eids - new_eids)

    biography_changes = _diff_biography(old_ir.biography, new_ir.biography)
    experience_changes = _diff_experiences(old_ir.experiences, new_ir.experiences)

    # Values diff
    val_matched, val_rem, val_add = _pair_entries(
        old_ir.values,
        new_ir.values,
        exact_key_fn=lambda v: v.domain,
        group_key_fn=lambda v: v.domain,
        evidence_ids_fn=lambda v: {eid for s in v.decision_samples for eid in s.evidence_ids},
    )
    value_changes: list[ValuePrincipleChange] = []
    for i, j in val_matched:
        o, n = old_ir.values[i], new_ir.values[j]
        sample_changes = _diff_claims(o.decision_samples, n.decision_samples)
        anti_diff = _diff_str_list(o.anti_patterns, n.anti_patterns)
        if o.pattern != n.pattern or sample_changes or not anti_diff.is_empty:
            value_changes.append(
                ValuePrincipleChange(
                    status="modified",
                    domain=n.domain,
                    old_pattern=o.pattern if o.pattern != n.pattern else None,
                    new_pattern=n.pattern if o.pattern != n.pattern else None,
                    sample_changes=sample_changes,
                    anti_patterns=anti_diff,
                )
            )
    for j in val_add:
        n = new_ir.values[j]
        value_changes.append(
            ValuePrincipleChange(
                status="added",
                domain=n.domain,
                new_pattern=n.pattern,
                sample_changes=_diff_claims([], n.decision_samples),
                anti_patterns=_diff_str_list([], n.anti_patterns),
            )
        )
    for i in val_rem:
        o = old_ir.values[i]
        value_changes.append(
            ValuePrincipleChange(
                status="removed",
                domain=o.domain,
                old_pattern=o.pattern,
                sample_changes=_diff_claims(o.decision_samples, []),
                anti_patterns=_diff_str_list(o.anti_patterns, []),
            )
        )

    voice_diff = VoiceDiff(
        tone_summary_changed=(
            ScalarChange(
                field="tone_summary",
                old=old_ir.voice.tone_summary,
                new=new_ir.voice.tone_summary,
            )
            if old_ir.voice.tone_summary != new_ir.voice.tone_summary
            else None
        ),
        speech_patterns=_diff_str_list(old_ir.voice.speech_patterns, new_ir.voice.speech_patterns),
        catchphrases=_diff_str_list(old_ir.voice.catchphrases, new_ir.voice.catchphrases),
        interaction_habits=_diff_str_list(
            old_ir.voice.interaction_habits, new_ir.voice.interaction_habits
        ),
        quote_changes=_diff_claims(old_ir.voice.sample_quotes, new_ir.voice.sample_quotes),
    )

    conflict_changes = _diff_conflicts(old_ir.conflicts, new_ir.conflicts)

    # Focus sections diff
    fs_matched, fs_rem, fs_add = _pair_entries(
        old_ir.focus_sections,
        new_ir.focus_sections,
        exact_key_fn=lambda s: s.topic,
        group_key_fn=lambda s: s.topic,
        evidence_ids_fn=lambda s: {eid for f in s.findings for eid in f.evidence_ids},
    )
    focus_section_changes: list[FocusSectionChange] = []
    for i, j in fs_matched:
        o, n = old_ir.focus_sections[i], new_ir.focus_sections[j]
        f_changes = _diff_claims(o.findings, n.findings)
        if f_changes:
            focus_section_changes.append(
                FocusSectionChange(status="modified", topic=n.topic, finding_changes=f_changes)
            )
    for j in fs_add:
        n = new_ir.focus_sections[j]
        focus_section_changes.append(
            FocusSectionChange(
                status="added", topic=n.topic, finding_changes=_diff_claims([], n.findings)
            )
        )
    for i in fs_rem:
        o = old_ir.focus_sections[i]
        focus_section_changes.append(
            FocusSectionChange(
                status="removed", topic=o.topic, finding_changes=_diff_claims(o.findings, [])
            )
        )

    boundaries_diff = BoundariesDiff(
        uncovered_domains=_diff_str_list(
            old_ir.boundaries.uncovered_domains, new_ir.boundaries.uncovered_domains
        ),
        low_confidence_areas=_diff_str_list(
            old_ir.boundaries.low_confidence_areas, new_ir.boundaries.low_confidence_areas
        ),
        caveats=_diff_str_list(old_ir.boundaries.caveats, new_ir.boundaries.caveats),
    )

    has_changes = any(
        [
            bool(metadata_changes),
            not aliases_diff.is_empty,
            not focus_topics_diff.is_empty,
            bool(added_eids),
            bool(removed_eids),
            bool(biography_changes),
            bool(experience_changes),
            bool(value_changes),
            not voice_diff.is_empty,
            bool(conflict_changes),
            bool(focus_section_changes),
            not boundaries_diff.is_empty,
        ]
    )

    diff = PersonIRDiff(
        slug=new_ir.slug,
        display_name=new_ir.display_name,
        old_snapshot_date=old_ir.snapshot_date,
        new_snapshot_date=new_ir.snapshot_date,
        has_changes=has_changes,
        metadata_changes=metadata_changes,
        aliases_diff=aliases_diff,
        focus_topics_diff=focus_topics_diff,
        old_unique_evidence_count=len(old_eids),
        new_unique_evidence_count=len(new_eids),
        added_evidence_ids=added_eids,
        removed_evidence_ids=removed_eids,
        biography_changes=biography_changes,
        experience_changes=experience_changes,
        value_changes=value_changes,
        voice_diff=voice_diff,
        conflict_changes=conflict_changes,
        focus_section_changes=focus_section_changes,
        boundaries_diff=boundaries_diff,
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[DIFF] Compared %s (%s -> %s): has_changes=%s (+%d/-%d evidence) in %.1f ms",
        diff.slug,
        diff.old_snapshot_date,
        diff.new_snapshot_date,
        diff.has_changes,
        len(diff.added_evidence_ids),
        len(diff.removed_evidence_ids),
        elapsed_ms,
    )
    return diff


def diff_person_ir_files(old_path: Path, new_path: Path) -> PersonIRDiff:
    """Load two PersonIR JSON files and compute their semantic diff."""
    old_ir = PersonIR.model_validate_json(old_path.read_text(encoding="utf-8"))
    new_ir = PersonIR.model_validate_json(new_path.read_text(encoding="utf-8"))
    return diff_person_ir(old_ir, new_ir)


def _format_id_list(ids: list[str]) -> str:
    """Format evidence IDs concisely for changelog lines."""
    return ", ".join(f"`{eid}`" for eid in ids) if ids else "无"


def _render_claim_lines(changes: list[ClaimChange], prefix: str = "- ") -> list[str]:
    """Format ClaimChange entries into Markdown bullet lines."""
    lines: list[str] = []
    for ch in changes:
        if ch.status == "added":
            lines.append(
                f"{prefix}**[新增]** {ch.new_statement}"
                f"（证据：{_format_id_list(ch.added_evidence_ids)}）"
            )
        elif ch.status == "removed":
            lines.append(
                f"{prefix}**[移除]** {ch.old_statement}"
                f"（原证据：{_format_id_list(ch.removed_evidence_ids)}）"
            )
        else:
            delta_parts: list[str] = []
            if ch.added_evidence_ids:
                delta_parts.append(f"+证据 {_format_id_list(ch.added_evidence_ids)}")
            if ch.removed_evidence_ids:
                delta_parts.append(f"-证据 {_format_id_list(ch.removed_evidence_ids)}")
            if ch.old_date_hint != ch.new_date_hint:
                delta_parts.append(f"时间范围 `{ch.old_date_hint}` -> `{ch.new_date_hint}`")
            suffix = f"（{'；'.join(delta_parts)}）" if delta_parts else ""
            if ch.old_statement != ch.new_statement:
                lines.append(
                    f"{prefix}**[更新]** {ch.new_statement}（原：{ch.old_statement}）{suffix}"
                )
            else:
                lines.append(f"{prefix}**[更新]** {ch.new_statement}{suffix}")
    return lines


def render_changelog_markdown(
    diff: PersonIRDiff,
    event_index: dict[str, Event] | None = None,
) -> str:
    """Render a human-readable Chinese Markdown changelog from PersonIRDiff."""
    lines: list[str] = [
        f"# 人物档案变更日志：{diff.display_name}（`{diff.slug}`）",
        "",
        "| 维度 | 变化概况 |",
        "| :--- | :--- |",
        f"| 快照跨度 | `{diff.old_snapshot_date}` -> `{diff.new_snapshot_date}` |",
        f"| 引用证据总数 | {diff.old_unique_evidence_count} -> {diff.new_unique_evidence_count}"
        f"（+{len(diff.added_evidence_ids)} / -{len(diff.removed_evidence_ids)}） |",
        f"| 经历时间线变动 | {len(diff.biography_changes)} 条 |",
        f"| 体验清单变动 | {len(diff.experience_changes)} 条 |",
        f"| 三观领域变动 | {len(diff.value_changes)} 项 |",
        f"| 反差与演变变动 | {len(diff.conflict_changes)} 条 |",
        "",
    ]

    if not diff.has_changes:
        lines.extend(["> 两版快照无结构性变化。", ""])
        return "\n".join(lines)

    has_header_changes = (
        diff.metadata_changes
        or not diff.aliases_diff.is_empty
        or not diff.focus_topics_diff.is_empty
    )
    if has_header_changes:
        lines.extend(["## 一、基础信息变更", ""])
        for mc in diff.metadata_changes:
            lines.append(f"- `{mc.field}`：`{mc.old}` -> `{mc.new}`")
        if diff.aliases_diff.added:
            lines.append(f"- **新增别名**：{'、'.join(diff.aliases_diff.added)}")
        if diff.aliases_diff.removed:
            lines.append(f"- **移除别名**：{'、'.join(diff.aliases_diff.removed)}")
        if diff.focus_topics_diff.added:
            lines.append(f"- **新增专题放大镜**：{'、'.join(diff.focus_topics_diff.added)}")
        if diff.focus_topics_diff.removed:
            lines.append(f"- **移除专题放大镜**：{'、'.join(diff.focus_topics_diff.removed)}")
        lines.append("")

    if diff.biography_changes:
        lines.extend(["## 二、个人经历与时间线变更", ""])
        for bio in diff.biography_changes:
            if bio.status == "added":
                lines.append(
                    f"- **[新增 · {bio.category}]** `{bio.new_period}`：{bio.new_statement}"
                    f"（证据：{_format_id_list(bio.added_evidence_ids)}）"
                )
            elif bio.status == "removed":
                lines.append(
                    f"- **[移除 · {bio.category}]** `{bio.old_period}`：{bio.old_statement}"
                )
            else:
                lines.append(
                    f"- **[更新 · {bio.category}]** `{bio.new_period}`：{bio.new_statement}"
                    f"（+证据 {_format_id_list(bio.added_evidence_ids)}）"
                )
        lines.append("")

    if diff.experience_changes:
        lines.extend(["## 三、体验与品味清单变更", ""])
        for exp in diff.experience_changes:
            if exp.status == "added":
                lines.append(
                    f"- **[新增 · {exp.category}]** **{exp.new_item}**：{exp.new_verdict}"
                    f"（证据：{_format_id_list(exp.added_evidence_ids)}）"
                )
            elif exp.status == "removed":
                lines.append(f"- **[移除 · {exp.category}]** **{exp.old_item}**：{exp.old_verdict}")
            else:
                lines.append(
                    f"- **[更新 · {exp.category}]** **{exp.new_item}**：{exp.new_verdict}"
                    f"（+证据 {_format_id_list(exp.added_evidence_ids)}）"
                )
        lines.append("")

    if diff.value_changes:
        lines.extend(["## 四、三观与决策样本变更", ""])
        for val in diff.value_changes:
            tag = {"added": "新增领域", "removed": "移除领域", "modified": "更新领域"}[val.status]
            lines.append(f"### [{tag}] {val.domain}")
            lines.append("")
            if val.new_pattern and val.old_pattern:
                lines.append(f"- 判断模式调整：{val.new_pattern}（原：{val.old_pattern}）")
            elif val.new_pattern:
                lines.append(f"- 判断模式：{val.new_pattern}")
            elif val.old_pattern:
                lines.append(f"- 原判断模式：{val.old_pattern}")
            lines.extend(_render_claim_lines(val.sample_changes))
            if val.anti_patterns.added:
                lines.append(f"- **新增底线**：{'；'.join(val.anti_patterns.added)}")
            if val.anti_patterns.removed:
                lines.append(f"- **移除底线**：{'；'.join(val.anti_patterns.removed)}")
            lines.append("")

    if not diff.voice_diff.is_empty:
        lines.extend(["## 五、表达风格与代表语录变更", ""])
        if diff.voice_diff.tone_summary_changed:
            sc = diff.voice_diff.tone_summary_changed
            lines.append(f"- **基调更新**：{sc.new}")
        for label, ldiff in [
            ("表达习惯", diff.voice_diff.speech_patterns),
            ("高频用词", diff.voice_diff.catchphrases),
            ("互动模式", diff.voice_diff.interaction_habits),
        ]:
            if ldiff.added:
                lines.append(f"- **新增{label}**：{'；'.join(ldiff.added)}")
            if ldiff.removed:
                lines.append(f"- **移除{label}**：{'；'.join(ldiff.removed)}")
        lines.extend(_render_claim_lines(diff.voice_diff.quote_changes))
        lines.append("")

    if diff.conflict_changes:
        lines.extend(["## 六、跨场景反差与时间演变变更", ""])
        for cf in diff.conflict_changes:
            if cf.status == "added":
                lines.append(
                    f"- **[新增 · {cf.new_nature}]** {cf.new_topic}"
                    f"（证据：{_format_id_list(cf.added_evidence_ids)}）"
                )
            elif cf.status == "removed":
                lines.append(f"- **[移除 · {cf.old_nature}]** {cf.old_topic}")
            else:
                lines.append(
                    f"- **[更新 · {cf.new_nature}]** {cf.new_topic}"
                    f"（+证据 {_format_id_list(cf.added_evidence_ids)}）"
                )
        lines.append("")

    if diff.focus_section_changes:
        lines.extend(["## 七、专题聚焦摘录变更", ""])
        for fs in diff.focus_section_changes:
            lines.append(f"### [{fs.status}] {fs.topic}")
            lines.append("")
            lines.extend(_render_claim_lines(fs.finding_changes))
            lines.append("")

    if not diff.boundaries_diff.is_empty:
        lines.extend(["## 八、诚实边界与数据局限变更", ""])
        for label, ldiff in [
            ("未覆盖领域", diff.boundaries_diff.uncovered_domains),
            ("低置信度区域", diff.boundaries_diff.low_confidence_areas),
            ("使用注意事项", diff.boundaries_diff.caveats),
        ]:
            if ldiff.added:
                lines.append(f"- **新增{label}**：{'；'.join(ldiff.added)}")
            if ldiff.removed:
                lines.append(f"- **移除{label}**：{'；'.join(ldiff.removed)}")
        lines.append("")

    if diff.added_evidence_ids or diff.removed_evidence_ids:
        lines.extend(["## 附录：证据索引变化", ""])
        if diff.added_evidence_ids:
            lines.append("### 新增引用证据")
            lines.append("")
            for eid in diff.added_evidence_ids:
                ev = event_index.get(eid) if event_index else None
                if ev is not None:
                    ts = ev.timestamp.strftime("%Y-%m-%d %H:%M")
                    body = ev.content.replace("\n", " ").strip()[:160]
                    lines.append(f"- `{eid}` ({ts} · {ev.channel_name})：{body}")
                else:
                    lines.append(f"- `{eid}`")
            lines.append("")
        if diff.removed_evidence_ids:
            lines.append("### 移除引用证据")
            lines.append("")
            for eid in diff.removed_evidence_ids:
                lines.append(f"- `{eid}`")
            lines.append("")

    return "\n".join(lines)
