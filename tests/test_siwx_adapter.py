"""Integration tests for SIWXAdapter, person discovery, and SIWX CLI workflow.

Builds an isolated synthetic SIWX account directory matching real WeChat 4.x SQLite DDL
(contact.db, multi-shard message_*.db with zstd blobs, and sns.db) and verifies the full
people -> extract --source siwx -> query -> validate -> build pipeline.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import zstandard as zstd

from auto_distill.adapters.siwx import SIWXAdapter, find_people, resolve_account_dir
from auto_distill.cli import main


def _tbl_name(chat_id: str) -> str:
    """Compute WeChat Msg_<md5> table name."""
    return "Msg_" + hashlib.md5(chat_id.encode("utf-8")).hexdigest()


def _create_synthetic_siwx_root(tmp_path: Path) -> Path:
    """Create a realistic synthetic SIWX output directory with WeChat 4.x DDL."""
    root = tmp_path / "siwx_output"
    acc = root / "wxid_owner_01_a1b2"
    (acc / "contact").mkdir(parents=True)
    (acc / "session").mkdir(parents=True)
    (acc / "message").mkdir(parents=True)
    (acc / "sns").mkdir(parents=True)

    # 1. contact.db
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

    contacts = [
        (1, "wxid_owner_01", 1, "owner", "", 0, 0, 0, "", "", "", "Owner"),
        (2, "wxid_target_01", 1, "chenmo", "", 0, 0, 0, "陈默", "", "", "Mo"),
        (3, "wxid_peer_01", 1, "lin", "", 0, 0, 0, "", "", "", "小林"),
        (4, "111@chatroom", 2, "", "", 0, 0, 0, "", "", "", "AI 工程群"),
        (5, "222@chatroom", 2, "", "", 0, 0, 0, "", "", "", "骑行咖啡群"),
        (6, "333@chatroom", 2, "", "", 0, 0, 0, "", "", "", "全员通知群"),
        (7, "gh_news01", 3, "", "", 0, 0, 0, "", "", "", "技术早报"),
    ]
    for row in contacts:
        c_conn.execute(
            "INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        c_conn.execute("INSERT INTO name2id VALUES (?)", (row[1],))

    c_conn.execute("INSERT INTO chat_room VALUES (10, '111@chatroom', 'wxid_owner_01', NULL)")
    c_conn.execute("INSERT INTO chat_room VALUES (11, '222@chatroom', 'wxid_owner_01', NULL)")
    c_conn.execute("INSERT INTO chat_room VALUES (12, '333@chatroom', 'wxid_owner_01', NULL)")
    for room_id, member_id in [(10, 1), (10, 2), (10, 3), (11, 1), (11, 2), (12, 1), (12, 2)]:
        c_conn.execute("INSERT INTO chatroom_member VALUES (?, ?)", (room_id, member_id))
    c_conn.commit()
    c_conn.close()

    # 2. message_0.db and message_1.db shards
    msg_ddl = (
        "CREATE TABLE [{tbl}]("
        "local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, "
        "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, "
        "upload_status INTEGER, download_status INTEGER, server_seq INTEGER, "
        "origin_source INTEGER, source TEXT, message_content TEXT, "
        "compress_content TEXT, packed_info_data BLOB)"
    )

    tz_cn = timezone(timedelta(hours=8))
    base_ts = int(datetime(2026, 4, 10, 9, 0, 0, tzinfo=tz_cn).timestamp())
    compressor = zstd.ZstdCompressor()

    def _ins(conn: sqlite3.Connection, tbl: str, args: tuple) -> None:
        conn.execute(
            f"INSERT INTO [{tbl}] (server_id, local_type, real_sender_id, create_time, "
            "origin_source, message_content) VALUES (?, ?, ?, ?, ?, ?)",
            args,
        )

    # Shard 0: Group 111@chatroom + Group 333@chatroom (target never spoke in 333)
    m0 = sqlite3.connect(acc / "message" / "message_0.db")
    m0.execute("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
    for un in ("wxid_owner_01", "wxid_target_01", "wxid_peer_01"):
        m0.execute("INSERT INTO Name2Id VALUES (?, 0)", (un,))

    t111 = _tbl_name("111@chatroom")
    m0.execute(msg_ddl.format(tbl=t111))
    # Row 1: peer asks question (real_sender_id=3 -> wxid_peer_01)
    _ins(m0, t111, (5001, 1, 3, base_ts, 0, "大家对小样本做 LoRA 微调怎么看？"))
    # Row 2: target replies with zstd-compressed quote referencing svrid=5001, 45 min later!
    quote_xml = (
        "wxid_target_01:\n"
        "<msg><appmsg><title>别一上来就微调，先做结构化档案和确定性切片。</title>"
        '<refermsg type="1"><svrid>5001</svrid><displayname>小林</displayname>'
        "<content>大家对小样本做 LoRA 微调怎么看？</content></refermsg></appmsg></msg>"
    )
    _ins(
        m0,
        t111,
        (5002, 244813135921, 2, base_ts + 2700, 0, compressor.compress(quote_xml.encode("utf-8"))),
    )
    # Row 3: sticker filler from peer (should be filtered by filter_noise)
    _ins(m0, t111, (5003, 47, 3, base_ts + 2760, 0, "<msg><emoji /></msg>"))

    t333 = _tbl_name("333@chatroom")
    m0.execute(msg_ddl.format(tbl=t333))
    _ins(m0, t333, (6001, 1, 1, base_ts + 3600, 1, "本周五放假通知"))
    m0.commit()
    m0.close()

    # Shard 1: Group 222@chatroom + Direct chat with wxid_target_01
    m1 = sqlite3.connect(acc / "message" / "message_1.db")
    m1.execute("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
    for un in ("wxid_owner_01", "wxid_target_01"):
        m1.execute("INSERT INTO Name2Id VALUES (?, 0)", (un,))

    t222 = _tbl_name("222@chatroom")
    m1.execute(msg_ddl.format(tbl=t222))
    _ins(
        m1,
        t222,
        (
            7001,
            1,
            2,
            base_ts + 86400,
            0,
            "京都鸭川那家 Weekenders Coffee 浅烘很稳，别去网红店排队。",
        ),
    )

    tdm = _tbl_name("wxid_target_01")
    m1.execute(msg_ddl.format(tbl=tdm))
    # Owner message (origin_source=1)
    _ins(m1, tdm, (8001, 1, 0, base_ts + 172800, 1, "最近工作节奏怎么样？"))
    # Target reply (origin_source=0)
    _ins(
        m1,
        tdm,
        (
            8002,
            1,
            0,
            base_ts + 172920,
            0,
            "私下说实话挺消耗人的，我对画期权大饼的项目已经完全免疫了。",
        ),
    )
    m1.commit()
    m1.close()

    # 3. sns.db with negative int64 tid
    s_conn = sqlite3.connect(acc / "sns" / "sns.db")
    s_conn.execute(
        "CREATE TABLE SnsTimeLine("
        "tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT, pack_info_buf TEXT)"
    )
    sns_ts = base_ts + 259200
    signed_tid = ((sns_ts * 1000) << 23) - (1 << 64)
    sns_xml = (
        "<Root><TimelineObject>"
        "<username>wxid_target_01</username>"
        f"<createTime>{sns_ts}</createTime>"
        "<contentDesc>从杭州搬到上海整一年，继续死磕确定性工程。</contentDesc>"
        '<location poiName="上海徐汇" latitude="31.18" longitude="121.43" />'
        "</TimelineObject></Root>"
    )
    s_conn.execute(
        "INSERT INTO SnsTimeLine VALUES (?, ?, ?, NULL)",
        (signed_tid, "wxid_target_01", sns_xml),
    )
    s_conn.commit()
    s_conn.close()

    return root


def test_find_people_and_siwx_adapter_filtering(tmp_path: Path) -> None:
    """Verify person discovery, multi-source loading, quote linking, and filters."""
    root = _create_synthetic_siwx_root(tmp_path)
    acc = resolve_account_dir(root)
    assert acc.name == "wxid_owner_01_a1b2"

    people = find_people(root)
    by_id = {p.wxid: p for p in people}
    assert "gh_news01" not in by_id
    assert "111@chatroom" not in by_id

    target = by_id["wxid_target_01"]
    assert target.display_name == "陈默"
    assert target.shared_group_count == 3
    assert target.has_direct_chat is True
    assert target.moments_count == 1
    assert target.is_self is False
    assert by_id["wxid_owner_01"].is_self is True

    # Full multi-source extraction (333@chatroom excluded because target never spoke there)
    events = SIWXAdapter(root, "wxid_target_01").load_events()
    channels = {ev.channel_id for ev in events}
    assert "333@chatroom" not in channels
    assert {"111@chatroom", "222@chatroom", "wxid_target_01", "moments_wxid_target_01"} == channels

    # Quote linking via <refermsg><svrid>
    quote_ev = next(ev for ev in events if "别一上来就微调" in ev.content)
    parent_ev = next(ev for ev in events if "LoRA 微调" in ev.content)
    assert quote_ev.is_target is True
    assert parent_ev.is_target is False
    assert quote_ev.reply_to_id == parent_ev.event_id

    # Direct chat attribution
    dm_events = [ev for ev in events if ev.source_type == "direct_chat"]
    assert len(dm_events) == 2
    assert dm_events[0].is_target is False
    assert dm_events[0].sender_name == "Owner"
    assert dm_events[1].is_target is True
    assert dm_events[1].sender_name == "陈默"

    # Channel & source filters
    filtered_events = SIWXAdapter(
        root,
        "wxid_target_01",
        include_sources={"group_chat"},
        exclude_channels=["骑行"],
    ).load_events()
    assert {ev.channel_id for ev in filtered_events} == {"111@chatroom"}


def test_siwx_cli_end_to_end_pipeline(tmp_path: Path, capsys) -> None:
    """Run people -> extract --source siwx -> query -> validate -> build against SQLite."""
    root = _create_synthetic_siwx_root(tmp_path)
    ws_dir = tmp_path / "ws"
    out_dir = tmp_path / "out"

    assert main(["people", "--siwx-dir", str(root), "--query", "陈默", "--json"]) == 0
    people_out = json.loads(capsys.readouterr().out)
    assert len(people_out["candidates"]) == 1
    assert people_out["candidates"][0]["wxid"] == "wxid_target_01"

    assert (
        main(
            [
                "extract",
                "--source",
                "siwx",
                "--siwx-dir",
                str(root),
                "--wxid",
                "wxid_target_01",
                "--slug",
                "chen-mo",
                "--out",
                str(ws_dir),
                "--focus",
                "AI 工程实践",
            ]
        )
        == 0
    )
    capsys.readouterr()

    manifest = json.loads((ws_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["person_name"] == "陈默"
    assert manifest["total_events"] == 7  # 3 (111) + 1 (222) + 2 (DM) + 1 (SNS)
    assert manifest["sliced_events"] == 6  # sticker filtered out
    assert manifest["target_events"] == 4

    assert main(["query", "--workspace", str(ws_dir), "--keyword", "Weekenders", "--json"]) == 0
    q_res = json.loads(capsys.readouterr().out)
    assert len(q_res) == 1
    coffee_id = q_res[0]["event"]["event_id"]

    assert main(["query", "--workspace", str(ws_dir), "--source-type", "moments", "--json"]) == 0
    sns_id = json.loads(capsys.readouterr().out)[0]["event"]["event_id"]

    assert (
        main(
            [
                "query",
                "--workspace",
                str(ws_dir),
                "--source-type",
                "direct_chat",
                "--target-only",
                "--json",
            ]
        )
        == 0
    )
    dm_id = json.loads(capsys.readouterr().out)[0]["event"]["event_id"]

    assert main(["query", "--workspace", str(ws_dir), "--keyword", "别一上来就微调", "--json"]) == 0
    ai_id = json.loads(capsys.readouterr().out)[0]["event"]["event_id"]

    ir_payload = {
        "slug": "chen-mo",
        "display_name": "陈默",
        "aliases": ["Mo"],
        "snapshot_date": "2026-06-15",
        "one_line_summary": "从杭州迁至上海的工程向开发者，强调先切片再落工程。",
        "focus_topics": ["AI 工程实践"],
        "biography": [
            {
                "period": "2025–2026",
                "category": "location",
                "statement": "从杭州搬到上海工作生活。",
                "evidence_level": "verbatim",
                "evidence_ids": [sns_id],
            }
        ],
        "experiences": [
            {
                "category": "place",
                "item": "京都 Weekenders Coffee",
                "verdict": "浅烘稳定，不建议去网红店排队。",
                "evidence_level": "verbatim",
                "evidence_ids": [coffee_id],
            }
        ],
        "values": [
            {
                "domain": "工程方案取舍",
                "pattern": "先做确定性切片和结构化档案，反对小样本盲目微调。",
                "decision_samples": [
                    {
                        "statement": "群内明确反对小样本微调。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [ai_id],
                    }
                ],
                "anti_patterns": ["用期权大饼替代回报"],
            }
        ],
        "voice": {
            "tone_summary": "直接切中要害。",
            "sample_quotes": [
                {
                    "statement": "反对小样本微调。",
                    "evidence_level": "verbatim",
                    "evidence_ids": [ai_id],
                }
            ],
        },
        "conflicts": [
            {
                "topic": "公开输出 vs 私下疲惫",
                "side_a": "群内和朋友圈积极输出确定性工程观点。",
                "side_a_evidence_ids": [ai_id, sns_id],
                "side_b": "私聊坦承很消耗人，排斥画大饼项目。",
                "side_b_evidence_ids": [dm_id],
                "nature": "cross_context",
            }
        ],
        "focus_sections": [
            {
                "topic": "AI 工程实践",
                "findings": [
                    {
                        "statement": "反对小样本直接微调。",
                        "evidence_level": "verbatim",
                        "evidence_ids": [ai_id],
                    }
                ],
            }
        ],
        "boundaries": {"uncovered_domains": ["家庭生活"]},
    }
    ir_path = tmp_path / "ir.json"
    ir_path.write_text(json.dumps(ir_payload, ensure_ascii=False), encoding="utf-8")

    assert main(["validate", "--workspace", str(ws_dir), "--ir", str(ir_path)]) == 0
    assert (
        main(
            [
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

    report_text = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "Weekenders Coffee" in report_text
    assert "从杭州搬到上海整一年" in report_text
    assert (out_dir / "skill" / "chen-mo" / "SKILL.md").exists()
