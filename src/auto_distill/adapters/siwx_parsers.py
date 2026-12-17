"""Pure WeChat 4.x message and Moments (SNS) content parsers for SIWX databases.

Handles WCDB zstd decompression, sender-prefix stripping, XML quote/link/channels/record
extraction, and SnsTimeLine parsing without performing any SQLite or filesystem I/O.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import zstandard as zstd

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_SNS_ID_SHIFT = 23
_SNS_ID_MASK = 0xFFFFFFFFFFFFFFFF

_SENDER_PREFIX_RE = re.compile(r"^([a-zA-Z0-9_\-]+):\n")
_REFER_MSG_RE = re.compile(r"<refermsg(\s[^>]*)?>(.*?)</refermsg>", re.S)
_APPMSG_TYPE19_RE = re.compile(r'<appmsg\s[^>]*type="19"')
_LINK_URL_RE = re.compile(r"^(?:https?:|/|\./|\.\./|#)", re.I)

_REFER_TYPE_LABELS: dict[int, str] = {
    3: "[图片]",
    6: "[文件]",
    19: "[聊天记录]",
    34: "[语音]",
    42: "[名片]",
    43: "[视频]",
    47: "[表情包]",
    48: "[位置]",
    49: "[链接]",
    50: "[通话]",
}

_FALLBACK_LABELS: dict[int, str] = {
    3: "[图片]",
    6: "[文件]",
    19: "[聊天记录]",
    34: "[语音]",
    42: "[名片]",
    43: "[视频]",
    47: "[动画表情]",
    48: "[位置]",
    50: "[通话]",
}

_COMPOSITE_49_LABELS: dict[int, str] = {
    244813135921 >> 16: "[引用]",
    266287972401 >> 16: "[拍一拍]",
    8594229559345 >> 16: "[红包]",
    8589934592049 >> 16: "[转账]",
}


@dataclass(slots=True)
class ParsedMessage:
    """Structured message rendering produced from raw WeChat local_type and content."""

    text: str
    kind: str
    quote: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def decode_wcdb_content(content: str | bytes | None) -> str:
    """Decompress WCDB zstd blobs when present and decode UTF-8 safely."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    raw = bytes(content)
    if raw[:4] == ZSTD_MAGIC:
        try:
            # Create a fresh decompressor per call because ZstdDecompressor is not thread-safe.
            raw = zstd.ZstdDecompressor().decompressobj().decompress(raw)
        except Exception:
            return "[内容解压失败]"
    return raw.decode("utf-8", errors="replace")


def strip_sender_prefix(text: str) -> tuple[str, str]:
    """Extract leading '<wxid>:\\n' sender prefix from group-chat message content."""
    if not text:
        return "", text
    match = _SENDER_PREFIX_RE.match(text[:100])
    if match:
        prefix = match.group(1)
        if prefix.startswith(("wxid_", "gh_")) or prefix.endswith("@chatroom"):
            return prefix, text[match.end() :]
    return "", text


def xml_text(raw: str | None) -> str:
    """Strip CDATA wrappers, unescape HTML entities, and trim whitespace."""
    if not raw:
        return ""
    cleaned = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
    return html.unescape(cleaned).strip()


def _tag_text(src: str, tag: str) -> str:
    """Return raw inner text for the first matching <tag>...</tag> element."""
    match = re.search(rf"<{tag}(?:\s[^>]*?)?(?<!/)>(.*?)</{tag}>", src or "", re.S)
    return match.group(1) if match else ""


def _xml_attr(src: str, tag: str, attr: str) -> str:
    """Extract an attribute value from a specific XML tag."""
    match = re.search(rf'<{tag}\b[^>]*?\s{attr}\s*=\s*"([^"]*)"', src or "", re.S)
    return html.unescape(match.group(1)).strip() if match else ""


def _refer_type_label(attrs: str, block: str) -> str | None:
    """Map refermsg type attribute or inner <type> element to a fixed placeholder."""
    tm = re.search(r'type\s*=\s*"(\d+)"', attrs) or re.search(r"<type>\s*(\d+)\s*</type>", block)
    return _REFER_TYPE_LABELS.get(int(tm.group(1))) if tm else None


def parse_refermsg(text: str) -> dict[str, Any] | None:
    """Safely parse <refermsg> metadata (displayname, svrid, createtime, content)."""
    try:
        match = _REFER_MSG_RE.search(text or "")
        if not match:
            return None
        attrs, block = match.group(1) or "", match.group(2)
        displayname = xml_text(_tag_text(block, "displayname"))
        content = xml_text(_tag_text(block, "content"))
        inner = re.search(r"<title>(.*?)</title>", content, re.S)
        if inner:
            content = xml_text(inner.group(1))
        if not content:
            content = _refer_type_label(attrs, block) or "[引用]"
        elif re.match(r"<[a-zA-Z/?!]", content.lstrip()):
            content = (
                _refer_type_label(attrs, block)
                or re.sub(r"<[^>]+>", " ", content).strip()
                or "[引用]"
            )
        svrid_raw = xml_text(_tag_text(block, "svrid"))
        svrid = int(svrid_raw) if svrid_raw.isdigit() else None
        ts_raw = xml_text(_tag_text(block, "createtime"))
        createtime = int(ts_raw) if ts_raw.isdigit() else 0
        return {
            "displayname": displayname,
            "svrid": svrid,
            "createtime": createtime,
            "content": content[:500],
        }
    except Exception:
        return None


