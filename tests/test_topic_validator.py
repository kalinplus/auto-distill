"""Unit tests for TopicIR anti-hallucination and speaker-attribution validation.

Uses synthetic topic workspaces and fault-injection mutations to confirm dangling IDs,
speaker misattribution on claims/shifts, and inverted timelines are flagged accurately.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auto_distill.models import Event
from auto_distill.topic_validator import validate_topic_ir

TZ_CN = timezone(timedelta(hours=8))


def _write_events(path: Path) -> None:
    """Write a small canonical multi-speaker events.jsonl spanning > 90 days."""
    events = [
        Event(
            event_id="G1#1",
            source_type="group_chat",
            channel_id="g1@chatroom",
            channel_name="工程群",
            timestamp=datetime(2024, 10, 1, 10, 0, tzinfo=TZ_CN),
            sender_id="wxid_alice",
            sender_name="Alice",
            is_target=False,
            content="AI 写代码目前只能写样板代码，复杂业务靠不住。",
            metadata={"topic_match": True},
        ),
        Event(
            event_id="G1#2",
            source_type="group_chat",
            channel_id="g1@chatroom",
            channel_name="工程群",
            timestamp=datetime(2024, 10, 1, 10, 5, tzinfo=TZ_CN),
            sender_id="wxid_bob",
            sender_name="Bob",
            is_target=False,
            content="Cursor 写 Python 小脚本其实已经很快了。",
            metadata={"topic_match": True},
        ),
        Event(
            event_id="G1#3",
            source_type="group_chat",
            channel_id="g1@chatroom",
            channel_name="工程群",
            timestamp=datetime(2026, 3, 1, 14, 0, tzinfo=TZ_CN),
            sender_id="wxid_alice",
            sender_name="Alice",
            is_target=False,
            content="现在 Claude Code 配合完备单测，已经能承担重构主力了。",
            metadata={"topic_match": True},
        ),
    ]
    with path.open("w", encoding="utf-8") as handle:
        for ev in events:
            handle.write(ev.model_dump_json() + "\n")


def _base_topic_ir() -> dict:
    """Return a valid TopicIR dictionary matching _write_events."""
    return {
        "slug": "ai-coding",
        "topic_name": "AI Coding 工具演进",
        "snapshot_date": "2026-06-01",
        "seed_keywords": ["AI 写代码", "Cursor", "Claude Code"],
        "one_line_summary": (
            "从 2024 年对样板代码的谨慎态度逐步演进为 2026 年结合单测承担重构主力。"
        ),
        "timeline": [
            {
                "period": "2024 Q4",
                "phase_title": "初期分化",
                "summary": "样板代码与小脚本场景获认可，复杂业务仍存疑。",
                "key_events": [
                    {
                        "statement": "Alice 认为复杂业务尚不可靠，Bob 肯定小脚本效率。",
                        "evidence_level": "verbatim",
                        "evidence_ids": ["G1#1", "G1#2"],
                        "speaker_ids": ["wxid_alice", "wxid_bob"],
                    }
                ],
            },
            {
                "period": "2026 Q1",
                "phase_title": "工作流成熟",
                "summary": "借助完备单测，AI Coding 工具开始承担重构。",
                "key_events": [
                    {
                        "statement": "Alice 分享 Claude Code + 单测的重构实践。",
                        "evidence_level": "verbatim",
                        "evidence_ids": ["G1#3"],
                        "speaker_ids": ["wxid_alice"],
                    }
                ],
            },
        ],
        "speakers": [
            {
                "speaker_id": "wxid_alice",
                "speaker_name": "Alice",
                "stance_summary": "早期谨慎，后期在有单测兜底的前提下积极采纳。",
                "claims": [
                    {
                        "statement": "2024 年认为复杂业务靠不住。",
                        "evidence_level": "verbatim",
                        "evidence_ids": ["G1#1"],
                    }
                ],
                "firsthand_experiences": [
                    {
                        "statement": "2026 年使用 Claude Code 配合单测完成重构。",
                        "evidence_level": "verbatim",
                        "evidence_ids": ["G1#3"],
                    }
                ],
            },
            {
                "speaker_id": "wxid_bob",
                "speaker_name": "Bob",
                "stance_summary": "早期即认可小脚本效率。",
                "claims": [
                    {
                        "statement": "肯定 Cursor 写 Python 小脚本速度。",
                        "evidence_level": "verbatim",
                        "evidence_ids": ["G1#2"],
                    }
                ],
            },
        ],
        "shifts": [
            {
                "speaker_id": "wxid_alice",
                "speaker_name": "Alice",
                "earlier_period": "2024-10",
                "earlier_stance": "认为只适合样板代码。",
                "earlier_evidence_ids": ["G1#1"],
                "later_period": "2026-03",
                "later_stance": "配合单测可承担重构主力。",
                "later_evidence_ids": ["G1#3"],
            }
        ],
        "debates": [
            {
                "question": "复杂业务代码能否交由 AI 生成",
                "position_a": "复杂业务早期不可靠",
                "position_a_evidence_ids": ["G1#1"],
                "position_b": "脚本场景效率提升明显",
                "position_b_evidence_ids": ["G1#2"],
                "status": "converged",
            }
        ],
        "consensus": [],
        "boundaries": {"uncovered_domains": ["移动端开发"]},
    }


def test_valid_topic_ir_passes(tmp_path: Path) -> None:
    """Baseline valid TopicIR passes with zero errors and zero warnings."""
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path)
    ir_path = tmp_path / "ir.json"
    ir_path.write_text(json.dumps(_base_topic_ir(), ensure_ascii=False), encoding="utf-8")

    report = validate_topic_ir(ir_path, events_path)
    assert report.valid is True
    assert report.errors == []
    assert report.warnings == []


def test_topic_validator_catches_dangling_and_misattributed_speakers(tmp_path: Path) -> None:
    """Dangling IDs and attributing Bob's quote to Alice must fail validation."""
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path)

    payload = _base_topic_ir()
    payload["debates"][0]["position_a_evidence_ids"] = ["G1#FAKE_ID"]
    # G1#2 was sent by wxid_bob, not wxid_alice!
    payload["speakers"][0]["claims"][0]["evidence_ids"] = ["G1#2"]
    payload["shifts"][0]["earlier_evidence_ids"] = ["G1#2"]

    bad_ir = tmp_path / "bad_ir.json"
    bad_ir.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    report = validate_topic_ir(bad_ir, events_path)
    assert report.valid is False
    assert len(report.errors) == 3


def test_topic_validator_warns_on_inverted_shift_and_single_phase_long_span(tmp_path: Path) -> None:
    """Inverted shift timestamps and >90d spans with 1 phase emit warnings."""
    events_path = tmp_path / "events.jsonl"
    _write_events(events_path)

    payload = _base_topic_ir()
    payload["timeline"] = [payload["timeline"][0]]
    # Swap earlier and later evidence IDs for Alice
    payload["shifts"][0]["earlier_evidence_ids"] = ["G1#3"]
    payload["shifts"][0]["later_evidence_ids"] = ["G1#1"]

    warn_ir = tmp_path / "warn_ir.json"
    warn_ir.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    report = validate_topic_ir(warn_ir, events_path)
    assert report.valid is True
    assert len(report.warnings) == 2
