"""Deterministic noise filtering, group-chat context slicing, and chunk building.

Sits between ingestion adapters and workspace persistence so multi-group conversations
preserve reply chains and local triggers without flooding agent context with noise.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta

from auto_distill.models import Chunk, Event

logger = logging.getLogger(__name__)

DEFAULT_NOISE_EXACT: frozenset[str] = frozenset(
    {
        "[动画表情]",
        "[表情]",
        "[表情包]",
        "[图片]",
        "[视频]",
        "[语音]",
        "[系统消息]",
        "[撤回了一条消息]",
        "收到",
        "好的",
        "ok",
        "OK",
        "1",
        "+1",
        "哈哈",
        "哈哈哈",
        "嗯",
        "哦",
    }
)


def filter_noise(
    events: list[Event],
    noise_tokens: frozenset[str] = DEFAULT_NOISE_EXACT,
) -> list[Event]:
    """Drop empty or low-signal filler messages unless another event replies to them.

    Args:
        events: Chronological or unsorted list of normalized events.
        noise_tokens: Exact stripped strings considered low-signal noise.

    Returns:
        Filtered list preserving original order and all referenced reply targets.
    """
    t0 = time.perf_counter()
    referenced_ids = {event.reply_to_id for event in events if event.reply_to_id}
    kept: list[Event] = []
    for event in events:
        stripped = event.content.strip()
        if event.event_id in referenced_ids:
            kept.append(event)
            continue
        if not stripped or stripped in noise_tokens:
            continue
        kept.append(event)

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[SLICE] filter_noise kept %d/%d events (dropped %d) in %.1f ms",
        len(kept),
        len(events),
        len(events) - len(kept),
        elapsed_ms,
    )
    return kept


def _select_group_anchor_indices(
    ordered: list[Event],
    min_chars: int,
    burst_gap_minutes: int,
    recent_cutoff: datetime | None,
    recent_min_chars: int,
    allowed_anchor_ids: set[str] | None = None,
) -> list[int]:
    """Return group-chat target indices passing burst-length, recency, and delta filters."""
    if min_chars <= 0 and (recent_cutoff is None or recent_min_chars <= 0):
        return [
            idx
            for idx, ev in enumerate(ordered)
            if ev.is_target and (allowed_anchor_ids is None or ev.event_id in allowed_anchor_ids)
        ]

    burst_gap_seconds = max(0, burst_gap_minutes) * 60
    runs: list[list[int]] = []
    current_run: list[int] = []

    for idx, ev in enumerate(ordered):
        if not ev.is_target:
            if current_run:
                runs.append(current_run)
                current_run = []
            continue
        if (
            current_run
            and (ev.timestamp - ordered[current_run[-1]].timestamp).total_seconds()
            <= burst_gap_seconds
        ):
            current_run.append(idx)
        else:
            if current_run:
                runs.append(current_run)
            current_run = [idx]

    if current_run:
        runs.append(current_run)

    selected: list[int] = []
    for run in runs:
        run_chars = sum(len(ordered[k].content.strip()) for k in run)
        is_recent = recent_cutoff is not None and any(
            ordered[k].timestamp >= recent_cutoff for k in run
        )
        threshold = recent_min_chars if is_recent else min_chars
        if run_chars >= threshold:
            if allowed_anchor_ids is None:
                selected.extend(run)
            else:
                selected.extend(k for k in run if ordered[k].event_id in allowed_anchor_ids)
    return selected


def slice_context(
    events: list[Event],
    before: int = 2,
    after: int = 2,
    max_gap_minutes: int = 30,
    min_target_chars: int = 0,
    burst_gap_minutes: int = 3,
    recent_days: int = 0,
    recent_min_target_chars: int = 0,
    delta_event_ids: set[str] | None = None,
) -> list[Event]:
    """Keep target events and their surrounding conversational context in group chats.

    Args:
        events: Pre-filtered events across one or more channels.
        before: Maximum preceding messages in the same group channel to retain per target turn.
        after: Maximum following messages in the same group channel to retain per target turn.
        max_gap_minutes: Maximum time delta in minutes between a target turn and neighbor turns.
        min_target_chars: Minimum combined stripped character length for consecutive group-chat
            target runs; non-group sources (direct_chat, moments, document) stay intact.
        burst_gap_minutes: Max gap in minutes for consecutive target messages in the same group
            to aggregate length toward min_target_chars.
        recent_days: When > 0, runs touching the trailing window of this many days from the
            corpus latest timestamp use recent_min_target_chars instead of min_target_chars.
        recent_min_target_chars: Length floor applied inside the trailing recent_days window.
        delta_event_ids: Optional allowlist of newly added event IDs. When provided, only
            events in this set act as slicing anchors (while earlier overlap events remain
            available as context neighbors and reply parents).

    Returns:
        Deduplicated events sorted globally by (timestamp, event_id). Direct chats, moments,
        and documents are retained in full (or filtered to delta_event_ids + reply parents);
        group chats also pull in reply_to_id parents even when outside the time window.
    """
    t0 = time.perf_counter()
    min_chars = max(0, min_target_chars)
    recent_min_chars = max(0, recent_min_target_chars)
    recent_cutoff: datetime | None = None
    if recent_days > 0 and events:
        latest_ts = max(ev.timestamp for ev in events)
        recent_cutoff = latest_ts - timedelta(days=recent_days)

    by_channel: dict[str, list[Event]] = defaultdict(list)
    for event in events:
        by_channel[event.channel_id].append(event)

    kept_by_id: dict[str, Event] = {}
    max_gap_seconds = max_gap_minutes * 60

    for channel_events in by_channel.values():
        ordered = sorted(channel_events, key=lambda e: (e.timestamp, e.event_id))
        if not ordered:
            continue

        channel_lookup = {event.event_id: event for event in ordered}

        # Only group chats need sliding-window pruning; direct chats and moments stay intact.
        if ordered[0].source_type != "group_chat":
            for event in ordered:
                if delta_event_ids is not None and event.event_id not in delta_event_ids:
                    continue
                kept_by_id[event.event_id] = event
                if event.reply_to_id and event.reply_to_id in channel_lookup:
                    parent = channel_lookup[event.reply_to_id]
                    kept_by_id[parent.event_id] = parent
            continue

        kept_indices: set[int] = set()
        anchor_indices = _select_group_anchor_indices(
            ordered,
            min_chars=min_chars,
            burst_gap_minutes=burst_gap_minutes,
            recent_cutoff=recent_cutoff,
            recent_min_chars=recent_min_chars,
            allowed_anchor_ids=delta_event_ids,
        )

        for idx in anchor_indices:
            event = ordered[idx]
            kept_indices.add(idx)

            start = max(0, idx - before)
            for prev_idx in range(start, idx):
                delta = abs((event.timestamp - ordered[prev_idx].timestamp).total_seconds())
                if delta <= max_gap_seconds:
                    kept_indices.add(prev_idx)

            end = min(len(ordered), idx + after + 1)
            for next_idx in range(idx + 1, end):
                delta = abs((ordered[next_idx].timestamp - event.timestamp).total_seconds())
                if delta <= max_gap_seconds:
                    kept_indices.add(next_idx)

            if event.reply_to_id and event.reply_to_id in channel_lookup:
                parent = channel_lookup[event.reply_to_id]
                kept_by_id[parent.event_id] = parent

        for idx in kept_indices:
            ev = ordered[idx]
            kept_by_id[ev.event_id] = ev

    result = sorted(kept_by_id.values(), key=lambda e: (e.timestamp, e.event_id))
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[SLICE] slice_context kept %d/%d events (window=%d/%d, max_gap=%dm, min_target=%d, "
        "recent=%dd@%d) in %.1f ms",
        len(result),
        len(events),
        before,
        after,
        max_gap_minutes,
        min_chars,
        recent_days,
        recent_min_chars,
        elapsed_ms,
    )
    return result


def format_event_line(event: Event, event_lookup: dict[str, Event]) -> str:
    """Render a compact human- and LLM-readable transcript line with optional reply excerpt."""
    ts_str = event.timestamp.strftime("%Y-%m-%d %H:%M")
    marker = "[★] " if event.is_target else ""
    line = f"[{event.event_id}] {ts_str} {marker}{event.sender_name}: {event.content}"

    if event.reply_to_id:
        excerpt = event.reply_to_excerpt
        if not excerpt and event.reply_to_id in event_lookup:
            raw_parent = event_lookup[event.reply_to_id].content.replace("\n", " ").strip()
            excerpt = raw_parent[:120] + ("..." if len(raw_parent) > 120 else "")
        if excerpt:
            line += f"\n  ↳ reply to [{event.reply_to_id}]: {excerpt}"
        else:
            line += f"\n  ↳ reply to [{event.reply_to_id}]"
    return line


def build_chunks(
    events: list[Event],
    all_events_lookup: dict[str, Event],
    max_chars: int = 8000,
    max_events: int = 80,
) -> list[Chunk]:
    """Split sliced events per channel into character- and count-bounded reading chunks.

    Args:
        events: Sliced events to partition into chunks.
        all_events_lookup: Full event map used to resolve reply_to_id parent excerpts.
        max_chars: Soft character budget per chunk (a single oversized event still forms a chunk).
        max_events: Maximum number of events per chunk.

    Returns:
        Ordered list of Chunk objects with rendered Markdown transcripts.
    """
    t0 = time.perf_counter()
    if not events:
        return []

    grouped: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for event in events:
        grouped[(event.source_type, event.channel_id)].append(event)

    # Order channels deterministically by their earliest sliced event.
    ordered_groups = sorted(
        grouped.values(),
        key=lambda group: min((e.timestamp, e.event_id) for e in group),
    )

    chunks: list[Chunk] = []
    chunk_seq = 1

    for group_events in ordered_groups:
        ordered = sorted(group_events, key=lambda e: (e.timestamp, e.event_id))
        current_events: list[Event] = []
        current_lines: list[str] = []
        current_chars = 0

        def _flush() -> None:
            nonlocal chunk_seq, current_events, current_lines, current_chars
            if not current_events:
                return
            cid = f"chunk_{chunk_seq:04d}"
            chunk_seq += 1
            first = current_events[0]
            last = current_events[-1]
            start_str = first.timestamp.strftime("%Y-%m-%d %H:%M")
            end_str = last.timestamp.strftime("%Y-%m-%d %H:%M")
            header = (
                f"# Chunk {cid} | {first.source_type} | {first.channel_name} | "
                f"{start_str} ~ {end_str}"
            )
            rendered = header + "\n\n" + "\n".join(current_lines) + "\n"
            chunks.append(
                Chunk(
                    chunk_id=cid,
                    channel_id=first.channel_id,
                    channel_name=first.channel_name,
                    source_type=first.source_type,
                    start_time=first.timestamp,
                    end_time=last.timestamp,
                    event_ids=[e.event_id for e in current_events],
                    target_event_count=sum(1 for e in current_events if e.is_target),
                    estimated_chars=len(rendered),
                    rendered_text=rendered,
                )
            )
            current_events = []
            current_lines = []
            current_chars = 0

        for ev in ordered:
            line = format_event_line(ev, all_events_lookup)
            line_len = len(line) + 1
            would_exceed_chars = current_events and (current_chars + line_len > max_chars)
            would_exceed_count = current_events and (len(current_events) >= max_events)
            if would_exceed_chars or would_exceed_count:
                _flush()
            current_events.append(ev)
            current_lines.append(line)
            current_chars += line_len

        _flush()

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[CHUNK] Built %d chunks from %d sliced events in %.1f ms",
        len(chunks),
        len(events),
        elapsed_ms,
    )
    return chunks
