"""Workspace persistence, extraction orchestration, and source event querying.

Owns the deterministic workspace layout (events.jsonl, sliced_events.jsonl, chunks/,
and manifest.json) and provides fast local lookup for dynamic verification during distillation.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auto_distill.adapters.base import SourceAdapter
from auto_distill.models import (
    ChannelStat,
    Event,
    ExtractConfig,
    Manifest,
    SourceType,
    normalize_timestamp,
)
from auto_distill.slicer import build_chunks, filter_noise, slice_context

logger = logging.getLogger(__name__)


def load_events_jsonl(events_path: Path) -> list[Event]:
    """Load all normalized Event records from a workspace events.jsonl file."""
    if not events_path.exists():
        raise FileNotFoundError(f"Events file not found: {events_path}")
    events: list[Event] = []
    with events_path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(Event.model_validate_json(stripped))
            except Exception as exc:
                raise ValueError(f"Invalid event in {events_path}:{line_no}: {exc}") from exc
    return events


def load_events_index(events_path: Path) -> dict[str, Event]:
    """Load workspace events.jsonl into an O(1) lookup dictionary keyed by event_id."""
    return {event.event_id: event for event in load_events_jsonl(events_path)}


def load_manifest(workspace_dir: Path) -> Manifest:
    """Load and validate workspace manifest.json."""
    manifest_path = workspace_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest file not found: {manifest_path}")
    return Manifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))


def write_events_jsonl(path: Path, events: list[Event]) -> None:
    """Atomically serialize a list of events as UTF-8 JSON Lines."""
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(event.model_dump_json() + "\n")
    os.replace(tmp_path, path)


def _write_events_jsonl(path: Path, events: list[Event]) -> None:
    """Serialize a list of events as UTF-8 JSON Lines."""
    write_events_jsonl(path, events)


def run_extract(
    adapter: SourceAdapter,
    person_slug: str,
    person_name: str,
    workspace_dir: Path,
    focus_topics: list[str] | None = None,
    window_before: int = 2,
    window_after: int = 2,
    max_gap_minutes: int = 30,
    max_chunk_chars: int = 8000,
    max_chunk_events: int = 80,
    min_target_chars: int = 0,
    burst_gap_minutes: int = 3,
    recent_days: int = 0,
    recent_min_target_chars: int = 0,
    compact_events: bool = False,
    extract_config: ExtractConfig | None = None,
) -> Manifest:
    """Run deterministic ingestion, noise filtering, slicing, and chunking into workspace_dir.

    Args:
        adapter: SourceAdapter yielding normalized events.
        person_slug: URL-safe slug identifier for the target person.
        person_name: Human display name for the target person.
        workspace_dir: Output directory where events.jsonl, chunks/, and manifest.json are written.
        focus_topics: Optional list of high-recall thematic zoom topics.
        window_before: Preceding group messages kept per target turn.
        window_after: Following group messages kept per target turn.
        max_gap_minutes: Max gap in minutes for group context window neighbors.
        max_chunk_chars: Soft character budget per reading chunk.
        max_chunk_events: Max events per reading chunk.
        min_target_chars: Minimum combined stripped character length for consecutive group-chat
            target bursts in reading chunks; direct chats and moments remain unaffected.
        burst_gap_minutes: Max minutes between consecutive target turns to merge burst length.
        recent_days: Trailing days from corpus end using recent_min_target_chars.
        recent_min_target_chars: Length floor applied within the trailing recent_days window.
        compact_events: When True, store only target events and their local group context/reply
            parents in events.jsonl (keeping manifest totals truthful to raw_events).

    Returns:
        Generated Manifest summarizing source coverage and chunk inventory.

    Side effects:
        Creates workspace_dir, replaces chunks/ contents, and writes workspace files.
    """
    t0 = time.perf_counter()
    raw_events = sorted(adapter.load_events(), key=lambda e: (e.timestamp, e.event_id))
    all_lookup = {event.event_id: event for event in raw_events}

    filtered = filter_noise(raw_events)
    sliced = slice_context(
        filtered,
        before=window_before,
        after=window_after,
        max_gap_minutes=max_gap_minutes,
        min_target_chars=min_target_chars,
        burst_gap_minutes=burst_gap_minutes,
        recent_days=recent_days,
        recent_min_target_chars=recent_min_target_chars,
    )
    chunks = build_chunks(
        sliced,
        all_events_lookup=all_lookup,
        max_chars=max_chunk_chars,
        max_events=max_chunk_events,
    )

    stored_events = (
        slice_context(
            raw_events,
            before=max(window_before, 2),
            after=max(window_after, 2),
            max_gap_minutes=max_gap_minutes,
            min_target_chars=0,
        )
        if compact_events
        else raw_events
    )

    workspace_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir = workspace_dir / "chunks"
    if chunks_dir.exists():
        # Clean stale chunk files when re-extracting into an existing workspace.
        shutil.rmtree(chunks_dir)
    chunks_dir.mkdir(parents=True, exist_ok=True)

    _write_events_jsonl(workspace_dir / "events.jsonl", stored_events)
    _write_events_jsonl(workspace_dir / "sliced_events.jsonl", sliced)

    chunk_index: list[dict[str, Any]] = []
    for chunk in chunks:
        chunk_file = chunks_dir / f"{chunk.chunk_id}.md"
        chunk_file.write_text(chunk.rendered_text, encoding="utf-8")
        chunk_index.append(chunk.model_dump(mode="json", exclude={"rendered_text"}))

    (chunks_dir / "index.json").write_text(
        json.dumps(chunk_index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    source_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "target": 0})
    by_channel: dict[str, list[Event]] = defaultdict(list)
    canonical_ids: set[str] = set()

    for event in raw_events:
        source_stats[event.source_type]["total"] += 1
        if event.is_target:
            source_stats[event.source_type]["target"] += 1
            canonical_ids.add(event.sender_id)
        by_channel[event.channel_id].append(event)

    channel_stats: list[ChannelStat] = []
    for channel_id, ch_events in sorted(
        by_channel.items(),
        key=lambda item: (item[1][0].source_type, item[0]),
    ):
        channel_stats.append(
            ChannelStat(
                channel_id=channel_id,
                channel_name=ch_events[0].channel_name,
                source_type=ch_events[0].source_type,
                total_events=len(ch_events),
                target_events=sum(1 for e in ch_events if e.is_target),
                first_time=min(e.timestamp for e in ch_events),
                last_time=max(e.timestamp for e in ch_events),
            )
        )

    manifest = Manifest(
        person_slug=person_slug,
        person_name=person_name,
        canonical_ids=sorted(canonical_ids),
        generated_at=datetime.now(UTC),
        watermark_end=max((e.timestamp for e in raw_events), default=None),
        focus_topics=[t.strip() for t in (focus_topics or []) if t.strip()],
        source_stats=dict(source_stats),
        channel_stats=channel_stats,
        chunk_count=len(chunks),
        total_events=len(raw_events),
        sliced_events=len(sliced),
        target_events=sum(1 for e in raw_events if e.is_target),
        extract_config=extract_config,
    )
    (workspace_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2),
        encoding="utf-8",
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[EXTRACT] Wrote workspace %s: total=%d, sliced=%d, target=%d, chunks=%d in %.1f ms",
        workspace_dir,
        manifest.total_events,
        manifest.sliced_events,
        manifest.target_events,
        manifest.chunk_count,
        elapsed_ms,
    )
    return manifest


def _build_channel_index(
    events: list[Event],
    channel_id: str,
) -> tuple[list[Event], dict[str, int]]:
    """Pre-sort events in a single channel and build an O(1) position lookup."""
    ordered = sorted(
        (e for e in events if e.channel_id == channel_id),
        key=lambda e: (e.timestamp, e.event_id),
    )
    pos_by_id = {ev.event_id: idx for idx, ev in enumerate(ordered)}
    return ordered, pos_by_id


def _slice_channel_context_from_index(
    channel_events: list[Event],
    pos_by_id: dict[str, int],
    anchor_id: str,
    context_window: int,
) -> list[dict[str, Any]]:
    """Slice surrounding events using a precomputed sorted channel list and position map."""
    if context_window <= 0:
        return []
    anchor_idx = pos_by_id.get(anchor_id)
    if anchor_idx is None:
        return []
    start = max(0, anchor_idx - context_window)
    end = min(len(channel_events), anchor_idx + context_window + 1)
    return [ev.model_dump(mode="json") for ev in channel_events[start:end]]


def query_events(
    workspace_dir: Path,
    event_id: str | None = None,
    keyword: str | None = None,
    source_type: SourceType | None = None,
    channel: str | None = None,
    sender: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    target_only: bool = False,
    min_chars: int = 0,
    context_window: int = 3,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Query original events.jsonl by ID or filters, optionally returning surrounding context.

    Args:
        workspace_dir: Directory containing events.jsonl.
        event_id: Exact event ID to locate with channel context and reply parent.
        keyword: Substring (or ``re:<pattern>`` regex) matched case-insensitively against content
            (and sender_name for substring queries).
        source_type: Optional source_type filter.
        channel: Case-insensitive substring matched against channel_id or channel_name.
        sender: Case-insensitive substring matched against sender_id or sender_name.
        since: Inclusive lower timestamp bound.
        until: Inclusive upper timestamp bound.
        target_only: When True, only match events where is_target is True.
        min_chars: Minimum stripped character length for matched event content.
        context_window: Number of preceding/following same-channel events to include.
        limit: Maximum number of matched records returned for filter queries.

    Returns:
        List of dicts containing the matched "event", optional "context" list, and optional
        "reply_parent" event dict.
    """
    t0 = time.perf_counter()
    pattern: re.Pattern[str] | None = None
    kw_lower: str | None = None
    if keyword:
        if keyword.startswith("re:"):
            raw_pat = keyword[3:]
            try:
                pattern = re.compile(raw_pat, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"Invalid regex in keyword {keyword!r}: {exc}") from exc
        else:
            kw_lower = keyword.lower()

    events = load_events_jsonl(workspace_dir / "events.jsonl")
    by_id = {e.event_id: e for e in events}
    channel_cache: dict[str, tuple[list[Event], dict[str, int]]] = {}

    def _get_context(anchor: Event) -> list[dict[str, Any]]:
        if context_window <= 0:
            return []
        cached = channel_cache.get(anchor.channel_id)
        if cached is None:
            cached = _build_channel_index(events, anchor.channel_id)
            channel_cache[anchor.channel_id] = cached
        return _slice_channel_context_from_index(
            cached[0], cached[1], anchor.event_id, context_window
        )

    results: list[dict[str, Any]] = []
    if event_id is not None:
        target = by_id.get(event_id)
        if target is not None:
            item: dict[str, Any] = {
                "event": target.model_dump(mode="json"),
                "context": _get_context(target),
            }
            if target.reply_to_id and target.reply_to_id in by_id:
                item["reply_parent"] = by_id[target.reply_to_id].model_dump(mode="json")
            results.append(item)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "[QUERY] event_id=%s matched=%d in %.1f ms", event_id, len(results), elapsed_ms
        )
        return results

    since_norm = normalize_timestamp(since) if since is not None else None
    until_norm = normalize_timestamp(until) if until is not None else None
    ch_lower = channel.lower() if channel else None
    sender_lower = sender.lower() if sender else None
    min_len = max(0, min_chars)

    for event in events:
        if source_type and event.source_type != source_type:
            continue
        if target_only and not event.is_target:
            continue
        if min_len > 0 and len(event.content.strip()) < min_len:
            continue
        if (
            ch_lower
            and ch_lower not in event.channel_id.lower()
            and ch_lower not in event.channel_name.lower()
        ):
            continue
        if (
            sender_lower
            and sender_lower not in event.sender_id.lower()
            and sender_lower not in event.sender_name.lower()
        ):
            continue
        if since_norm and event.timestamp < since_norm:
            continue
        if until_norm and event.timestamp > until_norm:
            continue
        if pattern is not None:
            if not pattern.search(event.content):
                continue
        elif (
            kw_lower is not None
            and kw_lower not in event.content.lower()
            and kw_lower not in event.sender_name.lower()
        ):
            continue

        entry: dict[str, Any] = {"event": event.model_dump(mode="json")}
        if context_window > 0:
            entry["context"] = _get_context(event)
        if event.reply_to_id and event.reply_to_id in by_id:
            entry["reply_parent"] = by_id[event.reply_to_id].model_dump(mode="json")
        results.append(entry)
        if len(results) >= limit:
            break

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[QUERY] filters(keyword=%r, source=%r, channel=%r) matched=%d in %.1f ms",
        keyword,
        source_type,
        channel,
        len(results),
        elapsed_ms,
    )
    return results
