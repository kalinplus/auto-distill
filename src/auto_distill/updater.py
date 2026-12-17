"""Watermark-based incremental update orchestration for auto-distill workspaces.

Fetches new events using a short overlap window before the previous watermark, merges
new records losslessly into events.jsonl without breaking historical evidence IDs, and
writes isolated reading chunks under deltas/<delta_id>/chunks/.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel

from auto_distill.adapters.base import SourceAdapter
from auto_distill.models import (
    ChannelStat,
    Event,
    ExtractConfig,
    Manifest,
    UpdateRecord,
    normalize_timestamp,
)
from auto_distill.slicer import build_chunks, filter_noise, slice_context
from auto_distill.workspace import load_events_jsonl, load_manifest, write_events_jsonl

logger = logging.getLogger(__name__)


class UpdateResult(BaseModel):
    """Summary returned by run_update after incremental fetch and merge."""

    manifest: Manifest
    record: UpdateRecord | None = None
    delta_dir: Path | None = None
    up_to_date: bool


def _allocate_delta_id(deltas_root: Path, now: datetime, label: str | None = None) -> str:
    """Allocate a collision-free delta directory name under deltas_root."""
    if label is not None:
        sanitized = re.sub(r"[^a-zA-Z0-9._-]+", "-", label.strip()).strip("-")
        if not sanitized:
            raise ValueError(f"Invalid delta label: {label!r}")
        if (deltas_root / sanitized).exists():
            raise ValueError(f"Delta directory already exists: {deltas_root / sanitized}")
        return sanitized

    date_prefix = now.strftime("%Y-%m-%d")
    seq = 1
    while True:
        candidate = f"{date_prefix}_{seq:03d}"
        if not (deltas_root / candidate).exists():
            return candidate
        seq += 1


def _resolve_option(
    override: int | None, cfg: ExtractConfig | None, attr: str, default: int
) -> int:
    """Resolve an integer slicing option from CLI override -> persisted config -> default."""
    if override is not None:
        return override
    if cfg is not None:
        return int(getattr(cfg, attr))
    return default


def _merge_channel_stats(
    existing_stats: list[ChannelStat],
    new_events: list[Event],
) -> list[ChannelStat]:
    """Incrementally merge newly added events into persisted ChannelStat records."""
    by_key: dict[tuple[str, str], ChannelStat] = {
        (stat.source_type, stat.channel_id): stat.model_copy() for stat in existing_stats
    }
    grouped_new: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for ev in new_events:
        grouped_new[(ev.source_type, ev.channel_id)].append(ev)

    for key, ch_events in grouped_new.items():
        new_first = min(e.timestamp for e in ch_events)
        new_last = max(e.timestamp for e in ch_events)
        new_total = len(ch_events)
        new_target = sum(1 for e in ch_events if e.is_target)
        if key in by_key:
            stat = by_key[key]
            stat.channel_name = ch_events[-1].channel_name or stat.channel_name
            stat.total_events += new_total
            stat.target_events += new_target
            stat.first_time = min(stat.first_time, new_first)
            stat.last_time = max(stat.last_time, new_last)
        else:
            by_key[key] = ChannelStat(
                channel_id=key[1],
                channel_name=ch_events[0].channel_name,
                source_type=ch_events[0].source_type,
                total_events=new_total,
                target_events=new_target,
                first_time=new_first,
                last_time=new_last,
            )

    return sorted(by_key.values(), key=lambda stat: (stat.source_type, stat.channel_id))


def _collect_new_events(
    fetched_events: list[Event],
    existing_by_id: dict[str, Event],
    prev_wm: datetime | None,
) -> list[Event]:
    """Select strictly new events while ignoring previously pruned overlap chatter."""
    new_events: list[Event] = []
    for ev in fetched_events:
        if ev.event_id in existing_by_id:
            continue
        if (
            prev_wm is None
            or ev.timestamp > prev_wm
            or (ev.timestamp == prev_wm and ev.is_target)
        ):
            new_events.append(ev)
    return new_events


def run_update(
    workspace_dir: Path,
    adapter: SourceAdapter,
    overlap_minutes: int = 60,
    window_before: int | None = None,
    window_after: int | None = None,
    max_gap_minutes: int | None = None,
    max_chunk_chars: int | None = None,
    max_chunk_events: int | None = None,
    min_target_chars: int | None = None,
    burst_gap_minutes: int | None = None,
    recent_days: int | None = None,
    recent_min_target_chars: int | None = None,
    compact_events: bool | None = None,
    delta_label: str | None = None,
    extract_config_update: ExtractConfig | None = None,
) -> UpdateResult:
    """Incrementally fetch new events, merge into events.jsonl, and emit delta chunks.

    Args:
        workspace_dir: Existing workspace directory created by run_extract.
        adapter: SourceAdapter configured to fetch at least since watermark - overlap.
        overlap_minutes: Historical overlap window (minutes) included for context/reply lookup.
        window_before: Optional override for preceding group context count.
        window_after: Optional override for following group context count.
        max_gap_minutes: Optional override for max neighbor gap in minutes.
        max_chunk_chars: Optional override for soft char limit per delta chunk.
        max_chunk_events: Optional override for max events per delta chunk.
        min_target_chars: Optional override for group target burst char floor.
        burst_gap_minutes: Optional override for consecutive target burst gap in minutes.
        recent_days: Optional override for trailing recency window days.
        recent_min_target_chars: Optional override for trailing recency char floor.
        compact_events: Optional override for compact events.jsonl storage.
        delta_label: Optional explicit folder name under deltas/.
        extract_config_update: Optional updated ExtractConfig to persist on manifest.json.

    Returns:
        UpdateResult describing the updated Manifest, delta record, and delta directory.
    """
    t0 = time.perf_counter()
    old_manifest = load_manifest(workspace_dir)
    cfg = old_manifest.extract_config

    eff_before = _resolve_option(window_before, cfg, "window_before", 2)
    eff_after = _resolve_option(window_after, cfg, "window_after", 2)
    eff_max_gap = _resolve_option(max_gap_minutes, cfg, "max_gap_minutes", 30)
    eff_chunk_chars = _resolve_option(max_chunk_chars, cfg, "max_chunk_chars", 8000)
    eff_chunk_events = _resolve_option(max_chunk_events, cfg, "max_chunk_events", 80)
    eff_min_target_chars = _resolve_option(min_target_chars, cfg, "min_target_chars", 0)
    eff_burst_gap = _resolve_option(burst_gap_minutes, cfg, "burst_gap_minutes", 3)
    eff_recent_days = _resolve_option(recent_days, cfg, "recent_days", 0)
    eff_recent_min_chars = _resolve_option(
        recent_min_target_chars, cfg, "recent_min_target_chars", 0
    )
    eff_compact = (
        compact_events
        if compact_events is not None
        else (cfg.compact_events if cfg is not None else False)
    )

    existing_events = load_events_jsonl(workspace_dir / "events.jsonl")
    existing_by_id = {ev.event_id: ev for ev in existing_events}
    prev_wm = (
        normalize_timestamp(old_manifest.watermark_end)
        if old_manifest.watermark_end is not None
        else None
    )

    fetched_events = sorted(adapter.load_events(), key=lambda e: (e.timestamp, e.event_id))
    fetched_by_id = {ev.event_id: ev for ev in fetched_events}
    new_events = _collect_new_events(fetched_events, existing_by_id, prev_wm)

    if not new_events:
        logger.info(
            "[UPDATE] Workspace %s already up to date (fetched=%d)",
            workspace_dir,
            len(fetched_events),
        )
        return UpdateResult(manifest=old_manifest, record=None, delta_dir=None, up_to_date=True)

    new_event_ids = {ev.event_id for ev in new_events}

    # Assemble context pool: recent existing overlap + newly fetched events + reply parents.
    pool_by_id: dict[str, Event] = {}
    overlap_start = (
        prev_wm - timedelta(minutes=max(0, overlap_minutes)) if prev_wm is not None else None
    )
    for ev in existing_events:
        if overlap_start is None or ev.timestamp >= overlap_start:
            pool_by_id[ev.event_id] = ev
    for ev in fetched_events:
        if ev.event_id in existing_by_id:
            pool_by_id.setdefault(ev.event_id, existing_by_id[ev.event_id])
        else:
            pool_by_id.setdefault(ev.event_id, ev)
    for ev in new_events:
        if ev.reply_to_id and ev.reply_to_id in existing_by_id:
            pool_by_id.setdefault(ev.reply_to_id, existing_by_id[ev.reply_to_id])

    pool_events = sorted(pool_by_id.values(), key=lambda e: (e.timestamp, e.event_id))
    all_lookup = {**fetched_by_id, **existing_by_id}

    filtered_pool = filter_noise(pool_events)
    delta_sliced = slice_context(
        filtered_pool,
        before=eff_before,
        after=eff_after,
        max_gap_minutes=eff_max_gap,
        min_target_chars=eff_min_target_chars,
        burst_gap_minutes=eff_burst_gap,
        recent_days=eff_recent_days,
        recent_min_target_chars=eff_recent_min_chars,
        delta_event_ids=new_event_ids,
    )
    delta_chunks = build_chunks(
        delta_sliced,
        all_events_lookup=all_lookup,
        max_chars=eff_chunk_chars,
        max_events=eff_chunk_events,
    )

    # Losslessly append new events (and local context / reply parents) into events.jsonl.
    merged_by_id = dict(existing_by_id)
    if eff_compact:
        compact_stored = slice_context(
            pool_events,
            before=max(eff_before, 2),
            after=max(eff_after, 2),
            max_gap_minutes=eff_max_gap,
            min_target_chars=0,
            delta_event_ids=new_event_ids,
        )
        events_to_store = [*compact_stored, *delta_sliced]
        for ev in delta_sliced:
            if ev.reply_to_id and ev.reply_to_id in all_lookup:
                events_to_store.append(all_lookup[ev.reply_to_id])
    else:
        events_to_store = list(new_events)
        for ev in new_events:
            if ev.reply_to_id and ev.reply_to_id in fetched_by_id:
                events_to_store.append(fetched_by_id[ev.reply_to_id])

    for ev in events_to_store:
        merged_by_id.setdefault(ev.event_id, ev)

    merged_events = sorted(merged_by_id.values(), key=lambda e: (e.timestamp, e.event_id))
    write_events_jsonl(workspace_dir / "events.jsonl", merged_events)

    # Update cumulative sliced_events.jsonl if present (or create it).
    sliced_path = workspace_dir / "sliced_events.jsonl"
    existing_sliced = load_events_jsonl(sliced_path) if sliced_path.exists() else []
    merged_sliced_by_id = {ev.event_id: ev for ev in existing_sliced}
    for ev in delta_sliced:
        merged_sliced_by_id.setdefault(ev.event_id, ev)
    merged_sliced = sorted(merged_sliced_by_id.values(), key=lambda e: (e.timestamp, e.event_id))
    write_events_jsonl(sliced_path, merged_sliced)

    # Materialize isolated delta chunks directory without overwriting top-level chunks/.
    now = datetime.now(UTC)
    deltas_root = workspace_dir / "deltas"
    deltas_root.mkdir(parents=True, exist_ok=True)
    delta_id = _allocate_delta_id(deltas_root, now, label=delta_label)
    delta_dir = deltas_root / delta_id
    delta_chunks_dir = delta_dir / "chunks"
    delta_chunks_dir.mkdir(parents=True, exist_ok=True)

    delta_chunk_index = []
    for chunk in delta_chunks:
        (delta_chunks_dir / f"{chunk.chunk_id}.md").write_text(
            chunk.rendered_text, encoding="utf-8"
        )
        delta_chunk_index.append(chunk.model_dump(mode="json", exclude={"rendered_text"}))

    (delta_chunks_dir / "index.json").write_text(
        json.dumps(delta_chunk_index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_events_jsonl(delta_dir / "sliced_events.jsonl", delta_sliced)

    candidates = [e.timestamp for e in new_events]
    if prev_wm is not None:
        candidates.append(prev_wm)
    new_wm = max(candidates)
    added_targets = sum(1 for e in new_events if e.is_target)

    record = UpdateRecord(
        delta_id=delta_id,
        updated_at=now,
        previous_watermark=prev_wm,
        new_watermark=new_wm,
        overlap_minutes=overlap_minutes,
        fetched_events=len(fetched_events),
        added_events=len(new_events),
        added_target_events=added_targets,
        delta_sliced_events=len(delta_sliced),
        delta_chunk_count=len(delta_chunks),
        delta_dir=str(Path("deltas") / delta_id),
    )
    (delta_dir / "delta_manifest.json").write_text(
        record.model_dump_json(indent=2),
        encoding="utf-8",
    )

    source_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "target": 0})
    for st_name, counts in old_manifest.source_stats.items():
        source_stats[st_name]["total"] = counts.get("total", 0)
        source_stats[st_name]["target"] = counts.get("target", 0)
    for ev in new_events:
        source_stats[ev.source_type]["total"] += 1
        if ev.is_target:
            source_stats[ev.source_type]["target"] += 1

    new_manifest = Manifest(
        schema_version=old_manifest.schema_version,
        person_slug=old_manifest.person_slug,
        person_name=old_manifest.person_name,
        canonical_ids=sorted(
            set(old_manifest.canonical_ids) | {e.sender_id for e in new_events if e.is_target}
        ),
        generated_at=now,
        watermark_end=new_wm,
        focus_topics=old_manifest.focus_topics,
        source_stats=dict(source_stats),
        channel_stats=_merge_channel_stats(old_manifest.channel_stats, new_events),
        chunk_count=old_manifest.chunk_count,
        total_events=old_manifest.total_events + len(new_events),
        sliced_events=len(merged_sliced),
        target_events=old_manifest.target_events + added_targets,
        extract_config=extract_config_update or old_manifest.extract_config,
        update_history=[*old_manifest.update_history, record],
    )

    manifest_path = workspace_dir / "manifest.json"
    manifest_tmp = manifest_path.with_suffix(".json.tmp")
    manifest_tmp.write_text(new_manifest.model_dump_json(indent=2), encoding="utf-8")
    os.replace(manifest_tmp, manifest_path)

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[UPDATE] Updated %s (%s): added=%d (target=%d), delta_sliced=%d, delta_chunks=%d "
        "in %.1f ms",
        workspace_dir,
        delta_id,
        len(new_events),
        added_targets,
        len(delta_sliced),
        len(delta_chunks),
        elapsed_ms,
    )
    return UpdateResult(manifest=new_manifest, record=record, delta_dir=delta_dir, up_to_date=False)
