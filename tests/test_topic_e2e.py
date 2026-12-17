"""End-to-end tests for Topic View over a synthetic multi-year SIWX SQLite database.

Exercises groups discovery, multi-group + Moments topic extraction, query --sender,
speaker-attributed validation, and compilation of topic_report.md + topic-panel Skill.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auto_distill.cli import main


def _tbl_name(chat_id: str) -> str:
    """Compute WeChat Msg_<md5> table name."""
    return "Msg_" + hashlib.md5(chat_id.encode("utf-8")).hexdigest()


def _create_topic_siwx_db(tmp_path: Path) -> Path:
    """Build a synthetic SIWX directory spanning 2024-2026 with 3 speakers across groups & SNS."""
    root = tmp_path / "siwx_out"
    acc = root / "wxid_owner_01_a1b2"
    (acc / "contact").mkdir(parents=True)
    (acc / "session").mkdir(parents=True)
    (acc / "message").mkdir(parents=True)
    (acc / "sns").mkdir(parents=True)

    c_conn = sqlite3.connect(acc / "contact" / "contact.db")
    c_conn.execute(
        "CREATE TABLE contact(id INTEGER PRIMARY KEY, username TEXT, local_type INTEGER, "
        "alias TEXT, encrypt_username TEXT, flag INTEGER, delete_flag INTEGER, "
        "verify_flag INTEGER, remark TEXT, remark_quan_pin TEXT, "
        "remark_pin_yin_initial TEXT, nick_name TEXT)"
    )
    c_conn.execute("CREATE TABLE name2id(username TEXT PRIMARY KEY)")
    c_conn.execute(
        "CREATE TABLE chat_room(id INTEGER PRIMARY KEY, username TEXT, owner TEXT, ext_buffer BLOB)"
    )
    c_conn.execute(
        "CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER, "
        "CONSTRAINT room_member UNIQUE(room_id, member_id))"
    )
    rows = [
        (1, "wxid_owner_01", 1, "", "", 0, 0, 0, "", "", "", "Owner"),
        (2, "wxid_alice", 1, "", "", 0, 0, 0, "Alice", "", "", "Alice"),
        (3, "wxid_bob", 1, "", "", 0, 0, 0, "Bob", "", "", "Bob"),
        (4, "wxid_carol", 1, "", "", 0, 0, 0, "Carol", "", "", "Carol"),
        (5, "100@chatroom", 2, "", "", 0, 0, 0, "", "", "", "AI 工程实战群"),
        (6, "200@chatroom", 2, "", "", 0, 0, 0, "", "", "", "独立开发交流群"),
        (7, "300@chatroom", 2, "", "", 0, 0, 0, "", "", "", "周末美食群"),
    ]
    for row in rows:
        c_conn.execute("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
        c_conn.execute("INSERT INTO name2id VALUES (?)", (row[1],))

    c_conn.execute("INSERT INTO chat_room VALUES (10, '100@chatroom', 'wxid_owner_01', NULL)")
    c_conn.execute("INSERT INTO chat_room VALUES (11, '200@chatroom', 'wxid_owner_01', NULL)")
    c_conn.execute("INSERT INTO chat_room VALUES (12, '300@chatroom', 'wxid_owner_01', NULL)")
    for room_id, member_id in [(10, 1), (10, 2), (10, 3), (11, 1), (11, 4), (12, 1), (12, 2)]:
        c_conn.execute("INSERT INTO chatroom_member VALUES (?, ?)", (room_id, member_id))
    c_conn.commit()
    c_conn.close()

    tz_cn = timezone(timedelta(hours=8))
    ts_2024 = int(datetime(2024, 10, 15, 10, 0, tzinfo=tz_cn).timestamp())
    ts_2026 = int(datetime(2026, 4, 20, 15, 0, tzinfo=tz_cn).timestamp())

    s_conn = sqlite3.connect(acc / "session" / "session.db")
    s_conn.execute("CREATE TABLE SessionTable(username TEXT PRIMARY KEY, sort_timestamp INTEGER)")
    s_conn.execute("INSERT INTO SessionTable VALUES ('100@chatroom', ?)", (ts_2026,))
    s_conn.execute("INSERT INTO SessionTable VALUES ('200@chatroom', ?)", (ts_2026 - 100,))
    s_conn.execute("INSERT INTO SessionTable VALUES ('300@chatroom', ?)", (ts_2024,))
    s_conn.commit()
    s_conn.close()

    msg_ddl = (
        "CREATE TABLE [{tbl}]("
        "local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, "
        "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, "
        "upload_status INTEGER, download_status INTEGER, server_seq INTEGER, "
        "origin_source INTEGER, source TEXT, message_content TEXT, compress_content TEXT)"
    )
    m0 = sqlite3.connect(acc / "message" / "message_0.db")
    m0.execute("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
    for un in ("wxid_owner_01", "wxid_alice", "wxid_bob", "wxid_carol"):
        m0.execute("INSERT INTO Name2Id VALUES (?, 0)", (un,))

    def _ins(tbl: str, srv: int, ltype: int, rsid: int, ts: int, body: str) -> None:
        m0.execute(
            f"INSERT INTO [{tbl}] (server_id, local_type, real_sender_id, create_time, "
            "origin_source, message_content) VALUES (?, ?, ?, ?, 0, ?)",
            (srv, ltype, rsid, ts, body),
        )

    t100 = _tbl_name("100@chatroom")
    m0.execute(msg_ddl.format(tbl=t100))
    _ins(t100, 1001, 1, 2, ts_2024, "AI写代码目前在复杂架构里很容易幻觉，不建议主力用。")
    _ins(t100, 1002, 1, 3, ts_2024 + 120, "Cursor 写样板脚本很顺手，能省不少时间。")
    _ins(
        t100,
        1003,
        244813135921,
        2,
        ts_2026,
        (
            "<msg><appmsg><title>我现在改观了，Claude Code 配合单测在重构老项目时非常稳。</title>"
            '<refermsg type="1"><svrid>1002</svrid><displayname>Bob</displayname>'
            "<content>Cursor 写样板脚本很顺手</content></refermsg></appmsg></msg>"
        ),
    )

    t200 = _tbl_name("200@chatroom")
    m0.execute(msg_ddl.format(tbl=t200))
    _ins(t200, 2001, 1, 4, ts_2026 + 3600, "独立开发用 Codex 跑夜间单测和修小 bug 真香。")

    # Off-topic group 300@chatroom must not leak into chunks
    t300 = _tbl_name("300@chatroom")
    m0.execute(msg_ddl.format(tbl=t300))
    _ins(t300, 3001, 1, 2, ts_2026 + 7200, "这家潮汕火锅牛肉丸特别弹牙。")
    m0.commit()
    m0.close()

    # Moments post from Carol on topic
    sns_conn = sqlite3.connect(acc / "sns" / "sns.db")
    sns_conn.execute(
        "CREATE TABLE SnsTimeLine(tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT)"
    )
    tid = ((ts_2026 * 1000) << 23) - (1 << 64)
    sns_xml = (
        "<Root><TimelineObject><username>wxid_carol</username>"
        f"<createTime>{ts_2026 + 86400}</createTime>"
        "<contentDesc>用 Claude Code 一晚上重构完了三年老代码，测试全绿。</contentDesc>"
        "</TimelineObject></Root>"
    )
    sns_conn.execute("INSERT INTO SnsTimeLine VALUES (?, 'wxid_carol', ?)", (tid, sns_xml))
    sns_conn.commit()
    sns_conn.close()
    return root


def test_topic_view_cli_end_to_end(tmp_path: Path, capsys) -> None:
    """Verify groups -> topic extract -> query --sender -> topic validate -> topic build."""
    root = _create_topic_siwx_db(tmp_path)
    ws_dir = tmp_path / "ws_topic"
    out_dir = tmp_path / "out_topic"

    assert main(["groups", "--siwx-dir", str(root), "--json"]) == 0
    grp_data = json.loads(capsys.readouterr().out)
    assert len(grp_data["groups"]) == 3

    assert (
        main(
            [
                "topic",
                "extract",
                "--source",
                "siwx",
                "--siwx-dir",
                str(root),
                "--slug",
                "ai-coding",
                "--name",
                "AI Coding 工具演进",
                "--keywords",
                "AI写代码,Cursor",
                "--keyword",
                "re:Claude.{0,5}Code",
                "--keyword",
                "Codex",
                "--out",
                str(ws_dir),
            ]
        )
        == 0
    )
    capsys.readouterr()

    manifest = json.loads((ws_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["matched_events"] == 5
    assert manifest["window_matched_events"] == 0
    assert manifest["thread_count"] == 4
    assert manifest["keyword_hits"]["Cursor"] == 1
    assert manifest["keyword_hits"]["re:Claude.{0,5}Code"] == 2
    assert manifest["keyword_hits"]["AI写代码"] == 1
    assert manifest["keyword_hits"]["Codex"] == 1
    channel_names = {c["channel_name"] for c in manifest["channel_stats"]}
    assert "周末美食群" not in channel_names
    assert {"AI 工程实战群", "独立开发交流群", "Carol的朋友圈"} == channel_names

    # Query Alice's events via --sender
    assert main(["query", "--workspace", str(ws_dir), "--sender", "Alice", "--json"]) == 0
    alice_res = json.loads(capsys.readouterr().out)
    assert len(alice_res) == 2
    alice_early_id = alice_res[0]["event"]["event_id"]
    alice_late_id = alice_res[1]["event"]["event_id"]

    assert main(["query", "--workspace", str(ws_dir), "--sender", "wxid_bob", "--json"]) == 0
    bob_id = json.loads(capsys.readouterr().out)[0]["event"]["event_id"]

    assert main(["query", "--workspace", str(ws_dir), "--sender", "Carol", "--json"]) == 0
    carol_res = json.loads(capsys.readouterr().out)
    carol_group_id = carol_res[0]["event"]["event_id"]
    carol_sns_id = carol_res[1]["event"]["event_id"]

    topic_ir = {
        "slug": "ai-coding",
        "topic_name": "AI Coding 工具演进",
        "snapshot_date": "2026-06-01",
        "seed_keywords": ["AI写代码", "Cursor", "Claude Code", "Codex"],
        "one_line_summary": (
            "群内讨论从 2024 年对复杂架构幻觉的警惕，"
            "演进为 2026 年在完备单测下大规模落地重构。"
        ),
        "timeline": [
            {
                "period": "2024-10",
                "phase_title": "初期分化",
                "summary": "样板代码提效与复杂架构幻觉并存。",
                "key_events": [
                    {
                        "statement": "Alice 警示复杂架构幻觉，Bob 认可 Cursor 样板脚本效率。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [alice_early_id, bob_id],
                        "speaker_ids": ["wxid_alice", "wxid_bob"],
                    }
                ],
            },
            {
                "period": "2026-04",
                "phase_title": "单测兜底重构期",
                "summary": "多位成员开始使用 Claude Code 与 Codex 承担重构与夜间单测。",
                "key_events": [
                    {
                        "statement": "Alice 与 Carol 均分享通过测试兜底完成老项目重构的一手实践。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [alice_late_id, carol_group_id, carol_sns_id],
                        "speaker_ids": ["wxid_alice", "wxid_carol"],
                    }
                ],
                "shift_note": "早期反对者 Alice 转为肯定。",
            },
        ],
        "speakers": [
            {
                "speaker_id": "wxid_alice",
                "speaker_name": "Alice",
                "stance_summary": "从早期怀疑转向单测配合下的主力重构使用。",
                "claims": [
                    {
                        "statement": "2024 年认为复杂架构易幻觉，不建议主力用。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [alice_early_id],
                    }
                ],
                "firsthand_experiences": [
                    {
                        "statement": "2026 年用 Claude Code 配合单测重构老项目感觉很稳。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [alice_late_id],
                    }
                ],
            },
            {
                "speaker_id": "wxid_bob",
                "speaker_name": "Bob",
                "stance_summary": "较早认可 Cursor 样板代码提效。",
                "claims": [
                    {
                        "statement": "肯定 Cursor 写样板脚本省时间。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [bob_id],
                    }
                ],
            },
            {
                "speaker_id": "wxid_carol",
                "speaker_name": "Carol",
                "stance_summary": "积极在独立开发中使用 Codex 与 Claude Code。",
                "claims": [
                    {
                        "statement": (
                            "使用 Codex 跑夜间单测修 bug，并用 Claude Code 一晚重构老代码。"
                        ),
                        "evidence_level": "verbatim",
                        "evidence_ids": [carol_group_id, carol_sns_id],
                    }
                ],
            },
        ],
        "shifts": [
            {
                "speaker_id": "wxid_alice",
                "speaker_name": "Alice",
                "earlier_period": "2024-10",
                "earlier_stance": "认为复杂架构容易幻觉，不建议主力使用。",
                "earlier_evidence_ids": [alice_early_id],
                "later_period": "2026-04",
                "later_stance": "配合单测重构老项目体验很稳。",
                "later_evidence_ids": [alice_late_id],
                "trigger_note": "工具演进叠加完备单元测试兜底。",
            }
        ],
        "debates": [
            {
                "question": "复杂项目能否直接交由 AI 工具主力编写",
                "position_a": "早期认为复杂架构易产生幻觉",
                "position_a_evidence_ids": [alice_early_id],
                "position_b": "通过完备单测约束后可稳定重构老代码",
                "position_b_evidence_ids": [alice_late_id, carol_sns_id],
                "status": "converged",
            }
        ],
        "consensus": [
            {
                "statement": "单元测试兜底是 AI 工程落地的关键前提。",
                "evidence_level": "inference",
                "evidence_ids": [alice_late_id, carol_group_id, carol_sns_id],
            }
        ],
        "boundaries": {"uncovered_domains": ["团队多人协作冲突管理"]},
    }
    ir_path = tmp_path / "topic_ir.json"
    ir_path.write_text(json.dumps(topic_ir, ensure_ascii=False), encoding="utf-8")

    assert main(["topic", "validate", "--workspace", str(ws_dir), "--ir", str(ir_path)]) == 0
    assert (
        main(
            [
                "topic",
                "build",
                "--workspace",
                str(ws_dir),
                "--ir",
                str(ir_path),
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )

    report_text = (out_dir / "topic_report.md").read_text(encoding="utf-8")
    for heading in [
        "## 一、一句话概览",
        "## 二、观点随时间的演变",
        "## 三、核心发言人立场与一手体验",
        "## 四、个人立场演变与改口记录",
        "## 五、核心分歧与辩论焦点",
        "## 六、阶段性共识",
        "## 七、诚实边界与数据局限",
        "## 附录：原始证据索引",
    ]:
        assert heading in report_text
    assert "重构完了三年老代码" in report_text

    skill_dir = out_dir / "skill" / "ai-coding"
    skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\nname: ai-coding\n")
    assert len(skill_md.splitlines()) <= 350
    assert "## 四、七条运行纪律" in skill_md
    assert "1. **严禁张冠李戴**" in skill_md
    assert (skill_dir / "references" / "timeline.md").exists()
    assert (skill_dir / "references" / "speakers.md").exists()
    assert (skill_dir / "references" / "debates.md").exists()
    skill_manifest = json.loads((skill_dir / "manifest.json").read_text(encoding="utf-8"))
    assert skill_manifest["mode"] == "topic"
    assert skill_manifest["speaker_count"] == 3

    # Tampered IR must refuse to build
    tampered = dict(topic_ir)
    tampered["speakers"][0]["claims"][0]["evidence_ids"] = [bob_id]  # wrong speaker!
    tampered_path = tmp_path / "tampered_topic.json"
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    bad_out = tmp_path / "bad_out"
    assert (
        main(
            [
                "topic",
                "build",
                "--workspace",
                str(ws_dir),
                "--ir",
                str(tampered_path),
                "--out",
                str(bad_out),
            ]
        )
        == 1
    )
    assert not (bad_out / "topic_report.md").exists()


def test_topic_siwx_micro_window_recall(tmp_path: Path, capsys) -> None:
    """Verify micro-turn window rescues split WeChat bursts end-to-end via SIWXTopicAdapter."""
    root = _create_topic_siwx_db(tmp_path)
    acc = root / "wxid_owner_01_a1b2"
    m0 = sqlite3.connect(acc / "message" / "message_0.db")
    t200 = _tbl_name("200@chatroom")
    base_ts = int(datetime(2026, 5, 1, 12, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
    m0.execute(
        f"INSERT INTO [{t200}] (server_id, local_type, real_sender_id, create_time, "
        "origin_source, message_content) VALUES (?, 1, ?, ?, 0, ?)",
        (2002, 4, base_ts, "这个新框架接口很简洁"),
    )
    m0.execute(
        f"INSERT INTO [{t200}] (server_id, local_type, real_sender_id, create_time, "
        "origin_source, message_content) VALUES (?, 1, ?, ?, 0, ?)",
        (2003, 4, base_ts + 30, "适合老项目直接迁移吗"),
    )
    m0.commit()
    m0.close()

    ws_on = tmp_path / "ws_win_on"
    assert (
        main(
            [
                "topic",
                "extract",
                "--source",
                "siwx",
                "--siwx-dir",
                str(root),
                "--slug",
                "win-on",
                "--name",
                "Window On",
                "--include-sources",
                "group_chat",
                "--keyword",
                "re:框架.{0,20}迁移",
                "--keyword",
                "零命中占位词",
                "--out",
                str(ws_on),
            ]
        )
        == 0
    )
    capsys.readouterr()
    m_on = json.loads((ws_on / "manifest.json").read_text(encoding="utf-8"))
    assert m_on["matched_events"] == 2
    assert m_on["window_matched_events"] == 2
    assert m_on["keyword_hits"]["re:框架.{0,20}迁移"] == 2
    assert m_on["keyword_hits"]["零命中占位词"] == 0

    ws_off = tmp_path / "ws_win_off"
    assert (
        main(
            [
                "topic",
                "extract",
                "--source",
                "siwx",
                "--siwx-dir",
                str(root),
                "--slug",
                "win-off",
                "--name",
                "Window Off",
                "--include-sources",
                "group_chat",
                "--keyword",
                "re:框架.{0,20}迁移",
                "--match-window-events",
                "1",
                "--out",
                str(ws_off),
            ]
        )
        == 0
    )
    capsys.readouterr()
    m_off = json.loads((ws_off / "manifest.json").read_text(encoding="utf-8"))
    assert m_off["matched_events"] == 0
    assert m_off["window_matched_events"] == 0
