"""Read-only SIWX (Stories in WX) SQLite adapter for multi-source person extraction.

Consumes decrypted WeChat 4.x databases (contact.db, message_*.db, sns.db) strictly in
SQLite read-only mode, unifying multi-group chats, direct chats, and Moments into Events.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, tzinfo
from pathlib import Path

from auto_distill.adapters.siwx_parsers import parse_sns_timeline, sns_id_to_seconds
from auto_distill.adapters.siwx_reader import read_chat_events
from auto_distill.adapters.siwx_store import (
    PersonCandidate,
    build_shard_index,
    connect_ro,
    find_people,
    load_contacts,
    msg_table,
    resolve_account_dir,
    resolve_self_ids,
)
from auto_distill.models import Event, SourceType, normalize_timestamp

logger = logging.getLogger(__name__)

__all__ = ["PersonCandidate", "SIWXAdapter", "find_people", "resolve_account_dir"]


class SIWXAdapter:
    """Read-only adapter extracting group chats, direct chats, and Moments from SIWX."""

    def __init__(
        self,
        siwx_path: Path,
        target_wxid: str,
        include_sources: set[SourceType] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        include_channels: list[str] | None = None,
        exclude_channels: list[str] | None = None,
        min_target_msgs: int = 1,
        tz: tzinfo | None = None,
    ) -> None:
        """Configure a read-only SIWX extraction run for target_wxid."""
        self.siwx_path = siwx_path
        self.target_wxid = target_wxid.strip()
        self.include_sources: set[SourceType] = (
            set(include_sources)
            if include_sources is not None
            else {"group_chat", "direct_chat", "moments"}
        )
        self.since = normalize_timestamp(since) if since is not None else None
        self.until = normalize_timestamp(until) if until is not None else None
        self.include_channels = [c.lower() for c in (include_channels or []) if c.strip()]
        self.exclude_channels = [c.lower() for c in (exclude_channels or []) if c.strip()]
        self.min_target_msgs = max(0, min_target_msgs)
        self.tz = tz or datetime.now().astimezone().tzinfo

    def _channel_allowed(self, channel_id: str, channel_name: str) -> bool:
        """Apply include_channels and exclude_channels substring filters."""
        cid_l = channel_id.lower()
        cname_l = channel_name.lower()
        if self.include_channels and not any(
            pat in cid_l or pat in cname_l for pat in self.include_channels
        ):
            return False
        if any(pat in cid_l or pat in cname_l for pat in self.exclude_channels):
            return False
        return True

    def _discover_group_chats(
        self,
        acc_dir: Path,
        target_ids: frozenset[str],
        shard_idx: dict[str, list[Path]],
    ) -> list[str]:
        """Discover all @chatroom IDs where target is a member or has spoken."""
        rooms: set[str] = set()
        contact_db = acc_dir / "contact" / "contact.db"
        all_chatrooms: list[str] = []
        if contact_db.is_file():
            conn = connect_ro(contact_db)
            try:
                marks = ",".join("?" for _ in target_ids)
                sql = (
                    "SELECT DISTINCT cr.username FROM chatroom_member cm "
                    "JOIN chat_room cr ON cm.room_id = cr.id "
                    "JOIN name2id n ON cm.member_id = n.rowid "
                    f"WHERE n.username IN ({marks})"
                )
                for (room_un,) in conn.execute(sql, tuple(target_ids)):
                    if room_un:
                        rooms.add(room_un)
                all_chatrooms = [
                    r[0]
                    for r in conn.execute(
                        "SELECT username FROM chat_room WHERE username LIKE '%@chatroom'"
                    )
                    if r[0]
                ]
            except sqlite3.Error as exc:
                logger.warning("[SIWX] chat_room discovery degraded: %s", exc)
            finally:
                conn.close()

        # Also check remaining chatrooms whose shards carry target_ids in Name2Id in case
        # contact.db membership lags historical group messages.
        remaining = [r for r in all_chatrooms if r not in rooms]
        if remaining:
            shard_target_rowids: dict[Path, list[int]] = {}
            for room_un in remaining:
                for db in shard_idx.get(msg_table(room_un), []):
                    if db in shard_target_rowids:
                        continue
                    conn = connect_ro(db)
                    try:
                        marks = ",".join("?" for _ in target_ids)
                        rids = [
                            int(row[0])
                            for row in conn.execute(
                                f"SELECT rowid FROM Name2Id WHERE user_name IN ({marks})",
                                tuple(target_ids),
                            )
                        ]
                        shard_target_rowids[db] = rids
                    except sqlite3.Error:
                        shard_target_rowids[db] = []
                    finally:
                        conn.close()

            for room_un in remaining:
                tbl = msg_table(room_un)
                for db in shard_idx.get(tbl, []):
                    rids = shard_target_rowids.get(db, [])
                    if not rids:
                        continue
                    conn = connect_ro(db)
                    try:
                        marks = ",".join("?" for _ in rids)
                        hit = conn.execute(
                            f"SELECT 1 FROM [{tbl}] WHERE real_sender_id IN ({marks}) LIMIT 1",
                            tuple(rids),
                        ).fetchone()
                        if hit is not None:
                            rooms.add(room_un)
                            break
                    except sqlite3.Error:
                        continue
                    finally:
                        conn.close()

        return sorted(rooms)

    def _read_moments_events(
        self,
        acc_dir: Path,
        target_ids: frozenset[str],
        display_name: str,
    ) -> list[Event]:
        """Read and normalize Moments posts for target_ids from sns.db."""
        sns_db = acc_dir / "sns" / "sns.db"
        if not sns_db.is_file():
            return []

        since_sec = int(self.since.timestamp()) if self.since is not None else None
        until_sec = int(self.until.timestamp()) if self.until is not None else None
        marks = ",".join("?" for _ in target_ids)
        events: list[Event] = []

        conn = connect_ro(sns_db)
        try:
            sql = (
                "SELECT tid, user_name, content FROM SnsTimeLine "
                f"WHERE user_name IN ({marks}) ORDER BY tid ASC"
            )
            for tid, user_name, xml_content in conn.execute(sql, tuple(target_ids)):
                parsed = parse_sns_timeline(xml_content, target_wxid=user_name)
                if parsed is None:
                    continue
                ts_sec = int(parsed["create_time"] or sns_id_to_seconds(int(tid)))
                if since_sec is not None and ts_sec < since_sec:
                    continue
                if until_sec is not None and ts_sec > until_sec:
                    continue
                meta = {
                    k: v
                    for k, v in (
                        ("location", parsed.get("location")),
                        ("card", parsed.get("card")),
                        ("media_count", parsed.get("media_count")),
                    )
                    if v
                }
                events.append(
                    Event(
                        event_id=f"SNS#{int(tid) & 0xFFFFFFFFFFFFFFFF:016x}",
                        source_type="moments",
                        channel_id=f"moments_{self.target_wxid}",
                        channel_name=f"{display_name}的朋友圈",
                        timestamp=datetime.fromtimestamp(ts_sec, tz=self.tz),
                        sender_id=user_name or self.target_wxid,
                        sender_name=display_name,
                        is_target=True,
                        content=parsed["rendered_content"],
                        metadata=meta,
                    )
                )
        finally:
            conn.close()
        return events

    def load_events(self) -> list[Event]:
        """Load normalized Events from enabled SIWX sources for target_wxid."""
        t0 = time.perf_counter()
        acc_dir = resolve_account_dir(self.siwx_path)
        contacts = load_contacts(acc_dir / "contact" / "contact.db")
        owner_base, self_ids = resolve_self_ids(acc_dir)
        shard_idx = build_shard_index(acc_dir / "message")

        target_ids = self_ids if self.target_wxid in self_ids else frozenset({self.target_wxid})
        display_name = contacts.get(self.target_wxid, {}).get("display_name") or self.target_wxid
        all_events: list[Event] = []
        counts_by_source: dict[str, int] = defaultdict(int)
        scanned_groups = 0
        included_groups = 0

        if "direct_chat" in self.include_sources and self.target_wxid not in self_ids:
            dm_shards = shard_idx.get(msg_table(self.target_wxid), [])
            if dm_shards and self._channel_allowed(self.target_wxid, display_name):
                dm_events = read_chat_events(
                    chat_id=self.target_wxid,
                    source_type="direct_chat",
                    channel_name=f"私聊-{display_name}",
                    shards=dm_shards,
                    contacts=contacts,
                    owner_base=owner_base,
                    self_ids=self_ids,
                    target_ids=target_ids,
                    since=self.since,
                    until=self.until,
                    tz=self.tz,
                )
                all_events.extend(dm_events)
                counts_by_source["direct_chat"] += len(dm_events)

        if "group_chat" in self.include_sources:
            group_ids = self._discover_group_chats(acc_dir, target_ids, shard_idx)
            scanned_groups = len(group_ids)
            for gid in group_ids:
                gname = contacts.get(gid, {}).get("display_name") or gid
                if not self._channel_allowed(gid, gname):
                    continue
                g_shards = shard_idx.get(msg_table(gid), [])
                if not g_shards:
                    continue
                g_events = read_chat_events(
                    chat_id=gid,
                    source_type="group_chat",
                    channel_name=gname,
                    shards=g_shards,
                    contacts=contacts,
                    owner_base=owner_base,
                    self_ids=self_ids,
                    target_ids=target_ids,
                    since=self.since,
                    until=self.until,
                    tz=self.tz,
                )
                if sum(1 for ev in g_events if ev.is_target) < self.min_target_msgs:
                    continue
                included_groups += 1
                all_events.extend(g_events)
                counts_by_source["group_chat"] += len(g_events)

        if "moments" in self.include_sources:
            sns_events = self._read_moments_events(acc_dir, target_ids, display_name)
            all_events.extend(sns_events)
            counts_by_source["moments"] += len(sns_events)

        all_events.sort(key=lambda ev: (ev.timestamp, ev.event_id))
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "[SIWX] Loaded %d events from %s (groups=%d/%d, dm=%d, moments=%d) in %.1f ms",
            len(all_events),
            acc_dir.name,
            included_groups,
            scanned_groups,
            counts_by_source["direct_chat"],
            counts_by_source["moments"],
            elapsed_ms,
        )
        return all_events
