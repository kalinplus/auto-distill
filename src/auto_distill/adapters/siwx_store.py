"""Read-only SQLite store helpers and contact discovery for SIWX decrypted databases.

Provides account resolution, owner self-ID inference, shard indexing, and contact lookup
without modifying any underlying WeChat database files.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

logger = logging.getLogger(__name__)

_HEX_SUFFIX_RE = re.compile(r"^(.+)_[0-9a-fA-F]{1,16}$")
_SYSTEM_ACCOUNTS = frozenset(
    {
        "filehelper",
        "weixin",
        "fmessage",
        "floatbottle",
        "medianote",
        "qmessage",
        "qqmail",
        "tmessage",
        "newsapp",
        "weibo",
        "brandsessionholder",
        "brandservicesessionholder",
        "@placeholder_foldgroup",
        "mphelper",
        "notification_messages",
    }
)


class PersonCandidate(BaseModel):
    """Summary of a candidate contact discovered inside a SIWX decrypted account."""

    wxid: str
    display_name: str
    remark: str = ""
    nick_name: str = ""
    alias: str = ""
    shared_group_count: int = 0
    has_direct_chat: bool = False
    moments_count: int = 0
    is_self: bool = False


class GroupCandidate(BaseModel):
    """Summary of a candidate group chat discovered inside a SIWX decrypted account."""

    chatroom_id: str
    display_name: str
    member_count: int = 0
    shard_count: int = 0
    last_time: datetime | None = None


def connect_ro(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database strictly in read-only URI mode."""
    return sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)


def resolve_account_dir(siwx_path: Path) -> Path:
    """Resolve either an account directory or a SIWX output root to the account path."""
    if (siwx_path / "message").is_dir():
        return siwx_path
    if not siwx_path.is_dir():
        raise FileNotFoundError(f"SIWX path does not exist: {siwx_path}")
    candidates = sorted(
        child for child in siwx_path.iterdir() if child.is_dir() and (child / "message").is_dir()
    )
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"No decrypted SIWX account directory found under: {siwx_path}")
    names = ", ".join(c.name for c in candidates)
    raise ValueError(
        f"Multiple SIWX accounts found under {siwx_path} ({names}); pass the account directory."
    )


