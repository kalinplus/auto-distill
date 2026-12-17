"""Unit tests for pure WeChat 4.x and Moments (SNS) content parsers.

Verifies WCDB zstd decompression, sender-prefix stripping, quote/link/channels/record/
location/system message rendering, and SnsTimeLine XML + signed tid parsing.
"""

from __future__ import annotations

import zstandard as zstd

from auto_distill.adapters.siwx_parsers import (
    decode_wcdb_content,
    format_wechat_message,
    parse_refermsg,
    parse_sns_timeline,
    sns_id_to_seconds,
    strip_sender_prefix,
)


def test_decode_wcdb_content_variants() -> None:
    """Plain strings, UTF-8 bytes, valid zstd blobs, and corrupt zstd blobs decode safely."""
    assert decode_wcdb_content(None) == ""
    assert decode_wcdb_content("hello") == "hello"
    assert decode_wcdb_content("你好世界".encode()) == "你好世界"

    compressed = zstd.ZstdCompressor().compress("压缩后的群聊文本".encode())
    assert decode_wcdb_content(compressed) == "压缩后的群聊文本"

    corrupt_zstd = b"\x28\xb5\x2f\xfd\x00\x01\x02bad"
    assert decode_wcdb_content(corrupt_zstd) == "[内容解压失败]"


def test_strip_sender_prefix() -> None:
    """Only WeChat wxid_/gh_/@chatroom prefixes followed by newline are stripped."""
    assert strip_sender_prefix("wxid_abc123:\n今天吃啥") == ("wxid_abc123", "今天吃啥")
    assert strip_sender_prefix("gh_pub001:\n推送") == ("gh_pub001", "推送")
    assert strip_sender_prefix("时间:\n明天上午") == ("", "时间:\n明天上午")


def test_format_wechat_message_quotes_cards_and_system() -> None:
    """Complex WeChat XML types render cleanly without leaking raw XML tags."""
    plain = format_wechat_message(1, "先看日志再定位")
    assert plain.kind == "text"
    assert plain.text == "先看日志再定位"

    quote_xml = (
        "<msg><appmsg><title>同意先上切片</title>"
        '<refermsg type="1"><svrid>987654</svrid><createtime>1700000000</createtime>'
        "<displayname>小林</displayname>"
        "<content>&lt;title&gt;要不要做微调&lt;/title&gt;</content></refermsg></appmsg></msg>"
    )
    quoted = format_wechat_message(244813135921, quote_xml)
    assert quoted.kind == "quote"
    assert quoted.text == "同意先上切片"
    assert quoted.quote is not None
    assert quoted.quote["svrid"] == 987654
    assert quoted.quote["content"] == "要不要做微调"

    empty_ref = parse_refermsg("<msg><refermsg><content></content></refermsg></msg>")
    assert empty_ref is not None and empty_ref["content"] == "[引用]"

    link_xml = (
        "<msg><appmsg><title>工程实践笔记</title>"
        "<url>https://example.com/post</url><des>详细总结</des></appmsg></msg>"
    )
    link = format_wechat_message(49, link_xml)
    assert link.kind == "link"
    assert link.text == "[链接] 工程实践笔记"
    assert link.metadata["url"] == "https://example.com/post"

    file_xml = "<msg><appmsg><title>design.pdf</title><fileext>pdf</fileext></appmsg></msg>"
    assert format_wechat_message(49, file_xml).text == "[文件] design.pdf"

    finder_xml = (
        "<msg><appmsg><finderFeed><nicknameFlag/><nickname>硬核技术栈</nickname>"
        "<desc>Agent 可靠性拆解\n第二行</desc></finderFeed></appmsg></msg>"
    )
    finder = format_wechat_message(49, finder_xml)
    assert finder.kind == "channels"
    assert finder.text == "[视频号] Agent 可靠性拆解"
    assert finder.metadata["finder_nickname"] == "硬核技术栈"

    rec_xml = (
        '<msg><appmsg type="19"><title>群聊的聊天记录</title><recordinfo>'
        '<dataitem datatype="1"><sourcename>Mo</sourcename>'
        "<datadesc>先跑单测</datadesc></dataitem>"
        '<dataitem datatype="1"><sourcename>小林</sourcename>'
        "<datadesc>收到</datadesc></dataitem>"
        "</recordinfo></appmsg></msg>"
    )
    rec = format_wechat_message(49, rec_xml)
    assert rec.kind == "record"
    assert "[聊天记录] 群聊的聊天记录（2 条：Mo: 先跑单测；小林: 收到）" == rec.text

    card = format_wechat_message(42, '<msg nickname="张三丰" />')
    assert card.text == "[名片] 张三丰"

    loc = format_wechat_message(48, '<msg><location x="30.2" y="120.1" poiname="西湖"/></msg>')
    assert loc.text == "[位置] 西湖"

    revoke = format_wechat_message(
        10002,
        "<sysmsg><revokemsg><content>Mo撤回了一条消息</content></revokemsg></sysmsg>",
    )
    assert revoke.text == "Mo撤回了一条消息"


def test_parse_sns_timeline_and_negative_tid() -> None:
    """Moments XML parses location, cards, target comments, and negative 64-bit tids."""
    # Encode 1750000000s (2025-06-15) into signed int64 tid to verify negative bit-masking.
    unsigned_tid = (1750000000 * 1000) << 23
    signed_tid = unsigned_tid - (1 << 64)
    assert signed_tid < 0
    assert sns_id_to_seconds(signed_tid) == 1750000000

    xml_link = (
        "<TimelineObjectRoot><TimelineObject>"
        "<username>wxid_target_01</username><createTime>1750000000</createTime>"
        "<contentDesc></contentDesc>"
        '<location poiName="京都鸭川" latitude="35.0" longitude="135.7" />'
        "<ContentObject><type>3</type><title>京都咖啡地图</title>"
        "<description>手冲店清单</description><contentUrl>https://example.com/kyoto</contentUrl>"
        "</ContentObject></TimelineObject>"
        "<LocalExtraInfo>"
        "<user_comment><username>wxid_other</username><content></content></user_comment>"
        "<user_comment><username>wxid_target_01</username><content>浅烘确实稳</content></user_comment>"
        "</LocalExtraInfo></TimelineObjectRoot>"
    )
    parsed = parse_sns_timeline(xml_link, target_wxid="wxid_target_01")
    assert parsed is not None
    assert "[链接] 京都咖啡地图" in parsed["rendered_content"]
    assert "[地点: 京都鸭川]" in parsed["rendered_content"]
    assert "[本人评论] 浅烘确实稳" in parsed["rendered_content"]

    xml_music = (
        "<Root><TimelineObject><username>wxid_target_01</username>"
        "<createTime>1750000500</createTime><contentDesc>夜骑BGM</contentDesc>"
        "<ContentObject><type>42</type><title>青鸟</title>"
        "<musicShareItem><mvSingerName>生物股长</mvSingerName></musicShareItem>"
        "</ContentObject></TimelineObject></Root>"
    )
    music = parse_sns_timeline(xml_music)
    assert music is not None
    assert "夜骑BGM" in music["rendered_content"]
    assert "[分享音乐] 青鸟 - 生物股长" in music["rendered_content"]
