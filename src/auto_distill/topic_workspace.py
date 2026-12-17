"""Topic workspace persistence and extraction orchestration.

Coordinates keyword marking, noise filtering, thread slicing, and chronological chunking
to write events.jsonl, sliced_events.jsonl, chunks/, and TopicManifest into workspace_dir.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auto_distill.adapters.base import SourceAdapter
from auto_distill.models import ChannelStat, Event
from auto_distill.slicer import filter_noise
from auto_distill.topic_models import SpeakerStat, TopicManifest
from auto_distill.topic_slicer import build_topic_chunks, mark_topic_matches, slice_topic_threads

logger = logging.getLogger(__name__)


def run_topic_extract(
    adapter: SourceAdapter,
    topic_slug: str,
    topic_name: str,
    keywords: list[str],
    workspace_dir: Path,
    window_before: int = 3,
    window_after: int = 6,
    max_gap_minutes: int = 20,
    merge_gap_minutes: int = 30,
    max_chunk_chars: int = 10000,
    max_chunk_events: int = 100,
    match_window_events: int = 3,
    match_window_minutes: int = 3,
) -> TopicManifest:
    """Run deterministic topic matching, thread slicing, and chunking into workspace_dir."""
    t0 = time.perf_counter()
    loaded = sorted(adapter.load_events(), key=lambda e: (e.timestamp, e.event_id))
    marked = mark_topic_matches(
        loaded,
        keywords,
        window_events=match_window_events,
        window_minutes=match_window_minutes,
    )
    all_lookup = {ev.event_id: ev for ev in marked}

    filtered = filter_noise(marked)
    sliced, thread_count = slice_topic_threads(
        filtered,
        before=window_before,
        after=window_after,
        max_gap_minutes=max_gap_minutes,
        merge_gap_minutes=merge_gap_minutes,
    )
    chunks = build_topic_chunks(
        sliced,
        all_events_lookup=all_lookup,
        max_chars=max_chunk_chars,
        max_events=max_chunk_events,
    )

    workspace_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir = workspace_dir / "chunks"
    if chunks_dir.exists():
        shutil.rmtree(chunks_dir)
    chunks_dir.mkdir(parents=True, exist_ok=True)

    with (workspace_dir / "events.jsonl").open("w", encoding="utf-8") as handle:
        for ev in marked:
            handle.write(ev.model_dump_json() + "\n")
    with (workspace_dir / "sliced_events.jsonl").open("w", encoding="utf-8") as handle:
        for ev in sliced:
            handle.write(ev.model_dump_json() + "\n")

    chunk_index: list[dict[str, Any]] = []
    for chunk in chunks:
        (chunks_dir / f"{chunk.chunk_id}.md").write_text(chunk.rendered_text, encoding="utf-8")
        chunk_index.append(chunk.model_dump(mode="json", exclude={"rendered_text"}))
    (chunks_dir / "index.json").write_text(
        json.dumps(chunk_index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    source_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "matched": 0})
    by_channel: dict[str, list[Event]] = defaultdict(list)
    for ev in marked:
        source_stats[ev.source_type]["total"] += 1
        if ev.metadata.get("topic_match"):
            source_stats[ev.source_type]["matched"] += 1
        by_channel[ev.channel_id].append(ev)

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
                target_events=sum(1 for e in ch_events if e.metadata.get("topic_match")),
                first_time=min(e.timestamp for e in ch_events),
                last_time=max(e.timestamp for e in ch_events),
            )
        )

    by_speaker: dict[str, list[Event]] = defaultdict(list)
    for ev in sliced:
        by_speaker[ev.sender_id].append(ev)

    speaker_stats: list[SpeakerStat] = []
    for sender_id, sp_events in by_speaker.items():
        # Prefer the most common non-wxid display name seen across channels.
        names = [e.sender_name for e in sp_events if e.sender_name]
        best_name = max(set(names), key=names.count) if names else sender_id
        speaker_stats.append(
            SpeakerStat(
                sender_id=sender_id,
                sender_name=best_name,
                matched_events=sum(1 for e in sp_events if e.metadata.get("topic_match")),
                thread_events=len(sp_events),
                first_time=min(e.timestamp for e in sp_events),
                last_time=max(e.timestamp for e in sp_events),
            )
        )
    speaker_stats.sort(
        key=lambda s: (s.matched_events, s.thread_events, s.sender_name),
        reverse=True,
    )

    normalized_kws = [k.strip() for k in keywords if k.strip()]
    keyword_hit_counts: dict[str, int] = {kw: 0 for kw in normalized_kws}
    window_matched_events = 0
    for ev in marked:
        if not ev.metadata.get("topic_match"):
            continue
        if ev.metadata.get("match_mode") == "window":
            window_matched_events += 1
        for kw in ev.metadata.get("matched_keywords", []):
            keyword_hit_counts[kw] = keyword_hit_counts.get(kw, 0) + 1
    sorted_keyword_hits = dict(
        sorted(keyword_hit_counts.items(), key=lambda item: (-item[1], item[0]))
    )

    manifest = TopicManifest(
        topic_slug=topic_slug,
        topic_name=topic_name,
        seed_keywords=normalized_kws,
        generated_at=datetime.now(UTC),
        watermark_end=max((e.timestamp for e in marked), default=None),
        source_stats=dict(source_stats),
        channel_stats=channel_stats,
        speaker_stats=speaker_stats,
        chunk_count=len(chunks),
        total_events=len(marked),
        matched_events=sum(1 for e in marked if e.metadata.get("topic_match")),
        window_matched_events=window_matched_events,
        sliced_events=len(sliced),
        thread_count=thread_count,
        keyword_hits=sorted_keyword_hits,
    )
    (workspace_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2),
        encoding="utf-8",
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-EXTRACT] Wrote workspace %s: total=%d, matched=%d, window_matched=%d, "
        "sliced=%d, threads=%d, speakers=%d, chunks=%d in %.1f ms",
        workspace_dir,
        manifest.total_events,
        manifest.matched_events,
        manifest.window_matched_events,
        manifest.sliced_events,
        manifest.thread_count,
        len(manifest.speaker_stats),
        manifest.chunk_count,
        elapsed_ms,
    )
    return manifest
