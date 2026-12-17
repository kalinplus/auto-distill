"""Unit tests for heuristic topic matching, thread slicing, and chronological chunking.

Verifies substring and regex matching, asymmetric thread expansion, transitive reply
parent/child pull-in across gaps, thread splitting, and sender_id chunk formatting.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from auto_distill.models import Event
from auto_distill.topic_slicer import (
    build_topic_chunks,
    mark_topic_matches,
    slice_topic_threads,
)

TZ_CN = timezone(timedelta(hours=8))


def _ev(
    eid: str,
    minutes: int,
    sender: str,
    content: str,
    channel: str = "g1@chatroom",
    cname: str = "工程群",
    source_type: str = "group_chat",
    reply_to_id: str | None = None,
) -> Event:
    """Create a synthetic Event offset by minutes from a fixed baseline."""
    base = datetime(2025, 1, 10, 10, 0, tzinfo=TZ_CN)
    return Event(
        event_id=eid,
        source_type=source_type,  # type: ignore[arg-type]
        channel_id=channel,
        channel_name=cname,
        timestamp=base + timedelta(minutes=minutes),
        sender_id=f"wxid_{sender}",
        sender_name=sender,
        is_target=False,
        content=content,
        reply_to_id=reply_to_id,
    )


def test_mark_topic_matches_plain_and_regex() -> None:
    """Both case-insensitive substrings and 're:' regex patterns annotate topic_match."""
    events = [
        _ev("E1", 0, "Alice", "最近大家都在用 Cursor 吗"),
        _ev("E2", 5, "Bob", "Claude Code 配合单测很稳"),
        _ev("E3", 10, "Carol", "中午去吃拉面"),
    ]
    marked = mark_topic_matches(events, ["cursor", "re:claude\\s+code"])
    assert marked[0].metadata.get("topic_match") is True
    assert marked[1].metadata.get("topic_match") is True
    assert "topic_match" not in marked[2].metadata


def test_slice_topic_threads_asymmetric_window_and_bidirectional_replies() -> None:
    """Thread slicing keeps asymmetric neighbors plus late reply children and parents."""
    events = [
        _ev("E0", 0, "Alice", "先聊聊普通架构"),  # 50m before anchor -> outside 20m gap
        _ev("E1", 45, "Bob", "大家用啥写前端"),   # 5m before anchor -> kept via before=3
        _ev("E2", 50, "Carol", "最近切到 Cursor 了", reply_to_id="E0"),  # anchor + pulls E0!
        _ev("E3", 52, "Bob", "补全确实快"),        # after=6 -> kept
        _ev("E4", 54, "Alice", "不过重构大文件容易漏"),  # after=6 -> kept
        _ev("E5", 105, "Dan", "刚看到上面的讨论，我实测也一样", reply_to_id="E4"),  # late child
        _ev("E6", 200, "Eve", "周末去爬山吗"),    # unrelated far message -> dropped
        # Separate second thread in another group earlier than E0/E5? Wait: day+1
        _ev(
            "M1",
            1440,
            "Carol",
            "用 Cursor 写完一个小工具",
            channel="m_carol",
            source_type="moments",
        ),
    ]
    marked = mark_topic_matches(events, ["cursor"])
    sliced, thread_count = slice_topic_threads(
        marked, before=3, after=6, max_gap_minutes=20, merge_gap_minutes=30
    )
    kept_ids = {ev.event_id for ev in sliced}
    assert {"E0", "E1", "E2", "E3", "E4", "E5", "M1"} <= kept_ids
    assert "E6" not in kept_ids
    # E0 (0m), E1-E4 (45-54m), E5 (105m), and M1 (1440m) split cleanly by merge_gap_minutes=30.
    assert thread_count == 4


def test_build_topic_chunks_orders_chronologically_with_sender_ids() -> None:
    """Chunks order cross-channel threads chronologically and expose sender_id + [★]."""
    e_later = _ev("G2#1", 120, "Bob", "Codex 也不错", channel="g2@chatroom", cname="AI群")
    e_earlier = _ev("G1#1", 10, "Alice", "Cursor 刚上线", channel="g1@chatroom", cname="工程群")
    marked = mark_topic_matches([e_later, e_earlier], ["cursor", "codex"])
    sliced, _ = slice_topic_threads(marked)
    lookup = {ev.event_id: ev for ev in sliced}

    chunks = build_topic_chunks(sliced, lookup, max_chars=120, max_events=5)
    assert len(chunks) == 2
    assert "G1#1" in chunks[0].rendered_text
    assert "[★] Alice (wxid_Alice):" in chunks[0].rendered_text
    assert "G2#1" in chunks[1].rendered_text


def test_mark_topic_matches_micro_window_ignores_noise_and_interjection() -> None:
    """Window matching bridges bursts across noise without tagging middle speakers."""
    events = [
        _ev("E1", 0, "Alice", "这个框架接口比较简洁"),
        _ev("E2", 0, "Alice", "[图片]"),
        _ev("E3", 1, "Alice", "好迁移"),
        _ev("E4", 10, "Bob", "我们老服务适合啥框架"),
        _ev("E5", 10, "Dan", "中午一起去喝手冲咖啡吧"),
        _ev("E6", 11, "Bob", "准备迁移过去"),
    ]
    marked = mark_topic_matches(
        events,
        ["re:框架.{0,20}(迁移|替代)"],
        window_events=3,
        window_minutes=3,
    )
    by_id = {ev.event_id: ev for ev in marked}

    assert by_id["E1"].metadata.get("topic_match") is True
    assert by_id["E1"].metadata.get("match_mode") == "window"
    assert by_id["E3"].metadata.get("topic_match") is True
    assert by_id["E3"].metadata.get("match_mode") == "window"
    assert "topic_match" not in by_id["E2"].metadata

    assert by_id["E4"].metadata.get("topic_match") is True
    assert by_id["E4"].metadata.get("match_mode") == "window"
    assert by_id["E6"].metadata.get("topic_match") is True
    assert by_id["E6"].metadata.get("match_mode") == "window"
    # Middle unrelated speaker turn must NOT be falsely marked as topic_match.
    assert "topic_match" not in by_id["E5"].metadata

    # Re-running mark_topic_matches on already window-tagged events preserves match_mode.
    remarked = mark_topic_matches(marked, ["re:框架.{0,20}(迁移|替代)"])
    assert remarked[0].metadata.get("match_mode") == "window"


def test_mark_topic_matches_micro_window_boundaries() -> None:
    """Gap overflow, cross-channel, Moments, and window_events=1 do not cross-match."""
    events = [
        # Exceeds window_minutes=3 (5 minutes apart)
        _ev("G1", 0, "Alice", "这个框架风格不错"),
        _ev("G2", 5, "Alice", "我准备迁移过去"),
        # Different channels at the same timestamp
        _ev("C1", 10, "Alice", "工具链太重", channel="g1@chatroom"),
        _ev("C2", 10, "Bob", "很难迁移", channel="g2@chatroom"),
        # Moments must never be joined in a sliding window
        _ev("M1", 20, "Carol", "框架测评", channel="m_carol", source_type="moments"),
        _ev("M2", 20, "Carol", "很值得迁移", channel="m_carol", source_type="moments"),
    ]
    kws = ["re:(框架|工具).{0,20}迁移"]
    marked = mark_topic_matches(events, kws, window_events=3, window_minutes=3)
    assert not any(ev.metadata.get("topic_match") for ev in marked)

    # window_events=1 disables cross-message matching even for adjacent messages
    burst = [
        _ev("B1", 0, "Bob", "适合啥框架"),
        _ev("B2", 1, "Bob", "准备迁移过去"),
    ]
    disabled = mark_topic_matches(burst, kws, window_events=1, window_minutes=3)
    assert not any(ev.metadata.get("topic_match") for ev in disabled)
