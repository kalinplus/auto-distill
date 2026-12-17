"""Command-line interface for auto-distill.

Exposes the deterministic pipeline commands (people, extract, query, validate, build)
used by both human operators and Meta-Skill subagent orchestration.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, cast

from auto_distill.adapters.base import SourceAdapter
from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.adapters.siwx import SIWXAdapter, find_people, resolve_account_dir
from auto_distill.builder import build_artifacts
from auto_distill.cli_topic import register_topic_subcommands
from auto_distill.differ import diff_person_ir_files, render_changelog_markdown
from auto_distill.logging_config import configure_logging
from auto_distill.models import ExtractConfig, SourceType
from auto_distill.updater import run_update
from auto_distill.validator import validate_person_ir
from auto_distill.workspace import load_events_index, load_manifest, query_events, run_extract

_VALID_SOURCES = frozenset({"group_chat", "direct_chat", "moments", "document"})


def _parse_optional_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 date or datetime string if provided."""
    if value is None:
        return None
    return datetime.fromisoformat(value)


def _build_parser() -> argparse.ArgumentParser:
    """Construct top-level argparse parser with extract, update, query, validate, build, diff."""
    parser = argparse.ArgumentParser(
        prog="auto-distill",
        description=(
            "Deterministic extraction, incremental update, query, validation, diffing, and "
            "compilation for person distillation."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_people = sub.add_parser(
        "people",
        help="Discover candidate contacts inside a decrypted SIWX directory.",
    )
    p_people.add_argument("--siwx-dir", type=Path, required=True)
    p_people.add_argument("--query", default=None)
    p_people.add_argument("--limit", type=int, default=30)
    p_people.add_argument("--json", action="store_true", dest="as_json")

    p_extract = sub.add_parser(
        "extract",
        help="Ingest source data, filter noise, slice, and chunk.",
    )
    p_extract.add_argument("--source", choices=["jsonl", "siwx"], required=True)
    p_extract.add_argument("--input", type=Path, default=None)
    p_extract.add_argument("--siwx-dir", type=Path, default=None)
    p_extract.add_argument("--wxid", default=None)
    p_extract.add_argument("--slug", required=True)
    p_extract.add_argument("--name", default=None)
    p_extract.add_argument("--out", type=Path, required=True)
    p_extract.add_argument("--focus", default="", help="Comma-separated optional focus topics.")
    p_extract.add_argument("--since", default=None)
    p_extract.add_argument("--until", default=None)
    p_extract.add_argument("--include-sources", default="group_chat,direct_chat,moments")
    p_extract.add_argument("--include-channel", action="append", default=[])
    p_extract.add_argument("--exclude-channel", action="append", default=[])
    p_extract.add_argument("--min-target-msgs", type=int, default=1)
    p_extract.add_argument("--window-before", type=int, default=2)
    p_extract.add_argument("--window-after", type=int, default=2)
    p_extract.add_argument("--max-gap-minutes", type=int, default=30)
    p_extract.add_argument("--max-chunk-chars", type=int, default=8000)
    p_extract.add_argument("--max-chunk-events", type=int, default=80)
    p_extract.add_argument(
        "--min-target-chars",
        type=int,
        default=0,
        help=(
            "Minimum character length for group-chat target anchors included in reading chunks; "
            "direct chats and moments are always kept in full."
        ),
    )
    p_extract.add_argument(
        "--burst-gap-minutes",
        type=int,
        default=3,
        help=(
            "Max gap in minutes for consecutive group-chat target turns to merge combined length "
            "against --min-target-chars."
        ),
    )
    p_extract.add_argument(
        "--recent-days",
        type=int,
        default=0,
        help=(
            "Protect short group-chat turns in the trailing N days from the corpus watermark using "
            "--recent-min-target-chars."
        ),
    )
    p_extract.add_argument(
        "--recent-min-target-chars",
        type=int,
        default=0,
        help="Minimum character length for group-chat target bursts inside --recent-days.",
    )
    p_extract.add_argument(
        "--compact-events",
        action="store_true",
        help=(
            "Store only target events and their local group context/reply parents in events.jsonl "
            "to speed up query/validate on very large multi-group corpora."
        ),
    )

    p_query = sub.add_parser("query", help="Query canonical events.jsonl with optional context.")
    p_query.add_argument("--workspace", type=Path, required=True)
    p_query.add_argument("--event-id", default=None)
    p_query.add_argument("--keyword", default=None)
    p_query.add_argument(
        "--source-type",
        choices=["group_chat", "direct_chat", "moments", "document"],
        default=None,
    )
    p_query.add_argument("--channel", default=None)
    p_query.add_argument("--sender", default=None)
    p_query.add_argument("--since", default=None)
    p_query.add_argument("--until", default=None)
    p_query.add_argument("--target-only", action="store_true")
    p_query.add_argument(
        "--min-chars",
        type=int,
        default=0,
        help="Minimum stripped character length for matched event content.",
    )
    p_query.add_argument("--context", type=int, default=3)
    p_query.add_argument("--limit", type=int, default=20)
    p_query.add_argument("--json", action="store_true", dest="as_json")

    p_validate = sub.add_parser("validate", help="Verify PersonIR citations against events.jsonl.")
    p_validate.add_argument("--workspace", type=Path, required=True)
    p_validate.add_argument("--ir", type=Path, required=True)
    p_validate.add_argument("--json", action="store_true", dest="as_json")

    p_build = sub.add_parser(
        "build",
        help="Compile validated PersonIR into report and Agent Skill.",
    )
    p_build.add_argument("--workspace", type=Path, required=True)
    p_build.add_argument("--ir", type=Path, required=True)
    p_build.add_argument("--out", type=Path, required=True)

    p_update = sub.add_parser(
        "update",
        help="Incrementally fetch new events past watermark_end and emit delta chunks.",
    )
    p_update.add_argument("--workspace", type=Path, required=True)
    p_update.add_argument("--source", choices=["jsonl", "siwx"], default=None)
    p_update.add_argument("--input", type=Path, default=None)
    p_update.add_argument("--siwx-dir", type=Path, default=None)
    p_update.add_argument("--wxid", default=None)
    p_update.add_argument("--since", default=None)
    p_update.add_argument("--until", default=None)
    p_update.add_argument("--overlap-minutes", type=int, default=60)
    p_update.add_argument("--include-sources", default=None)
    p_update.add_argument("--include-channel", action="append", default=None)
    p_update.add_argument("--exclude-channel", action="append", default=None)
    p_update.add_argument("--min-target-msgs", type=int, default=1)
    p_update.add_argument("--window-before", type=int, default=None)
    p_update.add_argument("--window-after", type=int, default=None)
    p_update.add_argument("--max-gap-minutes", type=int, default=None)
    p_update.add_argument("--max-chunk-chars", type=int, default=None)
    p_update.add_argument("--max-chunk-events", type=int, default=None)
    p_update.add_argument("--min-target-chars", type=int, default=None)
    p_update.add_argument("--burst-gap-minutes", type=int, default=None)
    p_update.add_argument("--recent-days", type=int, default=None)
    p_update.add_argument("--recent-min-target-chars", type=int, default=None)
    p_update.add_argument(
        "--compact-events",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    p_update.add_argument("--delta-label", default=None)
    p_update.add_argument("--json", action="store_true", dest="as_json")

    p_diff = sub.add_parser(
        "diff",
        help="Compare two PersonIR snapshots and generate a semantic changelog.",
    )
    p_diff.add_argument("--old", type=Path, required=True)
    p_diff.add_argument("--new", type=Path, required=True)
    p_diff.add_argument("--workspace", type=Path, default=None)
    p_diff.add_argument("--out", type=Path, default=None)
    p_diff.add_argument("--json", action="store_true", dest="as_json")

    register_topic_subcommands(sub)

    return parser


def _cmd_people(args: argparse.Namespace) -> int:
    """List candidate contacts in a SIWX directory as JSON or formatted table."""
    acc_dir = resolve_account_dir(args.siwx_dir)
    candidates = find_people(acc_dir, query=args.query, limit=args.limit)
    if args.as_json:
        payload = {
            "account": acc_dir.name,
            "candidates": [c.model_dump(mode="json") for c in candidates],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"Account: {acc_dir.name} ({len(candidates)} candidates)")
    for cand in candidates:
        dm_flag = "DM" if cand.has_direct_chat else "-"
        self_flag = " [self]" if cand.is_self else ""
        print(
            f"- {cand.display_name} ({cand.wxid}){self_flag} | "
            f"groups={cand.shared_group_count}, dm={dm_flag}, moments={cand.moments_count}"
        )
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    """Execute the extract subcommand and print a workspace summary."""
    focus_topics = [t.strip() for t in args.focus.split(",") if t.strip()] if args.focus else []
    adapter: SourceAdapter
    person_name = args.name

    if args.source == "jsonl":
        if args.input is None or not person_name:
            print("Error: --input and --name are required when --source jsonl.", file=sys.stderr)
            return 2
        adapter = JSONLAdapter(args.input)
        config_sources: list[SourceType] = ["group_chat", "direct_chat", "moments"]
    else:
        if args.siwx_dir is None or not args.wxid:
            print("Error: --siwx-dir and --wxid are required when --source siwx.", file=sys.stderr)
            return 2
        raw_sources = [s.strip() for s in args.include_sources.split(",") if s.strip()]
        invalid = [s for s in raw_sources if s not in _VALID_SOURCES]
        if invalid:
            print(f"Error: invalid --include-sources: {', '.join(invalid)}", file=sys.stderr)
            return 2
        include_sources = {cast(SourceType, s) for s in raw_sources}
        config_sources = sorted(include_sources)

        if not person_name:
            matches = find_people(args.siwx_dir, query=args.wxid, limit=50)
            person_name = next((c.display_name for c in matches if c.wxid == args.wxid), args.wxid)

        adapter = SIWXAdapter(
            siwx_path=args.siwx_dir,
            target_wxid=args.wxid,
            include_sources=include_sources,
            since=_parse_optional_datetime(args.since),
            until=_parse_optional_datetime(args.until),
            include_channels=args.include_channel,
            exclude_channels=args.exclude_channel,
            min_target_msgs=args.min_target_msgs,
        )

    extract_config = ExtractConfig(
        source=args.source,
        input_path=str(args.input) if args.input is not None else None,
        siwx_dir=str(args.siwx_dir) if args.siwx_dir is not None else None,
        wxid=args.wxid,
        include_sources=config_sources,
        include_channels=list(args.include_channel),
        exclude_channels=list(args.exclude_channel),
        min_target_msgs=args.min_target_msgs,
        window_before=args.window_before,
        window_after=args.window_after,
        max_gap_minutes=args.max_gap_minutes,
        max_chunk_chars=args.max_chunk_chars,
        max_chunk_events=args.max_chunk_events,
        min_target_chars=args.min_target_chars,
        burst_gap_minutes=args.burst_gap_minutes,
        recent_days=args.recent_days,
        recent_min_target_chars=args.recent_min_target_chars,
        compact_events=bool(args.compact_events),
    )

    manifest = run_extract(
        adapter=adapter,
        person_slug=args.slug,
        person_name=person_name,
        workspace_dir=args.out,
        focus_topics=focus_topics,
        window_before=args.window_before,
        window_after=args.window_after,
        max_gap_minutes=args.max_gap_minutes,
        max_chunk_chars=args.max_chunk_chars,
        max_chunk_events=args.max_chunk_events,
        min_target_chars=args.min_target_chars,
        burst_gap_minutes=args.burst_gap_minutes,
        recent_days=args.recent_days,
        recent_min_target_chars=args.recent_min_target_chars,
        compact_events=args.compact_events,
        extract_config=extract_config,
    )
    print(
        f"Extracted workspace '{args.out}': total={manifest.total_events}, "
        f"sliced={manifest.sliced_events}, target={manifest.target_events}, "
        f"chunks={manifest.chunk_count}"
    )
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    """Execute the query subcommand and render either JSON or compact text."""
    try:
        results = query_events(
            workspace_dir=args.workspace,
            event_id=args.event_id,
            keyword=args.keyword,
            source_type=args.source_type,
            channel=args.channel,
            sender=args.sender,
            since=_parse_optional_datetime(args.since),
            until=_parse_optional_datetime(args.until),
            target_only=args.target_only,
            min_chars=args.min_chars,
            context_window=args.context,
            limit=args.limit,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if not results:
        print("No matching events.")
        return 0

    for item in results:
        ev = item["event"]
        mark = "[★] " if ev["is_target"] else ""
        print(
            f"[{ev['event_id']}] {ev['timestamp']} ({ev['source_type']} / {ev['channel_name']}) "
            f"{mark}{ev['sender_name']}: {ev['content']}"
        )
        if "reply_parent" in item:
            p = item["reply_parent"]
            print(f"  ↳ reply_parent [{p['event_id']}] {p['sender_name']}: {p['content']}")
        for ctx in item.get("context", []):
            ctx_mark = "[★] " if ctx["is_target"] else ""
            prefix = "  *" if ctx["event_id"] == ev["event_id"] else "   "
            print(f"{prefix} [{ctx['event_id']}] {ctx_mark}{ctx['sender_name']}: {ctx['content']}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    """Execute the validate subcommand and return non-zero on validation errors."""
    report = validate_person_ir(args.ir, args.workspace / "events.jsonl")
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


def _cmd_build(args: argparse.Namespace) -> int:
    """Execute the build subcommand and print output artifact paths."""
    try:
        result = build_artifacts(args.workspace, args.ir, args.out)
    except ValueError as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"Built report={result.report_path}, skill={result.skill_dir} "
        f"(SKILL.md={result.skill_md_lines} lines, cited={result.cited_evidence_count})"
    )
    return 0


def _resolve_updated_extract_config(
    args: argparse.Namespace,
    cfg: ExtractConfig | None,
    *,
    source: str,
    input_path: Path | None,
    siwx_dir: Path | None,
    wxid: str | None,
    include_sources: list[SourceType],
    include_channels: list[str],
    exclude_channels: list[str],
) -> ExtractConfig:
    """Merge CLI overrides with persisted ExtractConfig for subsequent incremental runs."""

    def _pick_int(override: int | None, attr: str, default: int) -> int:
        if override is not None:
            return override
        return int(getattr(cfg, attr)) if cfg is not None else default

    return ExtractConfig(
        source=cast(Literal["jsonl", "siwx"], source),
        input_path=str(input_path) if input_path is not None else None,
        siwx_dir=str(siwx_dir) if siwx_dir is not None else None,
        wxid=wxid,
        include_sources=include_sources,
        include_channels=include_channels,
        exclude_channels=exclude_channels,
        min_target_msgs=cfg.min_target_msgs if cfg else args.min_target_msgs,
        window_before=_pick_int(args.window_before, "window_before", 2),
        window_after=_pick_int(args.window_after, "window_after", 2),
        max_gap_minutes=_pick_int(args.max_gap_minutes, "max_gap_minutes", 30),
        max_chunk_chars=_pick_int(args.max_chunk_chars, "max_chunk_chars", 8000),
        max_chunk_events=_pick_int(args.max_chunk_events, "max_chunk_events", 80),
        min_target_chars=_pick_int(args.min_target_chars, "min_target_chars", 0),
        burst_gap_minutes=_pick_int(args.burst_gap_minutes, "burst_gap_minutes", 3),
        recent_days=_pick_int(args.recent_days, "recent_days", 0),
        recent_min_target_chars=_pick_int(
            args.recent_min_target_chars, "recent_min_target_chars", 0
        ),
        compact_events=(
            args.compact_events
            if args.compact_events is not None
            else (cfg.compact_events if cfg else False)
        ),
    )


def _cmd_update(args: argparse.Namespace) -> int:
    """Execute the watermark-based incremental update subcommand."""
    try:
        manifest = load_manifest(args.workspace)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    cfg = manifest.extract_config
    source = args.source or (cfg.source if cfg is not None else None)
    if source is None:
        print(
            "Error: --source is required for legacy workspaces without saved extract_config.",
            file=sys.stderr,
        )
        return 2

    fetch_since = _parse_optional_datetime(args.since)
    if fetch_since is None and manifest.watermark_end is not None:
        fetch_since = manifest.watermark_end - timedelta(minutes=max(0, args.overlap_minutes))
    fetch_until = _parse_optional_datetime(args.until)

    adapter: SourceAdapter
    updated_cfg: ExtractConfig

    if source == "jsonl":
        input_path = args.input or (Path(cfg.input_path) if cfg and cfg.input_path else None)
        if input_path is None:
            print("Error: --input is required when updating from --source jsonl.", file=sys.stderr)
            return 2
        adapter = JSONLAdapter(input_path)
        config_sources: list[SourceType] = (
            list(cfg.include_sources)
            if cfg is not None
            else ["group_chat", "direct_chat", "moments"]
        )
        updated_cfg = _resolve_updated_extract_config(
            args,
            cfg,
            source="jsonl",
            input_path=input_path,
            siwx_dir=None,
            wxid=cfg.wxid if cfg else None,
            include_sources=config_sources,
            include_channels=cfg.include_channels if cfg else [],
            exclude_channels=cfg.exclude_channels if cfg else [],
        )
    else:
        siwx_dir = args.siwx_dir or (Path(cfg.siwx_dir) if cfg and cfg.siwx_dir else None)
        wxid = args.wxid or (
            cfg.wxid
            if cfg and cfg.wxid
            else (manifest.canonical_ids[0] if manifest.canonical_ids else None)
        )
        if siwx_dir is None or not wxid:
            print(
                "Error: --siwx-dir and --wxid are required when updating from --source siwx.",
                file=sys.stderr,
            )
            return 2

        if args.include_sources is not None:
            raw_sources = [s.strip() for s in args.include_sources.split(",") if s.strip()]
            invalid = [s for s in raw_sources if s not in _VALID_SOURCES]
            if invalid:
                print(f"Error: invalid --include-sources: {', '.join(invalid)}", file=sys.stderr)
                return 2
            include_sources = {cast(SourceType, s) for s in raw_sources}
        elif cfg is not None:
            include_sources = set(cfg.include_sources)
        else:
            include_sources = {"group_chat", "direct_chat", "moments"}

        include_channels = (
            list(args.include_channel)
            if args.include_channel is not None
            else (list(cfg.include_channels) if cfg else [])
        )
        exclude_channels = (
            list(args.exclude_channel)
            if args.exclude_channel is not None
            else (list(cfg.exclude_channels) if cfg else [])
        )

        adapter = SIWXAdapter(
            siwx_path=siwx_dir,
            target_wxid=wxid,
            include_sources=include_sources,
            since=fetch_since,
            until=fetch_until,
            include_channels=include_channels,
            exclude_channels=exclude_channels,
            min_target_msgs=args.min_target_msgs,
        )
        updated_cfg = _resolve_updated_extract_config(
            args,
            cfg,
            source="siwx",
            input_path=None,
            siwx_dir=siwx_dir,
            wxid=wxid,
            include_sources=sorted(include_sources),
            include_channels=include_channels,
            exclude_channels=exclude_channels,
        )

    try:
        result = run_update(
            workspace_dir=args.workspace,
            adapter=adapter,
            overlap_minutes=args.overlap_minutes,
            window_before=args.window_before,
            window_after=args.window_after,
            max_gap_minutes=args.max_gap_minutes,
            max_chunk_chars=args.max_chunk_chars,
            max_chunk_events=args.max_chunk_events,
            min_target_chars=args.min_target_chars,
            burst_gap_minutes=args.burst_gap_minutes,
            recent_days=args.recent_days,
            recent_min_target_chars=args.recent_min_target_chars,
            compact_events=args.compact_events,
            delta_label=args.delta_label,
            extract_config_update=updated_cfg,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Update failed: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(result.model_dump_json(indent=2))
        return 0

    if result.up_to_date or result.record is None:
        print(
            f"Workspace '{args.workspace}' is already up to date "
            f"(watermark={result.manifest.watermark_end})."
        )
        return 0

    rec = result.record
    print(
        f"Updated workspace '{args.workspace}' ({rec.delta_id}): "
        f"added={rec.added_events}, added_target={rec.added_target_events}, "
        f"delta_sliced={rec.delta_sliced_events}, delta_chunks={rec.delta_chunk_count}, "
        f"watermark={rec.new_watermark}, delta_dir={result.delta_dir}"
    )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    """Compare two PersonIR JSON snapshots and emit JSON or Markdown changelog."""
    try:
        diff = diff_person_ir_files(args.old, args.new)
        event_index = (
            load_events_index(args.workspace / "events.jsonl")
            if args.workspace is not None and not args.as_json
            else None
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Diff failed: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        payload = diff.model_dump_json(indent=2)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload + "\n", encoding="utf-8")
        print(payload)
        return 0

    changelog = render_changelog_markdown(diff, event_index=event_index)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(changelog, encoding="utf-8")
        print(
            f"Wrote changelog={args.out} ({diff.old_snapshot_date} -> {diff.new_snapshot_date}, "
            f"has_changes={diff.has_changes})"
        )
    else:
        print(changelog)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, configure logging, and dispatch to the requested subcommand."""
    configure_logging()
    parser = _build_parser()
    args = parser.parse_args(argv)

    handler = getattr(args, "_handler", None)
    if handler is not None:
        return handler(args)

    handlers = {
        "people": _cmd_people,
        "extract": _cmd_extract,
        "update": _cmd_update,
        "query": _cmd_query,
        "validate": _cmd_validate,
        "build": _cmd_build,
        "diff": _cmd_diff,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
