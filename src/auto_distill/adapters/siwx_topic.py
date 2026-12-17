"""Read-only SIWX Topic Adapter for cross-group, direct-chat, and Moments keyword recall.

Scans specified or all SIWX channels within a date window, keeps channels matching the
topic seed keywords with broad conversational buffers, and emits normalized Event records.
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
    build_shard_index,
    connect_ro,
    load_contacts,
    msg_table,
    resolve_account_dir,
    resolve_self_ids,
)
from auto_distill.models import Event, SourceType, normalize_timestamp
from auto_distill.topic_slicer import mark_topic_matches, slice_topic_threads

logger = logging.getLogger(__name__)


class SIWXTopicAdapter:
    """Read-only SIWX adapter extracting topic-relevant discussions across speakers."""

    def __init__(
        self,
        siwx_path: Path,
        keywords: list[str],
        include_sources: set[SourceType] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        include_channels: list[str] | None = None,
        exclude_channels: list[str] | None = None,
        buffer_before: int = 15,
        buffer_after: int = 20,
        buffer_gap_minutes: int = 120,
        match_window_events: int = 3,
        match_window_minutes: int = 3,
        tz: tzinfo | None = None,
    ) -> None:
        """Configure a multi-channel topic scan against a decrypted SIWX directory."""
        self.siwx_path = siwx_path
        self.keywords = [k.strip() for k in keywords if k.strip()]
        self.include_sources: set[SourceType] = (
            set(include_sources) if include_sources is not None else {"group_chat", "moments"}
        )
        self.since = normalize_timestamp(since) if since is not None else None
        self.until = normalize_timestamp(until) if until is not None else None
        self.include_channels = [c.lower() for c in (include_channels or []) if c.strip()]
        self.exclude_channels = [c.lower() for c in (exclude_channels or []) if c.strip()]
        self.buffer_before = buffer_before
        self.buffer_after = buffer_after
        self.buffer_gap_minutes = buffer_gap_minutes
        self.match_window_events = match_window_events
        self.match_window_minutes = match_window_minutes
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

    def _list_chat_ids(
        self,
        acc_dir: Path,
        shard_idx: dict[str, list[Path]],
        contacts: dict[str, dict[str, str]],
    ) -> tuple[list[str], list[str]]:
        """Discover all @chatroom and direct-chat session IDs available in message shards."""
        chatrooms: set[str] = {un for un in contacts if un.endswith("@chatroom")}
        directs: set[str] = {
            un
            for un in contacts
            if not un.endswith("@chatroom") and not un.startswith("gh_")
        }

        contact_db = acc_dir / "contact" / "contact.db"
        if contact_db.is_file():
            conn = connect_ro(contact_db)
            try:
                for (un,) in conn.execute(
                    "SELECT username FROM chat_room WHERE username LIKE '%@chatroom'"
                ):
                    if un:
                        chatrooms.add(un)
            except sqlite3.Error:
                pass
            finally:
                conn.close()

        # Also inspect session.db so unnamed or non-contact sessions are discoverable.
        session_db = acc_dir / "session" / "session.db"
        if session_db.is_file():
            conn = connect_ro(session_db)
            try:
                for (un,) in conn.execute("SELECT username FROM SessionTable"):
                    if not un or un.startswith("gh_"):
                        continue
                    if un.endswith("@chatroom"):
                        chatrooms.add(un)
                    else:
                        directs.add(un)
            except sqlite3.Error:
                pass
            finally:
                conn.close()

        valid_groups = sorted(gid for gid in chatrooms if msg_table(gid) in shard_idx)
        valid_directs = sorted(did for did in directs if msg_table(did) in shard_idx)
        return valid_groups, valid_directs

    def _scan_moments(
        self,
        acc_dir: Path,
        contacts: dict[str, dict[str, str]],
    ) -> list[Event]:
        """Scan SnsTimeLine and retain Moments posts matching seed keywords."""
        sns_db = acc_dir / "sns" / "sns.db"
        if not sns_db.is_file():
            return []

        since_sec = int(self.since.timestamp()) if self.since is not None else None
        until_sec = int(self.until.timestamp()) if self.until is not None else None
        candidates: list[Event] = []

        conn = connect_ro(sns_db)
        try:
            for tid, user_name, xml_content in conn.execute(
                "SELECT tid, user_name, content FROM SnsTimeLine ORDER BY tid ASC"
            ):
                parsed = parse_sns_timeline(xml_content, target_wxid=user_name)
                if parsed is None:
                    continue
                ts_sec = int(parsed["create_time"] or sns_id_to_seconds(int(tid)))
                if since_sec is not None and ts_sec < since_sec:
                    continue
                if until_sec is not None and ts_sec > until_sec:
                    continue
                author = user_name or "unknown"
                display_name = contacts.get(author, {}).get("display_name") or author
                if not self._channel_allowed(f"moments_{author}", f"{display_name}的朋友圈"):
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
                candidates.append(
                    Event(
                        event_id=f"SNS#{int(tid) & 0xFFFFFFFFFFFFFFFF:016x}",
                        source_type="moments",
                        channel_id=f"moments_{author}",
                        channel_name=f"{display_name}的朋友圈",
                        timestamp=datetime.fromtimestamp(ts_sec, tz=self.tz),
                        sender_id=author,
                        sender_name=display_name,
                        is_target=True,
                        content=parsed["rendered_content"],
                        metadata=meta,
                    )
                )
        finally:
            conn.close()

        marked = mark_topic_matches(candidates, self.keywords)
        return [ev for ev in marked if ev.metadata.get("topic_match")]

    def load_events(self) -> list[Event]:
        """Load topic-relevant Events and broad context buffers across enabled SIWX sources."""
        t0 = time.perf_counter()
        acc_dir = resolve_account_dir(self.siwx_path)
        contacts = load_contacts(acc_dir / "contact" / "contact.db")
        owner_base, self_ids = resolve_self_ids(acc_dir)
        shard_idx = build_shard_index(acc_dir / "message")
        group_ids, direct_ids = self._list_chat_ids(acc_dir, shard_idx, contacts)

        sessions_to_scan: list[tuple[str, SourceType, str]] = []
        if "group_chat" in self.include_sources:
            for gid in group_ids:
                gname = contacts.get(gid, {}).get("display_name") or gid
                if self._channel_allowed(gid, gname):
                    sessions_to_scan.append((gid, "group_chat", gname))
        if "direct_chat" in self.include_sources:
            for did in direct_ids:
                if did in self_ids:
                    continue
                dname = contacts.get(did, {}).get("display_name") or did
                cname = f"私聊-{dname}"
                if self._channel_allowed(did, cname):
                    sessions_to_scan.append((did, "direct_chat", cname))

        all_events: list[Event] = []
        hit_channels = 0
        matched_total = 0
        counts_by_source: dict[str, int] = defaultdict(int)

        for chat_id, source_type, channel_name in sessions_to_scan:
            shards = shard_idx.get(msg_table(chat_id), [])
            if not shards:
                continue
            raw = read_chat_events(
                chat_id=chat_id,
                source_type=source_type,
                channel_name=channel_name,
                shards=shards,
                contacts=contacts,
                owner_base=owner_base,
                self_ids=self_ids,
                since=self.since,
                until=self.until,
                tz=self.tz,
            )
            if not raw:
                continue
            marked = mark_topic_matches(
                raw,
                self.keywords,
                window_events=self.match_window_events,
                window_minutes=self.match_window_minutes,
            )
            hits = sum(1 for ev in marked if ev.metadata.get("topic_match"))
            if self.keywords and hits == 0:
                continue
            hit_channels += 1
            matched_total += hits

            if self.keywords:
                # Retain a generous buffer around matched anchors so later query/thread tuning
                # works without reloading huge multi-year group tables.
                buffered, _ = slice_topic_threads(
                    marked,
                    before=self.buffer_before,
                    after=self.buffer_after,
                    max_gap_minutes=self.buffer_gap_minutes,
                    merge_gap_minutes=self.buffer_gap_minutes,
                )
            else:
                buffered = marked
            all_events.extend(buffered)
            counts_by_source[source_type] += len(buffered)

        if "moments" in self.include_sources:
            sns_hits = self._scan_moments(acc_dir, contacts)
            all_events.extend(sns_hits)
            matched_total += len(sns_hits)
            counts_by_source["moments"] += len(sns_hits)

        all_events.sort(key=lambda ev: (ev.timestamp, ev.event_id))
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "[SIWX] Topic scan scanned=%d sessions, hit=%d, matched=%d, buffered=%d "
            "(group=%d, dm=%d, moments=%d) in %.1f ms",
            len(sessions_to_scan),
            hit_channels,
            matched_total,
            len(all_events),
            counts_by_source["group_chat"],
            counts_by_source["direct_chat"],
            counts_by_source["moments"],
            elapsed_ms,
        )
        return all_events