def _contact_exists(contact_db: Path, username: str) -> bool:
    """Return True if username exists in contact.db."""
    if not contact_db.is_file() or not username:
        return False
    conn = connect_ro(contact_db)
    try:
        row = conn.execute(
            "SELECT 1 FROM contact WHERE username = ? LIMIT 1", (username,)
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def resolve_self_ids(acc_dir: Path) -> tuple[str, frozenset[str]]:
    """Infer the owner's canonical wxid and all folder-derived self ID variants."""
    account = acc_dir.name.strip()
    ids = {account}
    contact_db = acc_dir / "contact" / "contact.db"
    if re.fullmatch(r"wxid_.+_\d+", account):
        base = re.sub(r"_\d+$", "", account)
        ids.add(base)
        return base, frozenset(ids)
    match = _HEX_SUFFIX_RE.match(account)
    if match:
        cand = match.group(1)
        if _contact_exists(contact_db, cand) and not _contact_exists(contact_db, account):
            ids.add(cand)
            return cand, frozenset(ids)
    return account, frozenset(ids)


def load_contacts(contact_db: Path) -> dict[str, dict[str, str]]:
    """Load contact display metadata keyed by username from contact.db."""
    if not contact_db.is_file():
        return {}
    contacts: dict[str, dict[str, str]] = {}
    conn = connect_ro(contact_db)
    try:
        rows = conn.execute("SELECT username, remark, nick_name, alias FROM contact").fetchall()
        for un, remark, nick, alias in rows:
            username = (un or "").strip()
            if not username:
                continue
            r_s = (remark or "").strip()
            n_s = (nick or "").strip()
            a_s = (alias or "").strip()
            best = username
            for val in (r_s, n_s, a_s):
                if val and val != username and "\ufffd" not in val:
                    best = val
                    break
            contacts[username] = {
                "display_name": best,
                "remark": r_s,
                "nick_name": n_s,
                "alias": a_s,
            }
    finally:
        conn.close()
    return contacts


def build_shard_index(msg_dir: Path) -> dict[str, list[Path]]:
    """Map Msg_<md5> table names to sorted read-only message shard paths."""
    index: dict[str, list[Path]] = defaultdict(list)
    if not msg_dir.is_dir():
        return {}
    for db in sorted(msg_dir.glob("*.db")):
        if db.name.startswith("media_"):
            continue
        try:
            conn = connect_ro(db)
            try:
                rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            logger.warning("[SIWX] Failed to inspect shard %s: %s", db.name, exc)
            continue
        for (tbl,) in rows:
            index[tbl].append(db)
    return dict(index)


def shard_tag(db_path: Path) -> str:
    """Build a compact deterministic shard tag to prevent per-shard local_id collisions."""
    stem = db_path.stem
    if stem.startswith("message_"):
        stem = stem[len("message_") :]
    tag = re.sub(r"[^a-zA-Z0-9]+", "", stem)
    return tag or "0"


def msg_table(chat_id: str) -> str:
    """Compute the WeChat 4.x Msg_<md5> table name for a chat username."""
    return "Msg_" + hashlib.md5(chat_id.encode("utf-8")).hexdigest()


def find_people(
    siwx_path: Path,
    query: str | None = None,
    limit: int = 30,
) -> list[PersonCandidate]:
    """List candidate contacts in a SIWX account with group, DM, and Moments counts."""
    t0 = time.perf_counter()
    acc_dir = resolve_account_dir(siwx_path)
    contact_db = acc_dir / "contact" / "contact.db"
    contacts = load_contacts(contact_db)
    _, self_ids = resolve_self_ids(acc_dir)
    shard_idx = build_shard_index(acc_dir / "message")

    group_counts: dict[str, int] = {}
    if contact_db.is_file():
        conn = connect_ro(contact_db)
        try:
            sql = (
                "SELECT n.username, COUNT(DISTINCT cm.room_id) "
                "FROM chatroom_member cm "
                "JOIN name2id n ON cm.member_id = n.rowid "
                "GROUP BY n.username"
            )
            for un, cnt in conn.execute(sql):
                if un:
                    group_counts[un] = int(cnt)
        except sqlite3.Error as exc:
            logger.warning("[SIWX] chatroom_member count query degraded: %s", exc)
        finally:
            conn.close()

    moments_counts: dict[str, int] = {}
    sns_db = acc_dir / "sns" / "sns.db"
    if sns_db.is_file():
        conn = connect_ro(sns_db)
        try:
            sql = "SELECT user_name, COUNT(*) FROM SnsTimeLine GROUP BY user_name"
            for un, cnt in conn.execute(sql):
                if un:
                    moments_counts[un] = int(cnt)
        except sqlite3.Error as exc:
            logger.warning("[SIWX] sns.db count query degraded: %s", exc)
        finally:
            conn.close()

    q_lower = query.strip().lower() if query else None
    candidates: list[PersonCandidate] = []
    for wxid, info in contacts.items():
        if wxid.endswith("@chatroom") or wxid.startswith("gh_") or wxid in _SYSTEM_ACCOUNTS:
            continue
        if q_lower and not any(
            q_lower in field.lower()
            for field in (wxid, info["remark"], info["nick_name"], info["alias"])
        ):
            continue
        is_self = wxid in self_ids
        has_dm = False if is_self else (msg_table(wxid) in shard_idx)
        candidates.append(
            PersonCandidate(
                wxid=wxid,
                display_name=info["display_name"],
                remark=info["remark"],
                nick_name=info["nick_name"],
                alias=info["alias"],
                shared_group_count=group_counts.get(wxid, 0),
                has_direct_chat=has_dm,
                moments_count=moments_counts.get(wxid, 0),
                is_self=is_self,
            )
        )

    candidates.sort(
        key=lambda c: (c.has_direct_chat, c.shared_group_count + c.moments_count, c.display_name),
        reverse=True,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[SIWX] find_people scanned %d contacts, matched %d in %.1f ms",
        len(contacts),
        min(len(candidates), limit),
        elapsed_ms,
    )
    return candidates[:limit]


def find_groups(
    siwx_path: Path,
    query: str | None = None,
    limit: int = 50,
) -> list[GroupCandidate]:
    """List group chats in a SIWX account with member count, shard count, and last activity."""
    t0 = time.perf_counter()
    acc_dir = resolve_account_dir(siwx_path)
    contact_db = acc_dir / "contact" / "contact.db"
    session_db = acc_dir / "session" / "session.db"
    contacts = load_contacts(contact_db)
    shard_idx = build_shard_index(acc_dir / "message")

    room_ids: set[str] = {un for un in contacts if un.endswith("@chatroom")}
    member_counts: dict[str, int] = {}
    if contact_db.is_file():
        conn = connect_ro(contact_db)
        try:
            for (un,) in conn.execute(
                "SELECT username FROM chat_room WHERE username LIKE '%@chatroom'"
            ):
                if un:
                    room_ids.add(un)
            sql = (
                "SELECT cr.username, COUNT(DISTINCT cm.member_id) "
                "FROM chat_room cr "
                "LEFT JOIN chatroom_member cm ON cm.room_id = cr.id "
                "GROUP BY cr.username"
            )
            for un, cnt in conn.execute(sql):
                if un:
                    member_counts[un] = int(cnt or 0)
        except sqlite3.Error as exc:
            logger.warning("[SIWX] find_groups contact.db query degraded: %s", exc)
        finally:
            conn.close()

    last_ts_map: dict[str, int] = {}
    if session_db.is_file():
        conn = connect_ro(session_db)
        try:
            sql = (
                "SELECT username, sort_timestamp FROM SessionTable "
                "WHERE username LIKE '%@chatroom'"
            )
            for un, ts in conn.execute(sql):
                if un and ts:
                    last_ts_map[un] = int(ts)
        except sqlite3.Error as exc:
            logger.warning("[SIWX] find_groups session.db query degraded: %s", exc)
        finally:
            conn.close()

    local_tz = datetime.now().astimezone().tzinfo
    q_lower = query.strip().lower() if query else None
    groups: list[GroupCandidate] = []
    for gid in room_ids:
        display = contacts.get(gid, {}).get("display_name") or gid
        if q_lower and q_lower not in gid.lower() and q_lower not in display.lower():
            continue
        ts = last_ts_map.get(gid, 0)
        last_dt = datetime.fromtimestamp(ts, tz=local_tz) if ts > 0 else None
        groups.append(
            GroupCandidate(
                chatroom_id=gid,
                display_name=display,
                member_count=member_counts.get(gid, 0),
                shard_count=len(shard_idx.get(msg_table(gid), [])),
                last_time=last_dt,
            )
        )

    groups.sort(
        key=lambda g: (
            g.shard_count > 0,
            last_ts_map.get(g.chatroom_id, 0),
            g.member_count,
            g.display_name,
        ),
        reverse=True,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[SIWX] find_groups scanned %d rooms, matched %d in %.1f ms",
        len(room_ids),
        min(len(groups), limit),
        elapsed_ms,
    )
    return groups[:limit]
