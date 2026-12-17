"""Deterministic dual-artifact compiler from validated TopicIR to report and Skill.

Hydrates every cited evidence_id directly from workspace/events.jsonl so topic_report.md
and the multi-speaker topic-panel Agent Skill remain strictly grounded in source records.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from auto_distill.models import Event
from auto_distill.topic_models import TopicIR
from auto_distill.topic_validator import validate_topic_ir
from auto_distill.workspace import load_events_index

logger = logging.getLogger(__name__)

_LEVEL_LABELS = {
    "verbatim": "原话",
    "artifact": "文本留存",
    "inference": "归纳推断",
}

_DEBATE_STATUS_LABELS = {
    "unresolved": "尚未收敛",
    "converged": "逐步收敛",
    "context_dependent": "取决于场景",
}


class TopicBuildResult(BaseModel):
    """Paths and summary metrics produced by build_topic_artifacts."""

    report_path: Path
    skill_dir: Path
    skill_md_path: Path
    skill_md_lines: int
    cited_evidence_count: int


def _inline_citations(evidence_ids: list[str], event_index: dict[str, Event]) -> str:
    """Format compact inline citations with ID, date, channel, and speaker."""
    parts: list[str] = []
    for eid in evidence_ids:
        ev = event_index[eid]
        parts.append(
            f"`[{eid} · {ev.timestamp.strftime('%Y-%m-%d')} · "
            f"{ev.channel_name} · {ev.sender_name}]`"
        )
    return " ".join(parts)


def _quote_lines(evidence_ids: list[str], event_index: dict[str, Event]) -> list[str]:
    """Render hydrated verbatim quote lines directly from source events."""
    lines: list[str] = []
    for eid in evidence_ids:
        ev = event_index[eid]
        date_str = ev.timestamp.strftime("%Y-%m-%d %H:%M")
        body = ev.content.replace("\n", " ").strip()
        lines.append(
            f"  > **[{eid}]** {date_str} · {ev.channel_name} · {ev.sender_name}：{body}"
        )
        if ev.reply_to_id and ev.reply_to_id in event_index:
            parent = event_index[ev.reply_to_id]
            p_body = parent.content.replace("\n", " ").strip()
            lines.append(
                f"  > ↳ 回复 `[{parent.event_id}]` {parent.sender_name}：{p_body[:100]}"
            )
    return lines


def _collect_unique_cited_ids(ir: TopicIR) -> list[str]:
    """Collect all unique cited evidence IDs in chronological then ID order."""
    ids: set[str] = set()
    for phase in ir.timeline:
        for claim in phase.key_events:
            ids.update(claim.evidence_ids)
    for sp in ir.speakers:
        for claim in sp.claims:
            ids.update(claim.evidence_ids)
        for exp in sp.firsthand_experiences:
            ids.update(exp.evidence_ids)
    for debate in ir.debates:
        ids.update(debate.position_a_evidence_ids)
        ids.update(debate.position_b_evidence_ids)
    for shift in ir.shifts:
        ids.update(shift.earlier_evidence_ids)
        ids.update(shift.later_evidence_ids)
    for claim in ir.consensus:
        ids.update(claim.evidence_ids)
    return sorted(ids)


def _render_topic_report(
    ir: TopicIR,
    event_index: dict[str, Event],
    cited_ids: list[str],
) -> str:
    """Render the neutral, fact-first Topic Evolution & Multi-Speaker Report."""
    source_types = sorted({event_index[eid].source_type for eid in cited_ids})
    kw_str = "、".join(ir.seed_keywords) if ir.seed_keywords else "全量扫描"
    speaker_names = "、".join(sp.speaker_name for sp in ir.speakers)

    lines: list[str] = [
        f"# 话题观点演变与群像档案：{ir.topic_name}",
        "",
        "| 字段 | 内容 |",
        "| :--- | :--- |",
        f"| 标识 / Slug | `{ir.slug}` |",
        f"| 召回种子词 | {kw_str} |",
        f"| 数据快照截止 | {ir.snapshot_date} |",
        f"| 引用原始证据数 | {len(cited_ids)} 条 |",
        f"| 覆盖来源类型 | {', '.join(source_types) if source_types else '无'} |",
        f"| 核心发言人数 | {len(ir.speakers)} 位（{speaker_names}） |",
        "",
        "> **客观边界声明**：本报告基于截止快照日期前可观测到的讨论串与朋友圈整理，"
        "坚持重事实、原话与时间锚点，不替读者预设立场；未发言或未留痕观点不纳入推论。",
        "",
        "## 一、一句话概览",
        "",
        ir.one_line_summary,
        "",
        "## 二、观点随时间的演变",
        "",
    ]

    for phase in ir.timeline:
        lines.append(f"### {phase.period} · {phase.phase_title}")
        lines.append("")
        lines.append(phase.summary)
        lines.append("")
        for ev_claim in phase.key_events:
            lvl = _LEVEL_LABELS[ev_claim.evidence_level]
            cites = _inline_citations(ev_claim.evidence_ids, event_index)
            lines.append(f"- （{lvl}）{ev_claim.statement} {cites}")
            lines.extend(_quote_lines(ev_claim.evidence_ids, event_index))
        if phase.shift_note:
            lines.append(f"- **阶段转折说明**：{phase.shift_note}")
        lines.append("")

    lines.extend(["## 三、核心发言人立场与一手体验", ""])
    for sp in ir.speakers:
        lines.append(f"### {sp.speaker_name}（`{sp.speaker_id}`）")
        lines.append("")
        lines.append(f"- **立场概括**：{sp.stance_summary}")
        if sp.evolution_note:
            lines.append(f"- **变化轨迹**：{sp.evolution_note}")
        for claim in sp.claims:
            lvl = _LEVEL_LABELS[claim.evidence_level]
            cites = _inline_citations(claim.evidence_ids, event_index)
            lines.append(f"- **核心观点**（{lvl}）：{claim.statement} {cites}")
            lines.extend(_quote_lines(claim.evidence_ids, event_index))
        for exp in sp.firsthand_experiences:
            lvl = _LEVEL_LABELS[exp.evidence_level]
            cites = _inline_citations(exp.evidence_ids, event_index)
            lines.append(f"- **一手体验**（{lvl}）：{exp.statement} {cites}")
            lines.extend(_quote_lines(exp.evidence_ids, event_index))
        lines.append("")

    lines.extend(["## 四、个人立场演变与改口记录", ""])
    if not ir.shifts:
        lines.append("- 现有跨时段样本中暂未发现同一人前后立场发生明显转向。")
    for sh in ir.shifts:
        cites_a = _inline_citations(sh.earlier_evidence_ids, event_index)
        cites_b = _inline_citations(sh.later_evidence_ids, event_index)
        lines.append(f"### {sh.speaker_name}（`{sh.speaker_id}`）")
        lines.append("")
        lines.append(f"- **早期（{sh.earlier_period}）**：{sh.earlier_stance} {cites_a}")
        lines.extend(_quote_lines(sh.earlier_evidence_ids, event_index))
        lines.append(f"- **后期（{sh.later_period}）**：{sh.later_stance} {cites_b}")
        lines.extend(_quote_lines(sh.later_evidence_ids, event_index))
        if sh.trigger_note:
            lines.append(f"- **变化触发因素**：{sh.trigger_note}")
        lines.append("")

    lines.extend(["## 五、核心分歧与辩论焦点", ""])
    if not ir.debates:
        lines.append("- 样本内暂无显式正反交锋记录。")
    for db in ir.debates:
        status_label = _DEBATE_STATUS_LABELS.get(db.status, db.status)
        cites_a = _inline_citations(db.position_a_evidence_ids, event_index)
        cites_b = _inline_citations(db.position_b_evidence_ids, event_index)
        lines.append(f"### {db.question}（{status_label}）")
        lines.append("")
        lines.append(f"- **观点 A**：{db.position_a} {cites_a}")
        lines.extend(_quote_lines(db.position_a_evidence_ids, event_index))
        lines.append(f"- **观点 B**：{db.position_b} {cites_b}")
        lines.extend(_quote_lines(db.position_b_evidence_ids, event_index))
        if db.note:
            lines.append(f"- **分歧观察**：{db.note}")
        lines.append("")

    lines.extend(["## 六、阶段性共识", ""])
    if not ir.consensus:
        lines.append("- 暂无跨多人确认的共识条目。")
    for con in ir.consensus:
        lvl = _LEVEL_LABELS[con.evidence_level]
        cites = _inline_citations(con.evidence_ids, event_index)
        lines.append(f"- （{lvl}）{con.statement} {cites}")
        lines.extend(_quote_lines(con.evidence_ids, event_index))

    lines.extend(["", "## 七、诚实边界与数据局限", ""])
    if ir.boundaries.uncovered_domains:
        lines.append(f"- **未覆盖子话题**：{'；'.join(ir.boundaries.uncovered_domains)}")
    if ir.boundaries.low_confidence_areas:
        lines.append(f"- **低置信度区域**：{'；'.join(ir.boundaries.low_confidence_areas)}")
    if ir.boundaries.caveats:
        lines.append(f"- **数据与样本局限**：{'；'.join(ir.boundaries.caveats)}")

    lines.extend(["", "## 附录：原始证据索引", ""])
    lines.append("| 证据 ID | 时间 | 来源 | 频道 | 发言人 | 原文内容 |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
    ordered_ids = sorted(cited_ids, key=lambda eid: (event_index[eid].timestamp, eid))
    for eid in ordered_ids:
        ev = event_index[eid]
        body = ev.content.replace("|", "\\|").replace("\n", " ").strip()
        lines.append(
            f"| `{eid}` | {ev.timestamp.strftime('%Y-%m-%d %H:%M')} | {ev.source_type} | "
            f"{ev.channel_name} | {ev.sender_name} | {body} |"
        )
    lines.append("")
    return "\n".join(lines)


def _render_topic_skill_md(ir: TopicIR) -> str:
    """Render concise progressive-disclosure SKILL.md for a multi-speaker topic panel."""
    phase_lines = [f"- **{p.period}（{p.phase_title}）**：{p.summary}" for p in ir.timeline]
    speaker_lines = [
        f"- **{sp.speaker_name}（`{sp.speaker_id}`）**：{sp.stance_summary}" for sp in ir.speakers
    ]
    uncovered = (
        "、".join(ir.boundaries.uncovered_domains)
        if ir.boundaries.uncovered_domains
        else "语料未涉及的子话题"
    )
    lines: list[str] = [
        "---",
        f"name: {ir.slug}",
        (
            f"description: 围绕「{ir.topic_name}」调取多位真实讨论者的观点演变、一手体验与"
            f"分歧立场进行圆桌推演（数据快照截止 {ir.snapshot_date}）。"
        ),
        "---",
        "",
        f"# 话题智囊圆桌：{ir.topic_name}",
        "",
        f"> {ir.one_line_summary}",
        "",
        "## 一、时间线脉络",
        "",
        *phase_lines,
        "",
        "## 二、核心发言人立场谱系",
        "",
        *speaker_lines,
        "",
        "## 三、按需查阅参考库（Progressive Disclosure）",
        "",
        "- 追问**某阶段具体发生了什么、时间节点转折**时，读取 `references/timeline.md`。",
        "- 追问**某位发言人的原话、一手体验与改口细节**时，读取 `references/speakers.md`。",
        "- 需要**对比不同派系观点冲突或查看阶段共识**时，读取 `references/debates.md`。",
        "",
        "## 四、七条运行纪律",
        "",
        (
            "1. **严禁张冠李戴**：引用任何观点、一手体验或原话时，"
            "必须严格归属到 `references/speakers.md` 中的对应发言人，绝不把 A 的话安在 B 头上。"
        ),
        (
            "2. **原话与推演严格分开**：真实原话与已验证体验须标注来源；"
            "基于各人既定立场对新问题做的推演必须明确标注为推演。"
        ),
        (
            f"3. **材料未覆盖处坦诚不知**：对语料未涉及的子话题（如：{uncovered}），"
            "直接说明样本未覆盖，不替群友脑补立场。"
        ),
        (
            "4. **保留分歧，不强行和稀泥**：面对未收敛的争论，按 `references/debates.md` "
            "并行呈现正反双方逻辑与适用前提，而不是捏造单一正确结论。"
        ),
        (
            "5. **显式追踪时间变化**：当某人在早期与后期观点不同，"
            "按对应时间阶段说明其转变及触发因素。"
        ),
        (
            "6. **结合用户偏好的现场碰撞**：当用户提出自身需求、约束或倾向时，"
            "调取最相关的几方立场与一手经验现场对照建议，不无脑迎合。"
        ),
        (
            f"7. **遵守时间边界**：本技能基于 `{ir.snapshot_date}` 之前的可观测记录构建，"
            "不代表各发言人此后最新的立场变化。"
        ),
        "",
    ]
    return "\n".join(lines)


def _render_timeline_ref(ir: TopicIR, event_index: dict[str, Event]) -> str:
    """Render hydrated chronological phases for on-demand lookup."""
    lines = [f"# {ir.topic_name} · 时间线与关键节点", ""]
    for p in ir.timeline:
        lines.extend([f"## {p.period} · {p.phase_title}", "", p.summary, ""])
        for claim in p.key_events:
            cites = _inline_citations(claim.evidence_ids, event_index)
            lines.append(f"- {claim.statement} {cites}")
            lines.extend(_quote_lines(claim.evidence_ids, event_index))
        if p.shift_note:
            lines.append(f"- **转折**：{p.shift_note}")
        lines.append("")
    return "\n".join(lines)


def _render_speakers_ref(ir: TopicIR, event_index: dict[str, Event]) -> str:
    """Render hydrated per-speaker stances, firsthand experiences, and shifts."""
    lines = [f"# {ir.topic_name} · 发言人立场、体验与演变", ""]
    for sp in ir.speakers:
        lines.extend(
            [
                f"## {sp.speaker_name}（`{sp.speaker_id}`）",
                "",
                f"- **立场概括**：{sp.stance_summary}",
            ]
        )
        if sp.evolution_note:
            lines.append(f"- **变化轨迹**：{sp.evolution_note}")
        for claim in sp.claims:
            cites = _inline_citations(claim.evidence_ids, event_index)
            lines.append(f"- **核心论点**：{claim.statement} {cites}")
            lines.extend(_quote_lines(claim.evidence_ids, event_index))
        for exp in sp.firsthand_experiences:
            cites = _inline_citations(exp.evidence_ids, event_index)
            lines.append(f"- **一手体验**：{exp.statement} {cites}")
            lines.extend(_quote_lines(exp.evidence_ids, event_index))
        lines.append("")

    if ir.shifts:
        lines.extend(["## 个人前后转向对照", ""])
        for sh in ir.shifts:
            lines.append(f"### {sh.speaker_name}（`{sh.speaker_id}`）")
            lines.append(f"- **早期（{sh.earlier_period}）**：{sh.earlier_stance}")
            lines.extend(_quote_lines(sh.earlier_evidence_ids, event_index))
            lines.append(f"- **后期（{sh.later_period}）**：{sh.later_stance}")
            lines.extend(_quote_lines(sh.later_evidence_ids, event_index))
            if sh.trigger_note:
                lines.append(f"- **触发因素**：{sh.trigger_note}")
            lines.append("")
    return "\n".join(lines)


def _render_debates_ref(ir: TopicIR, event_index: dict[str, Event]) -> str:
    """Render hydrated debates, consensus, and honest boundaries."""
    lines = [f"# {ir.topic_name} · 分歧焦点、共识与边界", ""]
    for db in ir.debates:
        status_label = _DEBATE_STATUS_LABELS.get(db.status, db.status)
        lines.extend([f"## {db.question}（{status_label}）", ""])
        lines.append(f"- **观点 A**：{db.position_a}")
        lines.extend(_quote_lines(db.position_a_evidence_ids, event_index))
        lines.append(f"- **观点 B**：{db.position_b}")
        lines.extend(_quote_lines(db.position_b_evidence_ids, event_index))
        if db.note:
            lines.append(f"- **说明**：{db.note}")
        lines.append("")

    lines.extend(["## 阶段性共识", ""])
    for con in ir.consensus:
        cites = _inline_citations(con.evidence_ids, event_index)
        lines.append(f"- {con.statement} {cites}")
        lines.extend(_quote_lines(con.evidence_ids, event_index))

    lines.extend(["", "## 诚实边界", ""])
    if ir.boundaries.uncovered_domains:
        lines.append(f"- **未覆盖**：{'；'.join(ir.boundaries.uncovered_domains)}")
    if ir.boundaries.low_confidence_areas:
        lines.append(f"- **低置信度**：{'；'.join(ir.boundaries.low_confidence_areas)}")
    if ir.boundaries.caveats:
        lines.append(f"- **局限说明**：{'；'.join(ir.boundaries.caveats)}")
    lines.append("")
    return "\n".join(lines)


def build_topic_artifacts(
    workspace_dir: Path,
    ir_path: Path,
    output_dir: Path,
) -> TopicBuildResult:
    """Validate TopicIR and compile topic_report.md plus multi-speaker Agent Skill."""
    t0 = time.perf_counter()
    events_path = workspace_dir / "events.jsonl"
    report = validate_topic_ir(ir_path, events_path)
    if not report.valid:
        details = "; ".join(f"{err.field_path}: {err.message}" for err in report.errors)
        raise ValueError(f"Cannot build topic artifacts from invalid TopicIR: {details}")

    ir = TopicIR.model_validate_json(ir_path.read_text(encoding="utf-8"))
    event_index = load_events_index(events_path)
    cited_ids = _collect_unique_cited_ids(ir)

    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "topic_report.md"
    report_path.write_text(_render_topic_report(ir, event_index, cited_ids), encoding="utf-8")

    skill_dir = output_dir / "skill" / ir.slug
    refs_dir = skill_dir / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)

    skill_md_text = _render_topic_skill_md(ir)
    skill_md_path = skill_dir / "SKILL.md"
    skill_md_path.write_text(skill_md_text, encoding="utf-8")

    (refs_dir / "timeline.md").write_text(_render_timeline_ref(ir, event_index), encoding="utf-8")
    (refs_dir / "speakers.md").write_text(_render_speakers_ref(ir, event_index), encoding="utf-8")
    (refs_dir / "debates.md").write_text(_render_debates_ref(ir, event_index), encoding="utf-8")

    manifest = {
        "schema_version": ir.schema_version,
        "mode": "topic",
        "slug": ir.slug,
        "topic_name": ir.topic_name,
        "seed_keywords": ir.seed_keywords,
        "snapshot_date": ir.snapshot_date,
        "built_at": datetime.now(UTC).isoformat(),
        "cited_evidence_count": len(cited_ids),
        "speaker_count": len(ir.speakers),
        "source_types": sorted({event_index[eid].source_type for eid in cited_ids}),
    }
    (skill_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    skill_md_lines = len(skill_md_text.splitlines())
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[TOPIC-BUILD] Built report=%s and skill=%s (SKILL.md=%d lines, cited=%d) in %.1f ms",
        report_path,
        skill_dir,
        skill_md_lines,
        len(cited_ids),
        elapsed_ms,
    )
    return TopicBuildResult(
        report_path=report_path,
        skill_dir=skill_dir,
        skill_md_path=skill_md_path,
        skill_md_lines=skill_md_lines,
        cited_evidence_count=len(cited_ids),
    )
