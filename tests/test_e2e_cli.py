"""End-to-end CLI tests covering extract, query, validate, and build stages.

Executes the full Phase 1 walking skeleton in isolated temporary directories and
inspects generated manifest, chunks, report.md, and Agent Skill package contents.
"""

from __future__ import annotations

import json
from pathlib import Path

from auto_distill.cli import main

FIXTURE_EVENTS = Path(__file__).parent / "fixtures" / "synthetic_events.jsonl"
FIXTURE_IR = Path(__file__).parent / "fixtures" / "synthetic_person_ir.json"


def test_full_cli_pipeline_and_artifact_contents(tmp_path: Path, capsys) -> None:
    """Run extract -> query -> validate -> build and verify generated outputs."""
    ws_dir = tmp_path / "workspace" / "chen-mo"
    out_dir = tmp_path / "output" / "chen-mo"

    rc = main(
        [
            "extract",
            "--source",
            "jsonl",
            "--input",
            str(FIXTURE_EVENTS),
            "--slug",
            "chen-mo",
            "--name",
            "陈默",
            "--out",
            str(ws_dir),
            "--focus",
            "AI 工程实践",
        ]
    )
    assert rc == 0
    capsys.readouterr()

    manifest = json.loads((ws_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["canonical_ids"] == ["wxid_chenmo"]
    assert manifest["total_events"] == 25
    assert manifest["target_events"] == 13
    assert manifest["focus_topics"] == ["AI 工程实践"]
    assert (ws_dir / "chunks" / "index.json").exists()
    assert (ws_dir / "chunks" / "chunk_0001.md").exists()

    # Query by event ID with surrounding context and reply parent
    rc = main(
        [
            "query",
            "--workspace",
            str(ws_dir),
            "--event-id",
            "G1#1005",
            "--context",
            "1",
            "--json",
        ]
    )
    assert rc == 0
    query_by_id = json.loads(capsys.readouterr().out)
    assert len(query_by_id) == 1
    assert query_by_id[0]["reply_parent"]["event_id"] == "G1#1001"
    assert len(query_by_id[0]["context"]) >= 2

    # Query by keyword and source_type
    rc = main(
        [
            "query",
            "--workspace",
            str(ws_dir),
            "--keyword",
            "泰摩栗子",
            "--source-type",
            "group_chat",
            "--json",
        ]
    )
    assert rc == 0
    query_kw = json.loads(capsys.readouterr().out)
    assert len(query_kw) == 1
    assert query_kw[0]["event"]["event_id"] == "G2#2003"

    # Validate IR
    rc = main(["validate", "--workspace", str(ws_dir), "--ir", str(FIXTURE_IR)])
    assert rc == 0
    assert "VALID:" in capsys.readouterr().out

    # Build dual artifacts
    rc = main(
        [
            "build",
            "--workspace",
            str(ws_dir),
            "--ir",
            str(FIXTURE_IR),
            "--out",
            str(out_dir),
        ]
    )
    assert rc == 0
    capsys.readouterr()

    report_text = (out_dir / "report.md").read_text(encoding="utf-8")
    for heading in [
        "## 一、一句话概览",
        "## 二、个人经历与时间线",
        "## 三、体验与品味清单",
        "## 四、三观与决策样本",
        "## 五、表达 DNA 与互动模式",
        "## 六、跨场景反差与矛盾点",
        "## 七、专题聚焦摘录",
        "## 八、诚实边界与数据局限",
        "## 附录：原始证据索引",
    ]:
        assert heading in report_text
    # Hydrated verbatim quote from synthetic_events.jsonl must be present
    assert "Weekenders Coffee" in report_text
    assert "泰摩栗子 C3 ESP" in report_text

    skill_dir = out_dir / "skill" / "chen-mo"
    skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\nname: chen-mo\n")
    assert len(skill_md.splitlines()) <= 350
    assert "## 四、七条运行纪律" in skill_md
    assert "7. **遵守时间边界**" in skill_md

    assert "Weekenders Coffee" in (skill_dir / "references" / "casebook.md").read_text(
        encoding="utf-8"
    )
    assert "别一上来就微调" in (skill_dir / "references" / "voice.md").read_text(encoding="utf-8")
    assert "跨场景反差" in (skill_dir / "references" / "conflicts.md").read_text(encoding="utf-8")

    skill_manifest = json.loads((skill_dir / "manifest.json").read_text(encoding="utf-8"))
    assert skill_manifest["slug"] == "chen-mo"
    assert skill_manifest["snapshot_date"] == "2026-06-15"


def test_build_refuses_tampered_ir(tmp_path: Path) -> None:
    """Build must fail with non-zero exit code and emit no artifacts when IR has fake IDs."""
    ws_dir = tmp_path / "ws"
    out_dir = tmp_path / "out"
    assert (
        main(
            [
                "extract",
                "--source",
                "jsonl",
                "--input",
                str(FIXTURE_EVENTS),
                "--slug",
                "chen-mo",
                "--name",
                "陈默",
                "--out",
                str(ws_dir),
            ]
        )
        == 0
    )

    tampered = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    tampered["values"][0]["decision_samples"][0]["evidence_ids"] = ["G1#DOES_NOT_EXIST"]
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")

    rc = main(
        [
            "build",
            "--workspace",
            str(ws_dir),
            "--ir",
            str(tampered_path),
            "--out",
            str(out_dir),
        ]
    )
    assert rc == 1
    assert not (out_dir / "report.md").exists()
    assert not (out_dir / "skill").exists()


def test_compact_extract_and_regex_min_chars_query(tmp_path: Path, capsys) -> None:
    """Compact extract keeps all targets in events.jsonl, filters chunks, and queries regex."""
    ws_dir = tmp_path / "ws_compact"
    rc = main(
        [
            "extract",
            "--source",
            "jsonl",
            "--input",
            str(FIXTURE_EVENTS),
            "--slug",
            "chen-mo",
            "--name",
            "陈默",
            "--out",
            str(ws_dir),
            "--window-before",
            "0",
            "--window-after",
            "0",
            "--min-target-chars",
            "38",
            "--burst-gap-minutes",
            "3",
            "--recent-days",
            "7",
            "--recent-min-target-chars",
            "35",
            "--compact-events",
        ]
    )
    assert rc == 0
    capsys.readouterr()

    manifest = json.loads((ws_dir / "manifest.json").read_text(encoding="utf-8"))
    # Manifest totals reflect full raw_events even when --compact-events prunes unrelated chatter.
    assert manifest["total_events"] == 25
    assert manifest["target_events"] == 13
    assert manifest["sliced_events"] < manifest["target_events"] + 5

    stored_ids = {
        json.loads(line)["event_id"]
        for line in (ws_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert "G1#1010" in stored_ids   # Short target message preserved in events.jsonl
    assert "G1#1002" not in stored_ids  # Distant unrelated group chatter pruned

    rc = main(
        [
            "query",
            "--workspace",
            str(ws_dir),
            "--keyword",
            "re:(LoRA|微调)",
            "--target-only",
            "--min-chars",
            "40",
            "--json",
        ]
    )
    assert rc == 0
    matched = json.loads(capsys.readouterr().out)
    assert len(matched) == 1
    assert matched[0]["event"]["event_id"] == "G1#1005"

    # Invalid regex must fail cleanly with non-zero exit code.
    rc_bad = main(
        [
            "query",
            "--workspace",
            str(ws_dir),
            "--keyword",
            "re:[unclosed",
        ]
    )
    assert rc_bad == 2
    capsys.readouterr()


def test_cli_update_diff_and_rebuild_workflow(tmp_path: Path, capsys) -> None:
    """Exercise extract -> validate -> update -> validate v2 -> diff -> build end-to-end."""
    events_path = tmp_path / "live_events.jsonl"
    events_path.write_text(FIXTURE_EVENTS.read_text(encoding="utf-8"), encoding="utf-8")
    ws_dir = tmp_path / "ws"
    out_dir = tmp_path / "out"

    assert (
        main(
            [
                "extract",
                "--source",
                "jsonl",
                "--input",
                str(events_path),
                "--slug",
                "chen-mo",
                "--name",
                "陈默",
                "--out",
                str(ws_dir),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["validate", "--workspace", str(ws_dir), "--ir", str(FIXTURE_IR)]) == 0
    capsys.readouterr()

    # Append post-watermark messages to the live JSONL feed.
    extra_events = [
        {
            "event_id": "G1#1099",
            "source_type": "group_chat",
            "channel_id": "G1",
            "channel_name": "后端与AI架构讨论群",
            "timestamp": "2026-06-20T14:00:00+08:00",
            "sender_id": "wxid_peer1",
            "sender_name": "阿强",
            "is_target": False,
            "content": "如果每月都要追更群聊，是不是还得重跑全量？",
        },
        {
            "event_id": "G1#1100",
            "source_type": "group_chat",
            "channel_id": "G1",
            "channel_name": "后端与AI架构讨论群",
            "timestamp": "2026-06-20T14:02:00+08:00",
            "sender_id": "wxid_chenmo",
            "sender_name": "陈默",
            "is_target": True,
            "content": "不用重跑全量，按水位线增量拉新片段然后对前后快照做 diff 就行。",
            "reply_to_id": "G1#1099",
        },
    ]
    with events_path.open("a", encoding="utf-8") as handle:
        for row in extra_events:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    assert (
        main(
            [
                "update",
                "--workspace",
                str(ws_dir),
                "--delta-label",
                "v2-delta",
                "--json",
            ]
        )
        == 0
    )
    update_payload = json.loads(capsys.readouterr().out)
    assert update_payload["record"]["added_events"] == 2
    assert update_payload["record"]["added_target_events"] == 1
    assert (ws_dir / "deltas" / "v2-delta" / "chunks" / "chunk_0001.md").exists()

    ir_v2_data = json.loads(FIXTURE_IR.read_text(encoding="utf-8"))
    ir_v2_data["snapshot_date"] = "2026-06-20"
    ir_v2_data["values"][1]["decision_samples"].append(
        {
            "statement": "追更人物档案主张按水位线做增量切块并做跨快照 diff，避免全量返工。",
            "evidence_level": "verbatim",
            "evidence_ids": ["G1#1100"],
            "date_hint": "2026-06",
        }
    )
    ir_v2_path = tmp_path / "person_ir_v2.json"
    ir_v2_path.write_text(json.dumps(ir_v2_data, ensure_ascii=False, indent=2), encoding="utf-8")

    assert main(["validate", "--workspace", str(ws_dir), "--ir", str(ir_v2_path)]) == 0
    capsys.readouterr()

    changelog_path = out_dir / "changelog.md"
    assert (
        main(
            [
                "diff",
                "--old",
                str(FIXTURE_IR),
                "--new",
                str(ir_v2_path),
                "--workspace",
                str(ws_dir),
                "--out",
                str(changelog_path),
            ]
        )
        == 0
    )
    assert "has_changes=True" in capsys.readouterr().out
    changelog_text = changelog_path.read_text(encoding="utf-8")
    assert "`2026-06-15` -> `2026-06-20`" in changelog_text
    assert "`G1#1100`" in changelog_text
    assert "按水位线增量拉新片段然后对前后快照做 diff 就行" in changelog_text

    assert main(["diff", "--old", str(FIXTURE_IR), "--new", str(ir_v2_path), "--json"]) == 0
    diff_json = json.loads(capsys.readouterr().out)
    assert diff_json["has_changes"] is True
    assert diff_json["added_evidence_ids"] == ["G1#1100"]

    assert (
        main(
            [
                "build",
                "--workspace",
                str(ws_dir),
                "--ir",
                str(ir_v2_path),
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )
    assert "2026-06-20" in (out_dir / "report.md").read_text(encoding="utf-8")
