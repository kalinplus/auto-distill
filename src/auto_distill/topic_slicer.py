"""Heuristic topic matching, discussion-thread slicing, and chronological chunking.

Turns noisy cross-group and Moments streams into coherent, time-ordered discussion
threads with bidirectional reply chains and explicit sender IDs for accurate attribution.
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from collections.abc import Callable

from auto_distill.models import Chunk, Event
from auto_distill.slicer import DEFAULT_NOISE_EXACT

logger = logging.getLogger(__name__)


def _compile_regex_patterns(keywords: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    """Compile 're:<pattern>' expressions with case-insensitive flags."""
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for raw_kw in keywords:
        kw = raw_kw.strip()
        if not kw or not kw.startswith("re:"):
            continue
        pattern_text = kw[3:]
        try:
            regex = re.compile(pattern_text, re.I)
        except re.error as exc:
            raise ValueError(f"Invalid regex keyword '{kw}': {exc}") from exc
        patterns.append((kw, regex))
    return patterns


def compile_keyword_matchers(keywords: list[str]) -> list[tuple[str, Callable[[str], bool]]]:
    """Compile plain substring and 're:<pattern>' matchers (all case-insensitive)."""
    regex_map = dict(_compile_regex_patterns(keywords))
    matchers: list[tuple[str, Callable[[str], bool]]] = []
    for raw_kw in keywords:
        kw = raw_kw.strip()
        if not kw:
            continue
        if kw in regex_map:
            regex = regex_map[kw]
            matchers.append((kw, lambda text, rx=regex: bool(rx.search(text))))
        else:
            needle = kw.lower()
            matchers.append((kw, lambda text, sub=needle: sub in text.lower()))
    return matchers


def _locate_span_event(spans: list[tuple[int, int, int]], char_pos: int) -> int | None:
    """Return the original event index covering char_pos inside a joined micro-turn window."""
    for start, end, orig_idx in spans:
        if start <= char_pos < end:
            return orig_idx
    return None


def mark_topic_matches(
    events: list[Event],
    keywords: list[str],
    window_events: int = 3,
    window_minutes: int = 3,
) -> list[Event]:
    """Annotate events with metadata['topic_match'] and matched keywords.

    Args:
        events: Normalized events from any adapter.
        keywords: Plain substrings or 're:<pattern>' expressions. When empty, all non-noise
            events are marked as topic matches.
        window_events: Max consecutive non-noise chat messages combined for cross-message regex
            matching (values <= 1 disable micro-turn window matching).
        window_minutes: Max timestamp span in minutes for a micro-turn window.

    Returns:
        New list of Event copies preserving original order with updated match metadata.
    """
    t0 = time.perf_counter()
    matchers = compile_keyword_matchers(keywords)
    regex_patterns = _compile_regex_patterns(keywords)

    metas: list[dict[str, object]] = []
    single_matched: list[bool] = []
    pre_matched: list[bool] = []

    for ev in events:
        meta = dict(ev.metadata)
        already_matched = bool(meta.get("topic_match"))
        pre_matched.append(already_matched)
        matched_kws: list[str] = list(meta.get("matched_keywords", []))
        pass1_hit = False

        if not matchers:
            stripped = ev.content.strip()
            is_hit = bool(stripped) and stripped not in DEFAULT_NOISE_EXACT
            if is_hit:
                meta["topic_match"] = True
                pass1_hit = True
        else:
            haystack = ev.content
            if ev.reply_to_excerpt:
                haystack = f"{haystack}\n{ev.reply_to_excerpt}"
            for kw_label, fn in matchers:
                if fn(haystack):
                    pass1_hit = True
                    if kw_label not in matched_kws:
                        matched_kws.append(kw_label)
            if already_matched or matched_kws:
                meta["topic_match"] = True
                meta["matched_keywords"] = matched_kws
                # Clear window tag only when Pass 1 itself matched this event directly.
                if pass1_hit and meta.get("match_mode") == "window":
                    meta.pop("match_mode", None)

        metas.append(meta)
        single_matched.append(pass1_hit)

    if window_events > 1 and regex_patterns:
        max_window_sec = max(0, window_minutes) * 60
        by_channel: dict[str, list[int]] = defaultdict(list)
        for idx, ev in enumerate(events):
            if ev.source_type in ("group_chat", "direct_chat"):
                by_channel[ev.channel_id].append(idx)

        for ch_indices in by_channel.values():
            ordered_indices = sorted(
                ch_indices,
                key=lambda i: (events[i].timestamp, events[i].event_id),
            )
            # Exclude noise-only turns so [图片]/哈哈 neither split bursts nor eat regex distance.
            text_indices = [
                i
                for i in ordered_indices
                if (stripped := events[i].content.strip()) and stripped not in DEFAULT_NOISE_EXACT
            ]
            for pos in range(len(text_indices)):
                anchor_ts = events[text_indices[pos]].timestamp
                win_indices: list[int] = [text_indices[pos]]
                for next_pos in range(pos + 1, min(len(text_indices), pos + window_events)):
                    cand_idx = text_indices[next_pos]
                    if (events[cand_idx].timestamp - anchor_ts).total_seconds() <= max_window_sec:
                        win_indices.append(cand_idx)
                    else:
                        break
                if len(win_indices) < 2:
                    continue

                parts: list[str] = []
                spans: list[tuple[int, int, int]] = []
                cursor = 0
                for win_idx in win_indices:
                    normalized = " ".join(events[win_idx].content.split())
                    if parts:
                        cursor += 1  # account for the single joining space
                    start = cursor
                    end = start + len(normalized)
                    parts.append(normalized)
                    spans.append((start, end, win_idx))
                    cursor = end

                joined = " ".join(parts)
                for kw_label, rx in regex_patterns:
                    match = rx.search(joined)
                    if not match or match.end() <= match.start():
                        continue
                    start_idx = _locate_span_event(spans, match.start())
                    end_idx = _locate_span_event(spans, match.end() - 1)
                    if start_idx is None or end_idx is None or start_idx == end_idx:
                        continue
                    # Mark only the boundary messages to avoid misattributing middle interjections.
                    for hit_idx in (start_idx, end_idx):
                        hit_meta = metas[hit_idx]
                        hit_meta["topic_match"] = True
                        hit_kws = list(hit_meta.get("matched_keywords", []))
                        if kw_label not in hit_kws:
                            hit_kws.append(kw_label)
                        hit_meta["matched_keywords"] = hit_kws
                        if not single_matched[hit_idx] and not pre_matched[hit_idx]:
                            hit_meta["match_mode"] = "window"

    out: list[Event] = []
    matched_count = 0
    window_matched_count = 0
    for ev, meta in zip(events, metas, strict=True):
        if meta.get("topic_match"):
            matched_count += 1
            if meta.get("match_mode") == "window":
                window_matched_count += 1
        out.append(ev.model_copy(update={"metadata": meta}))

    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-SLICE] mark_topic_matches matched %d/%d events (window_matched=%d, %d keywords) "
        "in %.1f ms",
        matched_count,
        len(events),
        window_matched_count,
        len(matchers),
        elapsed_ms,
    )
    return out


def slice_topic_threads(
    events: list[Event],
    before: int = 3,
    after: int = 6,
    max_gap_minutes: int = 20,
    merge_gap_minutes: int = 30,
) -> tuple[list[Event], int]:
    """Expand topic anchors into contiguous discussion threads with full reply chains.

    Args:
        events: Pre-filtered events annotated with metadata['topic_match'].
        before: Preceding same-channel messages kept per matched anchor.
        after: Following same-channel messages kept per matched anchor.
        max_gap_minutes: Max gap in minutes for neighbor window expansion.
        merge_gap_minutes: Gap threshold separating distinct discussion threads in a channel.

    Returns:
        Tuple of (chronologically sorted events with metadata['thread_id'], thread_count).
    """
    t0 = time.perf_counter()
    by_channel: dict[str, list[Event]] = defaultdict(list)
    for ev in events:
        by_channel[ev.channel_id].append(ev)

    max_gap_sec = max_gap_minutes * 60
    merge_gap_sec = merge_gap_minutes * 60
    raw_threads: list[list[Event]] = []

    for channel_events in by_channel.values():
        ordered = sorted(channel_events, key=lambda e: (e.timestamp, e.event_id))
        if not ordered:
            continue

        if ordered[0].source_type in ("moments", "document"):
            for ev in ordered:
                if ev.metadata.get("topic_match"):
                    raw_threads.append([ev])
            continue

        id_to_idx = {ev.event_id: idx for idx, ev in enumerate(ordered)}
        children_by_parent: dict[str, list[int]] = defaultdict(list)
        for idx, ev in enumerate(ordered):
            if ev.reply_to_id and ev.reply_to_id in id_to_idx:
                children_by_parent[ev.reply_to_id].append(idx)

        kept_indices: set[int] = set()
        for idx, ev in enumerate(ordered):
            if not ev.metadata.get("topic_match"):
                continue
            kept_indices.add(idx)

            for prev_idx in range(max(0, idx - before), idx):
                if abs((ev.timestamp - ordered[prev_idx].timestamp).total_seconds()) <= max_gap_sec:
                    kept_indices.add(prev_idx)

            for next_idx in range(idx + 1, min(len(ordered), idx + after + 1)):
                if abs((ordered[next_idx].timestamp - ev.timestamp).total_seconds()) <= max_gap_sec:
                    kept_indices.add(next_idx)

        # Transitively pull in both reply parents and late reply children in the same channel.
        frontier = list(kept_indices)
        while frontier:
            cur_idx = frontier.pop()
            cur_ev = ordered[cur_idx]
            if cur_ev.reply_to_id and cur_ev.reply_to_id in id_to_idx:
                parent_idx = id_to_idx[cur_ev.reply_to_id]
                if parent_idx not in kept_indices:
                    kept_indices.add(parent_idx)
                    frontier.append(parent_idx)
            for child_idx in children_by_parent.get(cur_ev.event_id, []):
                if child_idx not in kept_indices:
                    kept_indices.add(child_idx)
                    frontier.append(child_idx)

        if not kept_indices:
            continue

        sorted_kept = [ordered[i] for i in sorted(kept_indices)]
        current_thread: list[Event] = [sorted_kept[0]]
        for ev in sorted_kept[1:]:
            gap = (ev.timestamp - current_thread[-1].timestamp).total_seconds()
            if gap > merge_gap_sec:
                raw_threads.append(current_thread)
                current_thread = [ev]
            else:
                current_thread.append(ev)
        raw_threads.append(current_thread)

    # Sort threads chronologically across channels so evolution reads naturally over time.
    raw_threads.sort(key=lambda th: (th[0].timestamp, th[0].event_id))
    assigned: list[Event] = []
    for t_num, thread_events in enumerate(raw_threads, start=1):
        tid = f"T{t_num:03d}"
        for ev in thread_events:
            meta = dict(ev.metadata)
            meta["thread_id"] = tid
            assigned.append(ev.model_copy(update={"metadata": meta}))

    assigned.sort(key=lambda e: (e.timestamp, e.event_id))
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-SLICE] slice_topic_threads produced %d threads (%d/%d events) in %.1f ms",
        len(raw_threads),
        len(assigned),
        len(events),
        elapsed_ms,
    )
    return assigned, len(raw_threads)


def format_topic_event_line(event: Event, event_lookup: dict[str, Event]) -> str:
    """Render a topic transcript line exposing sender_id for strict speaker attribution."""
    ts_str = event.timestamp.strftime("%Y-%m-%d %H:%M")
    marker = "[★] " if event.metadata.get("topic_match") else ""
    line = (
        f"[{event.event_id}] {ts_str} {marker}{event.sender_name} ({event.sender_id}): "
        f"{event.content}"
    )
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


def build_topic_chunks(
    events: list[Event],
    all_events_lookup: dict[str, Event],
    max_chars: int = 10000,
    max_events: int = 100,
) -> list[Chunk]:
    """Pack chronological discussion threads into bounded reading chunks across channels."""
    t0 = time.perf_counter()
    if not events:
        return []

    by_thread: dict[str, list[Event]] = defaultdict(list)
    for ev in events:
        tid = str(ev.metadata.get("thread_id") or f"E_{ev.event_id}")
        by_thread[tid].append(ev)

    ordered_threads = sorted(
        (sorted(th, key=lambda e: (e.timestamp, e.event_id)) for th in by_thread.values()),
        key=lambda th: (th[0].timestamp, th[0].event_id),
    )

    chunks: list[Chunk] = []
    chunk_seq = 1
    current_events: list[Event] = []
    current_blocks: list[str] = []
    current_chars = 0

    def _flush() -> None:
        nonlocal chunk_seq, current_events, current_blocks, current_chars
        if not current_events:
            return
        cid = f"chunk_{chunk_seq:04d}"
        chunk_seq += 1
        first = current_events[0]
        last = current_events[-1]
        distinct_channels = {e.channel_id for e in current_events}
        channel_id = first.channel_id if len(distinct_channels) == 1 else "multi"
        channel_name = (
            first.channel_name if len(distinct_channels) == 1 else "跨频道时间线"
        )
        start_str = first.timestamp.strftime("%Y-%m-%d %H:%M")
        end_str = last.timestamp.strftime("%Y-%m-%d %H:%M")
        header = f"# Chunk {cid} | {channel_name} | {start_str} ~ {end_str}"
        rendered = header + "\n\n" + "\n\n".join(current_blocks) + "\n"
        chunks.append(
            Chunk(
                chunk_id=cid,
                channel_id=channel_id,
                channel_name=channel_name,
                source_type=first.source_type,
                start_time=first.timestamp,
                end_time=last.timestamp,
                event_ids=[e.event_id for e in current_events],
                target_event_count=sum(
                    1 for e in current_events if e.metadata.get("topic_match")
                ),
                estimated_chars=len(rendered),
                rendered_text=rendered,
            )
        )
        current_events = []
        current_blocks = []
        current_chars = 0

    for thread_evs in ordered_threads:
        tid = str(thread_evs[0].metadata.get("thread_id") or "")
        ch_head = (
            f"## {tid} | {thread_evs[0].source_type} | {thread_evs[0].channel_name}".strip()
        )
        lines = [format_topic_event_line(ev, all_events_lookup) for ev in thread_evs]
        block = ch_head + "\n" + "\n".join(lines)

        would_exceed = current_events and (
            current_chars + len(block) > max_chars
            or len(current_events) + len(thread_evs) > max_events
        )
        if would_exceed:
            _flush()

        # If a single thread itself exceeds the budget, split it cleanly line by line.
        if not current_events and (len(block) > max_chars or len(thread_evs) > max_events):
            for ev, line in zip(thread_evs, lines, strict=True):
                if current_events and (
                    current_chars + len(line) + 1 > max_chars or len(current_events) >= max_events
                ):
                    _flush()
                if not current_events:
                    current_blocks.append(ch_head + "\n" + line)
                    current_chars += len(ch_head) + len(line) + 2
                else:
                    current_blocks[-1] += "\n" + line
                    current_chars += len(line) + 1
                current_events.append(ev)
            _flush()
            continue

        current_events.extend(thread_evs)
        current_blocks.append(block)
        current_chars += len(block) + 2

    _flush()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-SLICE] build_topic_chunks created %d chunks from %d events in %.1f ms",
        len(chunks),
        len(events),
        elapsed_ms,
    )
    return chunks
