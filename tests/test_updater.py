"""Tests for watermark-based incremental updates across JSONL and SIWX workspaces."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.cli import main
from auto_distill.models import Event
from auto_distill.updater import run_update
from auto_distill.workspace import load_events_jsonl, run_extract

TZ_UTC8 = timezone(timedelta(hours=8))


def _make_event(
    event_id: str,
    minutes_offset: int,
    *,
    is_target: bool,
    content: str,
    source_type: str = "group_chat",
    channel_id: str = "G1",
    reply_to_id: str | None = None,
) -> Event:
    """Create a synthetic normalized Event at base + minutes_offset."""
    base = datetime(2026, 6, 1, 10, 0, 0, tzinfo=TZ_UTC8)
    sender_id = "wxid_target" if is_target else "wxid_peer"
    sender_name = "陈默" if is_target else "小林"
    return Event(
        event_id=event_id,
        source_type=source_type,  # type: ignore[arg-type]
        channel_id=channel_id,
        channel_name="技术交流群" if source_type == "group_chat" else "私聊-陈默",
        timestamp=base + timedelta(minutes=minutes_offset),
        sender_id=sender_id,
        sender_name=sender_name,
        is_target=is_target,
        content=content,
        reply_to_id=reply_to_id,
    )


def _write_jsonl(path: Path, events: list[Event]) -> None:
    """Write Event models to JSONL."""
    with path.open("w", encoding="utf-8") as handle:
        for ev in events:
            handle.write(ev.model_dump_json() + "\n")


def test_jsonl_incremental_update_preserves_history_and_isolates_deltas(tmp_path: Path) -> None:
    """Incremental update adds new records losslessly, isolates delta chunks, and is idempotent."""
    source_path = tmp_path / "events.jsonl"
    ws_dir = tmp_path / "ws"

    v1_events = [
        _make_event(
            "G1#001", 0, is_target=False, content="最早的一条背景提问，超出 overlap 窗口。"
        ),
        _make_event(
            "G1#002", 10, is_target=True, content="早期的回答：先搭确定性切片管道再评估效果。"
        ),
        _make_event(
            "G1#003", 120, is_target=False, content="午后有人聊起本地测试和线上回放效率。"
        ),
        _make_event(
            "G1#004", 125, is_target=True, content="先写最小复现单测的反馈密度比人工点测高得多。"
        ),
    ]
    _write_jsonl(source_path, v1_events)

    m1 = run_extract(
        adapter=JSONLAdapter(source_path),
        person_slug="chen-mo",
        person_name="陈默",
        workspace_dir=ws_dir,
        window_before=1,
        window_after=1,
    )
    assert m1.total_events == 4
    assert m1.target_events == 2
    base_chunk_before = (ws_dir / "chunks" / "chunk_0001.md").read_text(encoding="utf-8")

    # Append:
    # - G1#005 at exact same timestamp (125m) and is_target=True (1s-granularity collision guard)
    # - G1#006 peer msg after watermark
    # - G1#007 target reply referencing G1#001 (far outside 60m overlap window)
    v2_events = [
        *v1_events,
        _make_event(
            "G1#005", 125, is_target=True, content="补充一句：当天同一秒发出的第二条补充观点。"
        ),
        _make_event(
            "G1#006", 150, is_target=False, content="如果直接线上灰度观察呢，不是也挺方便？"
        ),
        _make_event(
            "G1#007",
            152,
            is_target=True,
            content="回复最开始的工程问题：先看确定性管道，再谈重微调。",
            reply_to_id="G1#001",
        ),
    ]
    _write_jsonl(source_path, v2_events)

    res = run_update(
        workspace_dir=ws_dir,
        adapter=JSONLAdapter(source_path),
        overlap_minutes=60,
        window_before=1,
        window_after=1,
    )
    assert res.up_to_date is False
    assert res.record is not None
    assert res.delta_dir is not None
    assert res.record.added_events == 3
    assert res.record.added_target_events == 2
    assert res.manifest.total_events == 7
    assert res.manifest.target_events == 4
    assert res.manifest.watermark_end == v2_events[-1].timestamp

    # Top-level chunks/ stays untouched.
    assert (ws_dir / "chunks" / "chunk_0001.md").read_text(encoding="utf-8") == base_chunk_before

    # Delta chunk contains new targets + context + far reply parent G1#001, without G1#002 anchor.
    delta_chunk = (res.delta_dir / "chunks" / "chunk_0001.md").read_text(encoding="utf-8")
    assert "[G1#005]" in delta_chunk
    assert "[G1#007]" in delta_chunk
    assert "[G1#001]" in delta_chunk
    assert "[G1#002]" not in delta_chunk

    # Cumulative events.jsonl has all 7 events.
    stored = load_events_jsonl(ws_dir / "events.jsonl")
    assert len(stored) == 7

    # Second identical update is a clean no-op.
    res_noop = run_update(workspace_dir=ws_dir, adapter=JSONLAdapter(source_path))
    assert res_noop.up_to_date is True
    assert res_noop.record is None
    assert len(res_noop.manifest.update_history) == 1


def test_compact_update_skips_pruned_historical_overlap_chatter(tmp_path: Path) -> None:
    """Compact updates must not re-count distant peer chatter pruned before old watermark."""
    source_path = tmp_path / "compact.jsonl"
    ws_dir = tmp_path / "ws_compact"

    v1_events = [
        _make_event(
            "G1#10", 0, is_target=True, content="这是一条足够长的前期目标发言用来触发建档。"
        ),
        _make_event(
            "G1#11", 40, is_target=False, content="这是群友闲聊消息，位于紧凑模式下窗口之外。"
        ),
        _make_event(
            "G1#12", 42, is_target=False, content="又一条路人闲聊，不应被后续增量更新重复统计。"
        ),
        _make_event(
            "G1#13", 90, is_target=True, content="九十分钟后目标发言形成紧凑抽取的水位线边界。"
        ),
    ]
    _write_jsonl(source_path, v1_events)

    m1 = run_extract(
        adapter=JSONLAdapter(source_path),
        person_slug="chen-mo",
        person_name="陈默",
        workspace_dir=ws_dir,
        window_before=0,
        window_after=0,
        min_target_chars=15,
        compact_events=True,
    )
    assert m1.total_events == 4
    stored_v1_ids = {e.event_id for e in load_events_jsonl(ws_dir / "events.jsonl")}
    assert "G1#11" not in stored_v1_ids
    assert "G1#12" not in stored_v1_ids

    # Append 1 new target event after watermark.
    v2_events = [
        *v1_events,
        _make_event("G1#14", 110, is_target=True, content="这是水位线之后新增的一条长观点。"),
    ]
    _write_jsonl(source_path, v2_events)

    res = run_update(
        workspace_dir=ws_dir,
        adapter=JSONLAdapter(source_path),
        overlap_minutes=60,
        window_before=0,
        window_after=0,
        min_target_chars=15,
        compact_events=True,
    )
    assert res.record is not None
    assert res.record.added_events == 1
    assert res.manifest.total_events == 5

    stored_v2_ids = {e.event_id for e in load_events_jsonl(ws_dir / "events.jsonl")}
    assert "G1#14" in stored_v2_ids
    assert "G1#11" not in stored_v2_ids
    assert "G1#12" not in stored_v2_ids


def _tbl(chat_id: str) -> str:
    return "Msg_" + hashlib.md5(chat_id.encode("utf-8")).hexdigest()


def test_siwx_cli_update_auto_resolves_saved_config_and_legacy_fallback(
    tmp_path: Path, capsys
) -> None:
    """SIWX CLI update uses saved extract_config and handles legacy manifests gracefully."""
    siwx_root = tmp_path / "siwx"
    acc = siwx_root / "wxid_owner_01_a1b2"
    (acc / "contact").mkdir(parents=True)
    (acc / "message").mkdir(parents=True)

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
    for row in [
        (1, "wxid_owner_01", 1, "", "", 0, 0, 0, "", "", "", "Owner"),
        (2, "wxid_target_01", 1, "", "", 0, 0, 0, "陈默", "", "", "Mo"),
        (3, "111@chatroom", 2, "", "", 0, 0, 0, "", "", "", "AI 工程群"),
    ]:
        c_conn.execute("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
        c_conn.execute("INSERT INTO name2id VALUES (?)", (row[1],))
    c_conn.execute("INSERT INTO chat_room VALUES (10, '111@chatroom', 'wxid_owner_01', NULL)")
    c_conn.execute("INSERT INTO chatroom_member VALUES (10, 1)")
    c_conn.execute("INSERT INTO chatroom_member VALUES (10, 2)")
    c_conn.commit()
    c_conn.close()

    base_ts = int(datetime(2026, 5, 1, 10, 0, 0, tzinfo=TZ_UTC8).timestamp())
    msg_db = acc / "message" / "message_0.db"
    m0 = sqlite3.connect(msg_db)
    m0.execute("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
    m0.execute("INSERT INTO Name2Id VALUES ('wxid_owner_01', 0)")
    m0.execute("INSERT INTO Name2Id VALUES ('wxid_target_01', 0)")
    tbl = _tbl("111@chatroom")
    m0.execute(
        f"CREATE TABLE [{tbl}]("
        "local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, "
        "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, "
        "upload_status INTEGER, download_status INTEGER, server_seq INTEGER, "
        "origin_source INTEGER, source TEXT, message_content TEXT, "
        "compress_content TEXT, packed_info_data BLOB)"
    )
    m0.execute(
        f"INSERT INTO [{tbl}] (server_id, local_type, real_sender_id, create_time, "
        "origin_source, message_content) VALUES (?, 1, 2, ?, 0, ?)",
        (101, base_ts, "第一条历史观点：先把底座打牢。"),
    )
    m0.commit()
    m0.close()

    ws_dir = tmp_path / "ws_siwx"
    assert (
        main(
            [
                "extract",
                "--source",
                "siwx",
                "--siwx-dir",
                str(siwx_root),
                "--wxid",
                "wxid_target_01",
                "--slug",
                "chen-mo",
                "--include-sources",
                "group_chat",
                "--out",
                str(ws_dir),
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Append a new message row into SIWX SQLite after initial watermark.
    m0 = sqlite3.connect(msg_db)
    m0.execute(
        f"INSERT INTO [{tbl}] (server_id, local_type, real_sender_id, create_time, "
        "origin_source, message_content) VALUES (?, 1, 2, ?, 0, ?)",
        (102, base_ts + 7200, "增量补充观点：增量更新必须保护旧证据链不断。"),
    )
    m0.commit()
    m0.close()

    # Update WITHOUT passing --source / --siwx-dir / --wxid.
    assert main(["update", "--workspace", str(ws_dir), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["up_to_date"] is False
    assert payload["record"]["added_events"] == 1
    assert payload["record"]["added_target_events"] == 1
    assert payload["manifest"]["total_events"] == 2

    # Legacy manifest fallback (strip extract_config).
    manifest_raw = json.loads((ws_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest_raw["extract_config"] = None
    (ws_dir / "manifest.json").write_text(json.dumps(manifest_raw), encoding="utf-8")

    # Missing --source fails cleanly with exit code 2.
    assert main(["update", "--workspace", str(ws_dir)]) == 2
    capsys.readouterr()

    # Explicit --source siwx --siwx-dir succeeds using canonical_ids fallback for wxid.
    assert (
        main(
            [
                "update",
                "--workspace",
                str(ws_dir),
                "--source",
                "siwx",
                "--siwx-dir",
                str(siwx_root),
            ]
        )
        == 0
    )
    assert "already up to date" in capsys.readouterr().out