def _is_recordinfo(text: str) -> bool:
    """Detect merged-forward chat history (appmsg type=19)."""
    return bool(text) and (
        "<recordinfo>" in text
        or bool(_APPMSG_TYPE19_RE.search(text))
        or "<type>19</type>" in text
    )


def _parse_record_preview(text: str) -> str:
    """Summarize merged-forward chat records with title and up to 3 item previews."""
    title = xml_text(_tag_text(text, "title")) or "聊天记录"
    previews: list[str] = []
    count = 0
    for match in re.finditer(r"<dataitem\b[^>]*>(.*?)</dataitem>", text, re.S):
        count += 1
        if len(previews) < 3:
            blk = match.group(1)
            sender = xml_text(_tag_text(blk, "sourcename")) or "未知"
            body = (
                xml_text(_tag_text(blk, "datadesc"))
                or xml_text(_tag_text(blk, "datatitle"))
                or "[消息]"
            )
            previews.append(f"{sender}: {body[:80]}")
    head = f"[聊天记录] {title}".rstrip()
    if previews:
        tail = "…" if count > 3 else ""
        return f"{head}（{count} 条：{'；'.join(previews)}{tail}）"
    return head


def _format_sysmsg(text: str) -> str:
    """Render WeChat system messages (revokes, templates, or plain text)."""
    if not text:
        return "[系统消息]"
    if "<" not in text:
        return text.strip() or "[系统消息]"
    if "revokemsg" in text:
        msg = xml_text(_tag_text(text, "content"))
        return msg or "[撤回了一条消息]"
    if "<sysmsgtemplate>" in text:
        tpl = re.search(r"<template>\s*<!\[CDATA\[(.*?)\]\]>\s*</template>", text, re.S)
        if tpl:
            links = {
                m.group(1): xml_text(m.group(2))
                for m in re.finditer(
                    r'<link name="([^"]+)"[^>]*>.*?<nickname>(.*?)</nickname>',
                    text,
                    re.S,
                )
            }
            rendered = re.sub(
                r"\$(\w+)\$",
                lambda m: links.get(m.group(1), m.group(0)),
                tpl.group(1),
            )
            return html.unescape(rendered).strip() or "[系统消息]"
    return "[系统消息]"


def format_wechat_message(local_type: int, text: str) -> ParsedMessage:
    """Parse decoded WeChat message content into clean text, kind, quote, and metadata."""
    base_type = (local_type or 0) & 0xFFFF
    if base_type == 1:
        return ParsedMessage(text=text, kind="text")

    if base_type == 57 or (base_type == 49 and _REFER_MSG_RE.search(text or "")):
        quote = parse_refermsg(text)
        reply = xml_text(_tag_text(text, "title")) or "[引用]"
        return ParsedMessage(text=reply, kind="quote", quote=quote)

    if base_type == 49:
        if _is_recordinfo(text):
            return ParsedMessage(text=_parse_record_preview(text), kind="record")
        if "<finderFeed>" in text:
            nick = xml_text(_tag_text(text, "nickname"))
            desc = xml_text(_tag_text(text, "desc"))
            first_line = desc.splitlines()[0].strip() if desc else ""
            rendered = f"[视频号] {first_line}".strip()
            meta = {"finder_nickname": nick} if nick else {}
            return ParsedMessage(text=rendered, kind="channels", metadata=meta)

        subtype = (local_type >> 16) if local_type and local_type > 0xFFFF else 0
        title = xml_text(_tag_text(text, "title"))
        url = xml_text(_tag_text(text, "url"))
        des = xml_text(_tag_text(text, "des"))
        if subtype in _COMPOSITE_49_LABELS:
            label = _COMPOSITE_49_LABELS[subtype]
            rendered = f"{label} {title}".rstrip() if title else label
            return ParsedMessage(text=rendered, kind="appmsg")
        if "<fileext>" in text or "<totallen>" in text:
            rendered = f"[文件] {title}".rstrip() if title else "[文件]"
            return ParsedMessage(text=rendered, kind="file")

        rendered = f"[链接] {title}".rstrip() if title else "[链接]"
        safe_url = url if url and _LINK_URL_RE.match(url) else ""
        meta = {k: v for k, v in (("url", safe_url), ("desc", des)) if v}
        return ParsedMessage(text=rendered, kind="link", metadata=meta)

    if base_type == 42:
        nick = xml_text(_tag_text(text, "nickname")) or _xml_attr(text, "msg", "nickname")
        return ParsedMessage(text=f"[名片] {nick}".rstrip() if nick else "[名片]", kind="card")

    if base_type in (10000, 10002):
        return ParsedMessage(text=_format_sysmsg(text), kind="system")

    if base_type == 48:
        poi = _xml_attr(text, "location", "poiname") or _xml_attr(text, "location", "label")
        rendered = f"[位置] {poi}".rstrip() if poi else "[位置]"
        return ParsedMessage(text=rendered, kind="location")

    label = _FALLBACK_LABELS.get(base_type, f"[类型{base_type}]")
    return ParsedMessage(text=label, kind=f"type_{base_type}")


