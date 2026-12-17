"""Topic View CLI subcommands (groups and topic extract/validate/build).

Registered into the top-level auto-distill parser so cli.py stays concise while exposing
group discovery and multi-speaker topic distillation commands.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import cast

from auto_distill.adapters.base import SourceAdapter
from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.adapters.siwx_store import find_groups, resolve_account_dir
from auto_distill.adapters.siwx_topic import SIWXTopicAdapter
from auto_distill.models import SourceType
from auto_distill.topic_builder import build_topic_artifacts
from auto_distill.topic_validator import validate_topic_ir
from auto_distill.topic_workspace import run_topic_extract

_VALID_SOURCES = frozenset({"group_chat", "direct_chat", "moments", "document"})


def _parse_dt(value: str | None) -> datetime | None:
    """Parse an optional ISO-8601 date or datetime string."""
    return datetime.fromisoformat(value) if value else None


def _collect_topic_keywords(args: argparse.Namespace) -> list[str]:
    """Combine --keywords, repeatable --keyword, and --keywords-file without splitting regexes."""
    raw: list[str] = []
    if args.keywords:
        raw.extend(part.strip() for part in args.keywords.split(",") if part.strip())
    for item in args.keyword:
        stripped = item.strip()
        if stripped:
            raw.append(stripped)
    if args.keywords_file is not None:
        text = args.keywords_file.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                raw.append(stripped)
    return list(dict.fromkeys(raw))


def register_topic_subcommands(sub: argparse._SubParsersAction) -> None:
    """Register 'groups' and 'topic' subcommands on the main CLI parser."""
    p_groups = sub.add_parser(
        "groups",
        help="Discover group chats inside a decrypted SIWX directory.",
    )
    p_groups.add_argument("--siwx-dir", type=Path, required=True)
    p_groups.add_argument("--query", default=None)
    p_groups.add_argument("--limit", type=int, default=50)
    p_groups.add_argument("--json", action="store_true", dest="as_json")
    p_groups.set_defaults(_handler=_cmd_groups)

    p_topic = sub.add_parser(
        "topic",
        help="Multi-speaker Topic View commands (extract, validate, build).",
    )
    topic_sub = p_topic.add_subparsers(dest="topic_command", required=True)

    p_extract = topic_sub.add_parser(
        "extract",
        help="Recall topic matches, slice discussion threads, and write chronological chunks.",
    )
    p_extract.add_argument("--source", choices=["jsonl", "siwx"], required=True)
    p_extract.add_argument("--slug", required=True)
    p_extract.add_argument("--name", required=True)
    p_extract.add_argument(
        "--keywords",
        default="",
        help="Comma-separated plain substrings (avoid commas inside regex quantifiers).",
    )
    p_extract.add_argument(
        "--keyword",
        action="append",
        default=[],
        help="Repeatable single keyword or 're:<regex>' pattern (preserves commas like {0,25}).",
    )
    p_extract.add_argument(
        "--keywords-file",
        type=Path,
        default=None,
        help="Path to UTF-8 file with one keyword or 're:<regex>' per line (# comments allowed).",
    )
    p_extract.add_argument("--out", type=Path, required=True)
    p_extract.add_argument("--input", type=Path, default=None)
    p_extract.add_argument("--siwx-dir", type=Path, default=None)
    p_extract.add_argument("--since", default=None)
    p_extract.add_argument("--until", default=None)
    p_extract.add_argument("--include-sources", default="group_chat,moments")
    p_extract.add_argument("--include-channel", action="append", default=[])
    p_extract.add_argument("--exclude-channel", action="append", default=[])
    p_extract.add_argument("--window-before", type=int, default=3)
    p_extract.add_argument("--window-after", type=int, default=6)
    p_extract.add_argument("--max-gap-minutes", type=int, default=20)
    p_extract.add_argument("--merge-gap-minutes", type=int, default=30)
    p_extract.add_argument("--max-chunk-chars", type=int, default=10000)
    p_extract.add_argument("--max-chunk-events", type=int, default=100)
    p_extract.add_argument(
        "--match-window-events",
        type=int,
        default=3,
        help=(
            "Combine up to N consecutive non-noise chat messages for regex matching "
            "(<=1 disables)."
        ),
    )
    p_extract.add_argument(
        "--match-window-minutes",
        type=int,
        default=3,
        help="Max timestamp span in minutes for cross-message regex matching.",
    )
    p_extract.set_defaults(_handler=_cmd_topic_extract)

    p_validate = topic_sub.add_parser(
        "validate",
        help="Verify TopicIR citations and speaker attribution against events.jsonl.",
    )
    p_validate.add_argument("--workspace", type=Path, required=True)
    p_validate.add_argument("--ir", type=Path, required=True)
    p_validate.add_argument("--json", action="store_true", dest="as_json")
    p_validate.set_defaults(_handler=_cmd_topic_validate)

    p_build = topic_sub.add_parser(
        "build",
        help="Compile validated TopicIR into topic_report.md and topic-panel Agent Skill.",
    )
    p_build.add_argument("--workspace", type=Path, required=True)
    p_build.add_argument("--ir", type=Path, required=True)
    p_build.add_argument("--out", type=Path, required=True)
    p_build.set_defaults(_handler=_cmd_topic_build)


def _cmd_groups(args: argparse.Namespace) -> int:
    """Execute the groups discovery subcommand."""
    acc_dir = resolve_account_dir(args.siwx_dir)
    groups = find_groups(acc_dir, query=args.query, limit=args.limit)
    if args.as_json:
        payload = {
            "account": acc_dir.name,
            "groups": [g.model_dump(mode="json") for g in groups],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"Account: {acc_dir.name} ({len(groups)} groups)")
    for grp in groups:
        last_str = grp.last_time.strftime("%Y-%m-%d") if grp.last_time else "-"
        print(
            f"- {grp.display_name} ({grp.chatroom_id}) | "
            f"members={grp.member_count}, shards={grp.shard_count}, last={last_str}"
        )
    return 0


def _cmd_topic_extract(args: argparse.Namespace) -> int:
    """Execute 'auto-distill topic extract' for JSONL or SIWX sources."""
    keywords = _collect_topic_keywords(args)
    adapter: SourceAdapter
    if args.source == "jsonl":
        if args.input is None:
            print("Error: --input is required when --source jsonl.", file=sys.stderr)
            return 2
        adapter = JSONLAdapter(args.input)
    else:
        if args.siwx_dir is None:
            print("Error: --siwx-dir is required when --source siwx.", file=sys.stderr)
            return 2
        raw_sources = [s.strip() for s in args.include_sources.split(",") if s.strip()]
        invalid = [s for s in raw_sources if s not in _VALID_SOURCES]
        if invalid:
            print(f"Error: invalid --include-sources: {', '.join(invalid)}", file=sys.stderr)
            return 2
        include_sources = {cast(SourceType, s) for s in raw_sources}
        adapter = SIWXTopicAdapter(
            siwx_path=args.siwx_dir,
            keywords=keywords,
            include_sources=include_sources,
            since=_parse_dt(args.since),
            until=_parse_dt(args.until),
            include_channels=args.include_channel,
            exclude_channels=args.exclude_channel,
            match_window_events=args.match_window_events,
            match_window_minutes=args.match_window_minutes,
        )

    manifest = run_topic_extract(
        adapter=adapter,
        topic_slug=args.slug,
        topic_name=args.name,
        keywords=keywords,
        workspace_dir=args.out,
        window_before=args.window_before,
        window_after=args.window_after,
        max_gap_minutes=args.max_gap_minutes,
        merge_gap_minutes=args.merge_gap_minutes,
        max_chunk_chars=args.max_chunk_chars,
        max_chunk_events=args.max_chunk_events,
        match_window_events=args.match_window_events,
        match_window_minutes=args.match_window_minutes,
    )
    print(
        f"Extracted topic workspace '{args.out}': total={manifest.total_events}, "
        f"matched={manifest.matched_events}, window_matched={manifest.window_matched_events}, "
        f"sliced={manifest.sliced_events}, threads={manifest.thread_count}, "
        f"speakers={len(manifest.speaker_stats)}, chunks={manifest.chunk_count}"
    )
    return 0


def _cmd_topic_validate(args: argparse.Namespace) -> int:
    """Execute 'auto-distill topic validate' and exit 1 on errors."""
    report = validate_topic_ir(args.ir, args.workspace / "events.jsonl")
    if args.as_json:
        print(report.model_dump_json(indent=2))
    else:
        status = "VALID" if report.valid else "INVALID"
        print(
            f"{status}: errors={len(report.errors)}, warnings={len(report.warnings)}, "
            f"cited={report.cited_evidence_count}, unique={report.unique_evidence_count}"
        )
        for issue in report.errors + report.warnings:
            print(f"  [{issue.severity.upper()}] {issue.field_path}: {issue.message}")
    return 0 if report.valid else 1


def _cmd_topic_build(args: argparse.Namespace) -> int:
    """Execute 'auto-distill topic build' and print artifact paths."""
    try:
        result = build_topic_artifacts(args.workspace, args.ir, args.out)
    except ValueError as exc:
        print(f"Topic build failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"Built topic_report={result.report_path}, skill={result.skill_dir} "
        f"(SKILL.md={result.skill_md_lines} lines, cited={result.cited_evidence_count})"
    )
    return 0
