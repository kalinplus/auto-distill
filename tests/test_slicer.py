"""Unit tests for deterministic noise filtering, context slicing, and chunking.

Exercises group-chat windowing, reply_to_id parent pull-in across gaps, direct chat
and moments preservation, and character-bounded chunk splitting on synthetic fixtures.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.models import Event
from auto_distill.slicer import build_chunks, filter_noise, format_event_line, slice_context

FIXTURE_EVENTS = Path(__file__).parent / "fixtures" / "synthetic_events.jsonl"


def test_filter_noise_drops_unreferenced_fillers_and_keeps_referenced() -> None:
    """Filler tokens drop unless another message replies to them via reply_to_id."""
    events = JSONLAdapter(FIXTURE_EVENTS).load_events()
    filtered = filter_noise(events)
    kept_ids = {ev.event_id for ev in filtered}

    assert "G1#1003" not in kept_ids  # "哈哈哈" unreferenced
    assert "G1#1006" not in kept_ids  # "[动画表情]" unreferenced
    assert "G1#1009" in kept_ids      # "收到" referenced by G1#1010


def test_slice_context_windows_group_chat_and_pulls_reply_parent() -> None:
    """Group slicing drops distant chatter, keeps window neighbors, and pulls reply parents."""
    events = JSONLAdapter(FIXTURE_EVENTS).load_events()
    filtered = filter_noise(events)
    sliced = slice_context(filtered, before=2, after=2, max_gap_minutes=30)
    kept_ids = {ev.event_id for ev in sliced}

    # Distant unrelated group messages (>30 min away) are pruned.
    assert "G1#1002" not in kept_ids
    assert "G1#1011" not in kept_ids
    assert "G1#1012" not in kept_ids

    # Target messages and in-window neighbors remain.
    assert {"G1#1004", "G1#1005", "G1#1007", "G1#1008", "G1#1009", "G1#1010"} <= kept_ids
    # G1#1001 is 45 min before G1#1005, pulled in because G1#1005.reply_to_id == G1#1001.
    assert "G1#1001" in kept_ids

    # Direct chats and moments are preserved in full.
    assert {"DM#3001", "DM#3002", "DM#3003", "DM#3004"} <= kept_ids
    assert {"SNS#4001", "SNS#4002", "SNS#4003"} <= kept_ids


def test_build_chunks_splits_on_budget_and_formats_reply() -> None:
    """Chunk builder enforces max_chars/max_events and renders target markers and replies."""
    events = JSONLAdapter(FIXTURE_EVENTS).load_events()
    lookup = {ev.event_id: ev for ev in events}
    sliced = slice_context(filter_noise(events))

    target_ev = lookup["G1#1008"]
    rendered_line = format_event_line(target_ev, lookup)
    assert "[★]" in rendered_line
    assert "reply to [G1#1007]" in rendered_line

    chunks = build_chunks(sliced, lookup, max_chars=450, max_events=3)
    assert len(chunks) > 4
    assert all(chunk.chunk_id.startswith("chunk_") for chunk in chunks)
    assert sum(len(chunk.event_ids) for chunk in chunks) == len(sliced)


def test_slice_context_min_target_chars_filters_only_group_anchors() -> None:
    """Short group-chat target events stop anchoring windows while DM/Moments stay intact."""
    events = JSONLAdapter(FIXTURE_EVENTS).load_events()
    filtered = filter_noise(events)
    # G1#1010 is 33 chars, DM#3004 is 31 chars, SNS#4003 is 36 chars.
    sliced = slice_context(
        filtered,
        before=0,
        after=0,
        max_gap_minutes=30,
        min_target_chars=38,
    )
    kept_ids = {ev.event_id for ev in sliced}

    assert "G1#1010" not in kept_ids  # Short group target event skipped as anchor
    assert "G1#1008" in kept_ids      # Longer group target event (40 chars) kept
    assert "G1#1007" in kept_ids      # Reply parent of G1#1008 pulled in
    assert "DM#3004" in kept_ids      # Short direct_chat event still preserved in full
    assert "SNS#4003" in kept_ids     # Short moments event still preserved in full


def _mk_group_ev(eid: str, ts: datetime, content: str, is_target: bool = True) -> Event:
    return Event(
        event_id=eid,
        source_type="group_chat",
        channel_id="g1",
        channel_name="Group 1",
        timestamp=ts,
        sender_id="wxid_t" if is_target else "wxid_o",
        sender_name="T" if is_target else "O",
        is_target=is_target,
        content=content,
    )


def test_slice_context_merges_consecutive_short_bursts_and_protects_recent() -> None:
    """Consecutive short bursts pass combined threshold; trailing window uses recent floor."""
    base = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    events = [
        # Old isolated short msg (20 chars < 50): should drop.
        _mk_group_ev("E1", base, "x" * 20),
        # Non-target break 10 min later.
        _mk_group_ev("E2", base + timedelta(minutes=10), "ok bro", is_target=False),
        # Old consecutive 3-message burst within 2 min (20 + 20 + 20 = 60 >= 50): all 3 kept.
        _mk_group_ev("E3", base + timedelta(minutes=11), "a" * 20),
        _mk_group_ev("E4", base + timedelta(minutes=12), "b" * 20),
        _mk_group_ev("E5", base + timedelta(minutes=13), "c" * 20),
        # Recent isolated short msg 30 days later (within recent_days=7, 18 chars >= 15): kept.
        _mk_group_ev("E6", base + timedelta(days=30), "z" * 18),
    ]

    sliced = slice_context(
        events,
        before=0,
        after=0,
        max_gap_minutes=30,
        min_target_chars=50,
        burst_gap_minutes=3,
        recent_days=7,
        recent_min_target_chars=15,
    )
    kept_ids = {ev.event_id for ev in sliced}

    assert "E1" not in kept_ids
    assert {"E3", "E4", "E5"} <= kept_ids
    assert "E6" in kept_ids