def sns_id_to_seconds(tid: int) -> int:
    """Convert a signed 64-bit SnsTimeLine tid to Unix seconds."""
    return ((tid & _SNS_ID_MASK) >> _SNS_ID_SHIFT) // 1000


def parse_sns_timeline(
    xml_content: str | bytes,
    target_wxid: str | None = None,
) -> dict[str, Any] | None:
    """Parse SnsTimeLine XML into structured Moments metadata and clean summary text."""
    raw = (
        xml_content.decode("utf-8", errors="replace")
        if isinstance(xml_content, bytes)
        else xml_content
    )
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    to = root.find("TimelineObject")
    if to is None:
        return None

    def _txt(el: ET.Element | None, tag: str) -> str:
        return (el.findtext(tag) or "").strip() if el is not None else ""

    def _to_int(val: str | None) -> int:
        try:
            return int(float(val or 0))
        except (TypeError, ValueError):
            return 0

    co = to.find("ContentObject")
    content_desc = _txt(to, "contentDesc")
    username = _txt(to, "username")
    create_time = _to_int(to.findtext("createTime"))

    loc_el = to.find("location")
    location: dict[str, str] | None = None
    if loc_el is not None and loc_el.attrib:
        name = (loc_el.get("poiName") or "").strip()
        addr = (loc_el.get("poiAddress") or "").strip()
        lat, lng = loc_el.get("latitude") or "", loc_el.get("longitude") or ""
        has_coord = bool(lat and lng and (lat != "0" or lng != "0"))
        if name or addr or has_coord:
            location = {k: v for k, v in (("name", name), ("address", addr)) if v}

    card: dict[str, Any] | None = None
    if co is not None:
        title, desc, curl = _txt(co, "title"), _txt(co, "description"), _txt(co, "contentUrl")
        ms = co.find("musicShareItem")
        ff = co.find("finderFeed")
        ni = co.find("noteinfo")
        if ms is not None:
            card = {
                "kind": "music",
                "title": title,
                "singer": _txt(ms, "mvSingerName"),
                "album": _txt(ms, "mvAlbumName"),
            }
        elif ff is not None:
            card = {"kind": "finder", "nickname": _txt(ff, "nickname"), "desc": _txt(ff, "desc")}
        elif ni is not None:
            note_lines = [
                _txt(di, "datadesc")
                for di in ni.iter("dataitem")
                if di.get("datatype") == "1" and _txt(di, "datadesc")
            ]
            card = {"kind": "note", "title": title, "text": "\n".join(note_lines)}
        elif not (title in ("微信小视频", "Weixin Sight") and "common_page__upgrade" in curl):
            if title or desc or curl:
                card = {"kind": "link", "title": title, "description": desc, "url": curl}

    media_count = 0
    if co is not None and co.find("mediaList") is not None:
        media_count = len(co.find("mediaList").findall("media"))

    target_replies: list[str] = []
    extra = root.find("LocalExtraInfo")
    if extra is not None:
        for uc in extra.iter("user_comment"):
            c_text = _txt(uc, "content")
            c_user = _txt(uc, "username")
            if c_text and target_wxid and c_user == target_wxid:
                target_replies.append(c_text)

    parts: list[str] = []
    if content_desc:
        parts.append(content_desc)
    if card:
        if card["kind"] == "music":
            music_label = f"{card.get('title', '')} - {card.get('singer', '')}".strip(" -")
            if music_label:
                parts.append(f"[分享音乐] {music_label}")
        elif card["kind"] == "finder":
            finder_label = f"{card.get('nickname', '')}: {card.get('desc', '')}".strip(": ")
            if finder_label:
                parts.append(f"[视频号] {finder_label}")
        elif card["kind"] == "note" and card.get("text"):
            parts.append(f"[笔记] {card['text']}")
        elif card.get("title"):
            parts.append(f"[链接] {card['title']}")
    if location and location.get("name"):
        parts.append(f"[地点: {location['name']}]")
    for rep in target_replies:
        parts.append(f"[本人评论] {rep}")

    rendered = "\n".join(parts).strip() or f"[朋友圈动态 · {media_count}个媒体]"
    return {
        "username": username,
        "create_time": create_time,
        "rendered_content": rendered,
        "location": location,
        "card": card,
        "media_count": media_count,
    }
