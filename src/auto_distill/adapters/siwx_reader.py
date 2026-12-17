"""Shared read-only SQLite chat session reader for SIWX adapters.

Reads and normalizes multi-shard Msg_<md5> tables into Event streams with WCDB zstd
decompression, sender resolution, and <refermsg><svrid> quote linking.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from auto_distill.adapters.siwx_parsers import (
    decode_wcdb_content,
    format_wechat_message,
    strip_sender_prefix,
)
from auto_distill.adapters.siwx_store import connect_ro, msg_table, shard_tag
from auto_distill.models import Event, SourceType

logger = logging.getLogger(__name__)


def read_chat_events(
    chat_id: str,
    source_type: SourceType,
    channel_name: str,
    shards: list[Path],
    contacts: dict[str, dict[str, str]],
    owner_base: str,
    self_ids: frozenset[str],
    target_ids: frozenset[str] = frozenset(),
    since: datetime | None = None,
    until: datetime | None = None,
    tz: tzinfo | None = None,
) -> list[Event]:
    """Read and normalize all messages for one chat session across its shards."""
    is_group = source_type == "group_chat"
    prefix = f"G{hashlib.md5(chat_id.encode('utf-8')).hexdigest()[:4]}" if is_group else "DM"
    tbl = msg_table(chat_id)
    since_sec = int(since.timestamp()) if since is not None else None
    until_sec = int(until.timestamp()) if until is not None else None

    clauses: list[str] = []
    params: list[Any] = []
    if since_sec is not None:
        clauses.append("create_time >= ?")
        params.append(since_sec)
    if until_sec is not None:
        clauses.append("create_time <= ?")
        params.append(until_sec)
    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    raw_rows: list[tuple[str, int, int, int, int, int, int, Any, dict[int, str]]] = []
    for db in shards:
        stag = shard_tag(db)
        conn = connect_ro(db)
        try:
            smap = {
                int(rid): un
                for rid, un in conn.execute("SELECT rowid, user_name FROM Name2Id")
                if un
            }
            sql = (
                "SELECT local_id, server_id, local_type, create_time, origin_source, "
                "real_sender_id, COALESCE(message_content, compress_content) "
                f"FROM [{tbl}]{where_sql}"
            )
            for row in conn.execute(sql, tuple(params)):
                raw_rows.append((stag, *row, smap))
        except sqlite3.Error as exc:
            logger.warning("[SIWX] Failed reading table %s in %s: %s", tbl, db.name, exc)
        finally:
            conn.close()

    raw_rows.sort(key=lambda r: (int(r[4] or 0), r[0], int(r[1] or 0)))
    seen_srv: set[int] = set()
    svrid_to_eid: dict[int, str] = {}
    pending_quotes: list[tuple[int, int | None, dict[str, Any] | None]] = []
    events: list[Event] = []
    local_tz = tz or datetime.now().astimezone().tzinfo

    for stag, local_id, server_id, ltype, ts_sec, origin, rsid, content, smap in raw_rows:
        srv = int(server_id or 0)
        if srv > 0:
            if srv in seen_srv:
                continue
            seen_srv.add(srv)

        decoded = decode_wcdb_content(content)
        sender_wxid, body_text = strip_sender_prefix(decoded)
        if not sender_wxid and rsid:
            sender_wxid = smap.get(int(rsid), "")
        if not is_group:
            if not sender_wxid:
                sender_wxid = owner_base if origin == 1 else chat_id
        elif not sender_wxid and origin == 1:
            sender_wxid = owner_base

        if (
            sender_wxid in self_ids
            and sender_wxid != owner_base
            and sender_wxid not in contacts
        ):
            sender_wxid = owner_base

        parsed = format_wechat_message(int(ltype or 0), body_text)
        eid = f"{prefix}#{stag}-{local_id}"
        if srv > 0:
            svrid_to_eid[srv] = eid

        dt = datetime.fromtimestamp(int(ts_sec or 0), tz=local_tz)
        sender_name = contacts.get(sender_wxid, {}).get("display_name") or sender_wxid or "未知"
        meta = dict(parsed.metadata)
        meta["kind"] = parsed.kind
        events.append(
            Event(
                event_id=eid,
                source_type=source_type,
                channel_id=chat_id,
                channel_name=channel_name,
                timestamp=dt,
                sender_id=sender_wxid or "unknown",
                sender_name=sender_name,
                is_target=sender_wxid in target_ids,
                content=parsed.text,
                metadata=meta,
            )
        )
        pending_quotes.append((len(events) - 1, srv, parsed.quote))

    for idx, _srv, quote in pending_quotes:
        if not quote:
            continue
        q_svrid = quote.get("svrid")
        if isinstance(q_svrid, int) and q_svrid in svrid_to_eid:
            events[idx].reply_to_id = svrid_to_eid[q_svrid]
        else:
            q_dn = (quote.get("displayname") or "").strip()
            q_body = (quote.get("content") or "").strip()
            if q_body:
                events[idx].reply_to_excerpt = f"{q_dn}: {q_body}" if q_dn else q_body

    return events
