"""Unit tests for PersonIR semantic diffing and Markdown changelog rendering."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auto_distill.differ import diff_person_ir, render_changelog_markdown
from auto_distill.models import Event, PersonIR

FIXTURE_IR = Path(__file__).parent / "fixtures" / "synthetic_person_ir.json"


def _load_fixture_ir() -> PersonIR:
    return PersonIR.model_validate_json(FIXTURE_IR.read_text(encoding="utf-8"))


def test_diff_identical_person_ir_reports_no_changes() -> None:
    """Identical snapshots must report has_changes=False and a clean no-change note."""
    ir = _load_fixture_ir()
    diff = diff_person_ir(ir, ir)
    assert diff.has_changes is False
    assert diff.added_evidence_ids == []
    assert diff.removed_evidence_ids == []

    md = render_changelog_markdown(diff)
    assert "两版快照无结构性变化" in md


def test_diff_person_ir_tracks_semantic_edits_and_hydrates_changelog() -> None:
    """Diff pairs renamed items via evidence overlap and renders structured changelog."""
    old_ir = _load_fixture_ir()
    raw = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    raw["snapshot_date"] = "2026-07-01"
    raw["aliases"] = ["Mo", "大陈", "老陈"]
    # Rename an existing experience item while preserving overlapping G2#2003 + adding G2#2099
    raw["experiences"][1]["item"] = "泰摩栗子 C3 ESP（2026 改款）"
    raw["experiences"][1]["evidence_ids"].append("G2#2099")
    raw["experiences"][1]["date_hint"] = "2026-04 ~ 2026-07"
    # Add a new decision sample & anti-pattern
    raw["values"][1]["decision_samples"].append(
        {
            "statement": "坚持按水位线做增量拉取而非全量重复重跑。",
            "evidence_level": "verbatim",
            "evidence_ids": ["G1#1099"],
            "date_hint": "2026-07",
        }
    )
    raw["values"][1]["anti_patterns"].append("无水位线全量硬覆写历史档案")
    # Add quote + temporal_shift conflict + caveat
    raw["voice"]["sample_quotes"].append(
        {
            "statement": "强调增量确定性的表达。",
            "evidence_level": "verbatim",
            "evidence_ids": ["G1#1099"],
        }
    )
    raw["conflicts"].append(
        {
            "topic": "从手动全量总结转向增量维护",
            "side_a": "早期直接一次性跑完导出即止。",
            "side_a_evidence_ids": ["G1#1005"],
            "side_b": "7 月后改为按水位线增量更新和跨版 diff。",
            "side_b_evidence_ids": ["G1#1099"],
            "nature": "temporal_shift",
            "note": "随语料持续增长演进出的工程习惯。",
        }
    )
    raw["boundaries"]["caveats"].append("2026-07 增量纳入最新讨论。")
    new_ir = PersonIR.model_validate(raw)

    diff = diff_person_ir(old_ir, new_ir)
    assert diff.has_changes is True
    assert diff.added_evidence_ids == ["G1#1099", "G2#2099"]
    assert diff.removed_evidence_ids == []
    assert any(m.field == "snapshot_date" and m.new == "2026-07-01" for m in diff.metadata_changes)
    assert diff.aliases_diff.added == ["老陈"]

    # Renamed item shares G2#2003, so it classifies as modified rather than remove+add.
    assert len(diff.experience_changes) == 1
    exp_ch = diff.experience_changes[0]
    assert exp_ch.status == "modified"
    assert exp_ch.old_item == "泰摩栗子 C3 ESP 手摇磨豆机"
    assert exp_ch.new_item == "泰摩栗子 C3 ESP（2026 改款）"
    assert exp_ch.added_evidence_ids == ["G2#2099"]

    assert len(diff.value_changes) == 1
    assert diff.value_changes[0].anti_patterns.added == ["无水位线全量硬覆写历史档案"]
    assert len(diff.value_changes[0].sample_changes) == 1
    assert diff.value_changes[0].sample_changes[0].status == "added"
    assert len(diff.voice_diff.quote_changes) == 1
    assert len(diff.conflict_changes) == 1
    assert diff.conflict_changes[0].status == "added"
    assert diff.boundaries_diff.caveats.added == ["2026-07 增量纳入最新讨论。"]

    tz = timezone(timedelta(hours=8))
    ev_index = {
        "G1#1099": Event(
            event_id="G1#1099",
            source_type="group_chat",
            channel_id="G1",
            channel_name="AI 架构讨论群",
            timestamp=datetime(2026, 7, 1, 9, 30, tzinfo=tz),
            sender_id="wxid_chenmo",
            sender_name="陈默",
            is_target=True,
            content="做增量更新一定要保护历史 event_id 不变。",
        )
    }
    md = render_changelog_markdown(diff, event_index=ev_index)
    assert "## 三、体验与品味清单变更" in md
    assert "## 六、跨场景反差与时间演变变更" in md
    assert "## 附录：证据索引变化" in md
    assert "做增量更新一定要保护历史 event_id 不变。" in md
