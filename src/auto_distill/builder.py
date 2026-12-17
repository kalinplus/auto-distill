"""Deterministic dual-artifact compiler from validated PersonIR to report and Agent Skill.

Hydrates every cited evidence_id directly from workspace/events.jsonl so verbatim quotes,
timestamps, and source channels in report.md and skill/<slug>/ match canonical records.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from auto_distill.models import Event, PersonIR
from auto_distill.validator import validate_person_ir
from auto_distill.workspace import load_events_index

logger = logging.getLogger(__name__)

_EXPERIENCE_LABELS = {
    "place": "地点与旅行",
    "product_tool": "产品与工具",
    "media_book": "书影音与内容",
    "food_lifestyle": "饮食与生活方式",
    "other": "其他体验",
}

_CONFLICT_LABELS = {
    "cross_context": "跨场景反差",
    "temporal_shift": "时间演变",
    "tension": "内在张力",
}

_LEVEL_LABELS = {
    "verbatim": "原话",
    "artifact": "文本留存",
    "inference": "归纳推断",
}


class BuildResult(BaseModel):
    """Paths and summary metrics produced by build_artifacts."""

    report_path: Path
    skill_dir: Path
    skill_md_path: Path
    skill_md_lines: int
    cited_evidence_count: int


def _inline_citations(evidence_ids: list[str], event_index: dict[str, Event]) -> str:
    """Format compact inline citations with ID, date, and source channel."""
    parts: list[str] = []
    for eid in evidence_ids:
        ev = event_index[eid]
        parts.append(f"`[{eid} · {ev.timestamp.strftime('%Y-%m-%d')} · {ev.channel_name}]`")
    return " ".join(parts)


def _quote_lines(evidence_ids: list[str], event_index: dict[str, Event]) -> list[str]:
    """Render hydrated verbatim quote lines directly from source events."""
    lines: list[str] = []
    for eid in evidence_ids:
        ev = event_index[eid]
        date_str = ev.timestamp.strftime("%Y-%m-%d %H:%M")
        body = ev.content.replace("\n", " ").strip()
        lines.append(f"  > **[{eid}]** {date_str} · {ev.channel_name} · {ev.sender_name}：{body}")
        if ev.reply_to_id and ev.reply_to_id in event_index:
            parent = event_index[ev.reply_to_id]
            p_body = parent.content.replace("\n", " ").strip()
            lines.append(f"  > ↳ 回复 `[{parent.event_id}]` {parent.sender_name}：{p_body[:100]}")
    return lines


def _collect_unique_cited_ids(ir: PersonIR) -> list[str]:
    """Collect all unique cited evidence IDs in deterministic sorted order."""
    ids: set[str] = set()
    for item in ir.biography:
        ids.update(item.evidence_ids)
    for item in ir.experiences:
        ids.update(item.evidence_ids)
    for principle in ir.values:
        for sample in principle.decision_samples:
            ids.update(sample.evidence_ids)
    for quote in ir.voice.sample_quotes:
        ids.update(quote.evidence_ids)
    for conflict in ir.conflicts:
        ids.update(conflict.side_a_evidence_ids)
        ids.update(conflict.side_b_evidence_ids)
    for section in ir.focus_sections:
        for finding in section.findings:
            ids.update(finding.evidence_ids)
    return sorted(ids)


def _render_report(ir: PersonIR, event_index: dict[str, Event], cited_ids: list[str]) -> str:
    """Render the human-readable deep profile report with hydrated verbatim evidence."""
    source_types = sorted({event_index[eid].source_type for eid in cited_ids})
    aliases_str = "、".join(ir.aliases) if ir.aliases else "无"
    focus_str = "、".join(ir.focus_topics) if ir.focus_topics else "无（全维度通用蒸馏）"

    lines: list[str] = [
        f"# 人物深度观察档案：{ir.display_name}",
        "",
        "| 字段 | 内容 |",
        "| :--- | :--- |",
        f"| 标识 / Slug | `{ir.slug}` |",
        f"| 常用称呼 / 别名 | {aliases_str} |",
        f"| 数据快照截止 | {ir.snapshot_date} |",
        f"| 引用原始证据数 | {len(cited_ids)} 条 |",
        f"| 覆盖来源类型 | {', '.join(source_types) if source_types else '无'} |",
        f"| 专题放大镜 (`focus_topics`) | {focus_str} |",
        "",
        "> **客观边界声明**：本档案基于截止快照日期前可观测到的历史发言与动态整理，"
        "坚持重事实、轻主观标签，仅代表已留存样本中的行为与表达特征，不构成对本人的全面评判。",
        "",
        "## 一、一句话概览",
        "",
        ir.one_line_summary,
        "",
        "## 二、个人经历与时间线",
        "",
    ]

    if not ir.biography:
        lines.append("- 暂无可核实的个人经历条目。")
    for entry in ir.biography:
        lvl = _LEVEL_LABELS[entry.evidence_level]
        cites = _inline_citations(entry.evidence_ids, event_index)
        lines.append(f"- **[{entry.period} · {entry.category}]**（{lvl}）{entry.statement} {cites}")
        if entry.context_note:
            lines.append(f"  - 背景补充：{entry.context_note}")
        lines.extend(_quote_lines(entry.evidence_ids, event_index))

    lines.extend(["", "## 三、体验与品味清单", ""])
    if not ir.experiences:
        lines.append("- 暂无具体体验与消费偏好记录。")
    else:
        grouped_exp: dict[str, list] = defaultdict(list)
        for exp in ir.experiences:
            grouped_exp[exp.category].append(exp)
        for cat, items in grouped_exp.items():
            lines.append(f"### {_EXPERIENCE_LABELS.get(cat, cat)}")
            lines.append("")
            for exp in items:
                lvl = _LEVEL_LABELS[exp.evidence_level]
                cites = _inline_citations(exp.evidence_ids, event_index)
                date_part = f"（{exp.date_hint}）" if exp.date_hint else ""
                lines.append(f"- **{exp.item}**{date_part}（{lvl}）：{exp.verdict} {cites}")
                lines.extend(_quote_lines(exp.evidence_ids, event_index))
            lines.append("")

    lines.extend(["## 四、三观与决策样本", ""])
    if not ir.values:
        lines.append("- 暂无明确的决策模式样本。")
    for val in ir.values:
        lines.append(f"### {val.domain}")
        lines.append("")
        lines.append(f"- **核心判断准则**：{val.pattern}")
        if val.anti_patterns:
            lines.append(f"- **明确排斥 / 底线**：{'；'.join(val.anti_patterns)}")
        for sample in val.decision_samples:
            lvl = _LEVEL_LABELS[sample.evidence_level]
            cites = _inline_citations(sample.evidence_ids, event_index)
            lines.append(f"- **决策样本**（{lvl}）：{sample.statement} {cites}")
            lines.extend(_quote_lines(sample.evidence_ids, event_index))
        lines.append("")

    lines.extend(["## 五、表达 DNA 与互动模式", ""])
    lines.append(f"- **整体语调**：{ir.voice.tone_summary}")
    if ir.voice.speech_patterns:
        lines.append(f"- **句式与表达习惯**：{'；'.join(ir.voice.speech_patterns)}")
    if ir.voice.catchphrases:
        lines.append(f"- **高频用语 / 口癖**：{'、'.join(ir.voice.catchphrases)}")
    if ir.voice.interaction_habits:
        lines.append(f"- **互动与反应模式**：{'；'.join(ir.voice.interaction_habits)}")
    lines.append("- **代表性原话样本**：")
    for q in ir.voice.sample_quotes:
        cites = _inline_citations(q.evidence_ids, event_index)
        lines.append(f"  - {q.statement} {cites}")
        lines.extend(_quote_lines(q.evidence_ids, event_index))

    lines.extend(["", "## 六、跨场景反差与矛盾点", ""])
    if not ir.conflicts:
        lines.append("- 现有样本中暂未发现显著的跨场景反差或时间演变矛盾。")
    for conf in ir.conflicts:
        nature_label = _CONFLICT_LABELS.get(conf.nature, conf.nature)
        cites_a = _inline_citations(conf.side_a_evidence_ids, event_index)
        cites_b = _inline_citations(conf.side_b_evidence_ids, event_index)
        lines.append(f"### {conf.topic}（{nature_label}）")
        lines.append("")
        lines.append(f"- **面向 A**：{conf.side_a} {cites_a}")
        lines.extend(_quote_lines(conf.side_a_evidence_ids, event_index))
        lines.append(f"- **面向 B**：{conf.side_b} {cites_b}")
        lines.extend(_quote_lines(conf.side_b_evidence_ids, event_index))
        if conf.note:
            lines.append(f"- **观察注记**：{conf.note}")
        lines.append("")

    if ir.focus_sections:
        lines.extend(["## 七、专题聚焦摘录", ""])
        lines.append(
            "> 本节仅应 `focus_topics` 提高相关话题召回细粒度，保持事实中立，不改变核心人格底稿。"
        )
        lines.append("")
        for sec in ir.focus_sections:
            lines.append(f"### 专题：{sec.topic}")
            lines.append("")
            for finding in sec.findings:
                lvl = _LEVEL_LABELS[finding.evidence_level]
                cites = _inline_citations(finding.evidence_ids, event_index)
                lines.append(f"- （{lvl}）{finding.statement} {cites}")
                lines.extend(_quote_lines(finding.evidence_ids, event_index))
            lines.append("")

    lines.extend(["## 八、诚实边界与数据局限", ""])
    if ir.boundaries.uncovered_domains:
        lines.append(f"- **未覆盖领域**：{'；'.join(ir.boundaries.uncovered_domains)}")
    if ir.boundaries.low_confidence_areas:
        lines.append(f"- **低置信度区域**：{'；'.join(ir.boundaries.low_confidence_areas)}")
    if ir.boundaries.caveats:
        lines.append(f"- **使用注意事项**：{'；'.join(ir.boundaries.caveats)}")

    lines.extend(["", "## 附录：原始证据索引", ""])
    lines.append("| 证据 ID | 时间 | 来源 | 频道 | 发言人 | 原文内容 |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
    for eid in cited_ids:
        ev = event_index[eid]
        body = ev.content.replace("|", "\\|").replace("\n", " ").strip()
        lines.append(
            f"| `{eid}` | {ev.timestamp.strftime('%Y-%m-%d %H:%M')} | {ev.source_type} | "
            f"{ev.channel_name} | {ev.sender_name} | {body} |"
        )

    lines.append("")
    return "\n".join(lines)


def _render_skill_md(ir: PersonIR) -> str:
    """Render a concise progressive-disclosure SKILL.md with 7 operating disciplines."""
    aliases_note = f"（群内/常用称呼：{'、'.join(ir.aliases)}）" if ir.aliases else ""
    value_lines = [f"- **{v.domain}**：{v.pattern}" for v in ir.values]
    anti_all = [ap for v in ir.values for ap in v.anti_patterns]
    anti_lines = [f"- {ap}" for ap in anti_all]
    voice_lines = [f"- 整体基调：{ir.voice.tone_summary}"]
    if ir.voice.speech_patterns:
        voice_lines.append(f"- 表达特征：{'；'.join(ir.voice.speech_patterns)}")
    if ir.voice.catchphrases:
        voice_lines.append(f"- 常见用词：{'、'.join(ir.voice.catchphrases)}")
    if ir.voice.interaction_habits:
        voice_lines.append(f"- 互动习惯：{'；'.join(ir.voice.interaction_habits)}")

    uncovered = (
        "、".join(ir.boundaries.uncovered_domains)
        if ir.boundaries.uncovered_domains
        else "未记录的私人领域"
    )

    lines: list[str] = [
        "---",
        f"name: {ir.slug}",
        (
            f"description: 以「{ir.display_name}」的真实判断框架、经历经验与表达风格"
            f"进行对话或提供建议（数据快照截止 {ir.snapshot_date}）。"
        ),
        "---",
        "",
        f"# {ir.display_name}{aliases_note}",
        "",
        f"> {ir.one_line_summary}",
        "",
        "## 一、核心判断框架与价值取向",
        "",
        *(value_lines or ["- 暂无显式归纳的判断框架，回答时以客观求证为主。"]),
        "",
    ]

    if anti_lines:
        lines.extend(["### 明确底线与反感点", "", *anti_lines, ""])

    lines.extend(
        [
            "## 二、表达与互动风格",
            "",
            *voice_lines,
            "",
            "## 三、按需查阅参考库（Progressive Disclosure）",
            "",
            (
                "- 遇到**具体个人经历、去过的城市、用过的产品/工具或真实决策案例**时，"
                "先读取 `references/casebook.md`。"
            ),
            "- 需要校准**真实说话语气、用词节奏与反驳方式**时，查阅 `references/voice.md`。",
            "- 面对**公开场面与私下讨论可能存在反差**的话题时，查阅 `references/conflicts.md`。",
            "",
            "## 四、七条运行纪律",
            "",
            (
                "1. **原话与推演严格分开**：引用本人真实经历、体验评价或原话时，"
                "必须锚定 `references/casebook.md` 与 `references/voice.md` 中的核实条目；"
                "基于框架做的推演需明确区分。"
            ),
            (
                f"2. **材料未覆盖处坦诚不知**：对于语料未涉及的领域（如：{uncovered}），"
                "直接说明没有相关信息，绝不用通用大模型常识脑补成个人经历。"
            ),
            (
                "3. **重判断框架而非机械学口癖**：先用「核心判断框架」拆解用户问题，"
                "再用自然贴近的语气表达，避免每句话强行堆砌口头禅。"
            ),
            (
                "4. **保留跨场景张力与演变**：尊重 `references/conflicts.md` "
                "中的跨场景反差与时间变化，不把真人洗白或抹平为单一刻板人设。"
            ),
            (
                "5. **保持中性底色，现场碰撞而非迎合**：底稿保持客观中立；"
                "当用户带入个人处境、偏好或挑战意见时，按该人物真实立场直接回应与碰撞，"
                "不无脑附和。"
            ),
            (
                "6. **具体体验追问先查案例库**：被问及具体旅行地、消费品、工具或书影音评价时，"
                "先核对 `references/casebook.md`，未记录的直接答未提及。"
            ),
            (
                f"7. **遵守时间边界**：本技能基于 `{ir.snapshot_date}` 之前的可观测发言构建，"
                "不代表本人此后观点或状态变化。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def _render_casebook(ir: PersonIR, event_index: dict[str, Event]) -> str:
    """Render hydrated biography, experiences, and decision cases for on-demand lookup."""
    lines: list[str] = [f"# {ir.display_name} · 经历、体验与决策案例库", ""]
    lines.extend(["## 个人经历", ""])
    for entry in ir.biography:
        cites = _inline_citations(entry.evidence_ids, event_index)
        lines.append(f"- **[{entry.period} · {entry.category}]** {entry.statement} {cites}")
        lines.extend(_quote_lines(entry.evidence_ids, event_index))

    lines.extend(["", "## 体验与偏好清单", ""])
    for exp in ir.experiences:
        cites = _inline_citations(exp.evidence_ids, event_index)
        cat_label = _EXPERIENCE_LABELS.get(exp.category, exp.category)
        lines.append(f"- **[{cat_label}] {exp.item}**：{exp.verdict} {cites}")
        lines.extend(_quote_lines(exp.evidence_ids, event_index))

    lines.extend(["", "## 典型决策样本", ""])
    for val in ir.values:
        lines.append(f"### {val.domain}")
        lines.append("")
        for sample in val.decision_samples:
            cites = _inline_citations(sample.evidence_ids, event_index)
            lines.append(f"- {sample.statement} {cites}")
            lines.extend(_quote_lines(sample.evidence_ids, event_index))
        lines.append("")

    return "\n".join(lines)


def _render_voice_md(ir: PersonIR, event_index: dict[str, Event]) -> str:
    """Render hydrated verbatim voice samples and speech style guidance."""
    patterns_str = "；".join(ir.voice.speech_patterns) if ir.voice.speech_patterns else "无"
    catch_str = "、".join(ir.voice.catchphrases) if ir.voice.catchphrases else "无"
    habits_str = "；".join(ir.voice.interaction_habits) if ir.voice.interaction_habits else "无"
    lines: list[str] = [
        f"# {ir.display_name} · 原话与表达风格样本",
        "",
        f"- **整体语调**：{ir.voice.tone_summary}",
        f"- **表达规律**：{patterns_str}",
        f"- **常见用词**：{catch_str}",
        f"- **互动习惯**：{habits_str}",
        "",
        "## 核实原话样本",
        "",
    ]
    for q in ir.voice.sample_quotes:
        cites = _inline_citations(q.evidence_ids, event_index)
        lines.append(f"- {q.statement} {cites}")
        lines.extend(_quote_lines(q.evidence_ids, event_index))
    lines.append("")
    return "\n".join(lines)


def _render_conflicts_md(ir: PersonIR, event_index: dict[str, Event]) -> str:
    """Render hydrated cross-context contrasts, temporal shifts, and honest boundaries."""
    lines: list[str] = [f"# {ir.display_name} · 跨场景反差、张力与边界", ""]
    if not ir.conflicts:
        lines.append("- 暂无显式跨场景反差条目。")
    for conf in ir.conflicts:
        nature_label = _CONFLICT_LABELS.get(conf.nature, conf.nature)
        lines.append(f"## {conf.topic}（{nature_label}）")
        lines.append("")
        lines.append(f"- **面向 A**：{conf.side_a}")
        lines.extend(_quote_lines(conf.side_a_evidence_ids, event_index))
        lines.append(f"- **面向 B**：{conf.side_b}")
        lines.extend(_quote_lines(conf.side_b_evidence_ids, event_index))
        if conf.note:
            lines.append(f"- **说明**：{conf.note}")
        lines.append("")

    lines.extend(["## 诚实边界", ""])
    if ir.boundaries.uncovered_domains:
        lines.append(f"- **未覆盖领域**：{'；'.join(ir.boundaries.uncovered_domains)}")
    if ir.boundaries.low_confidence_areas:
        lines.append(f"- **低置信度区域**：{'；'.join(ir.boundaries.low_confidence_areas)}")
    if ir.boundaries.caveats:
        lines.append(f"- **边界备注**：{'；'.join(ir.boundaries.caveats)}")
    lines.append("")
    return "\n".join(lines)


def build_artifacts(workspace_dir: Path, ir_path: Path, output_dir: Path) -> BuildResult:
    """Validate PersonIR and compile report.md plus standard Agent Skill package.

    Args:
        workspace_dir: Workspace directory containing events.jsonl.
        ir_path: Path to validated person_ir.json.
        output_dir: Destination directory where report.md and skill/<slug>/ are written.

    Returns:
        BuildResult containing written paths and SKILL.md line count.

    Raises:
        ValueError: If validation fails so hallucinated or ungrounded IR is never compiled.
    """
    t0 = time.perf_counter()
    events_path = workspace_dir / "events.jsonl"
    report = validate_person_ir(ir_path, events_path)
    if not report.valid:
        details = "; ".join(f"{err.field_path}: {err.message}" for err in report.errors)
        raise ValueError(f"Cannot build artifacts from invalid PersonIR: {details}")

    ir = PersonIR.model_validate_json(ir_path.read_text(encoding="utf-8"))
    event_index = load_events_index(events_path)
    cited_ids = _collect_unique_cited_ids(ir)

    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "report.md"
    report_path.write_text(_render_report(ir, event_index, cited_ids), encoding="utf-8")

    skill_dir = output_dir / "skill" / ir.slug
    refs_dir = skill_dir / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)

    skill_md_text = _render_skill_md(ir)
    skill_md_path = skill_dir / "SKILL.md"
    skill_md_path.write_text(skill_md_text, encoding="utf-8")

    (refs_dir / "casebook.md").write_text(_render_casebook(ir, event_index), encoding="utf-8")
    (refs_dir / "voice.md").write_text(_render_voice_md(ir, event_index), encoding="utf-8")
    (refs_dir / "conflicts.md").write_text(_render_conflicts_md(ir, event_index), encoding="utf-8")

    skill_manifest = {
        "schema_version": ir.schema_version,
        "slug": ir.slug,
        "display_name": ir.display_name,
        "snapshot_date": ir.snapshot_date,
        "built_at": datetime.now(UTC).isoformat(),
        "cited_evidence_count": len(cited_ids),
        "source_types": sorted({event_index[eid].source_type for eid in cited_ids}),
        "focus_topics": ir.focus_topics,
    }
    (skill_dir / "manifest.json").write_text(
        json.dumps(skill_manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    skill_md_lines = len(skill_md_text.splitlines())
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[BUILD] Built report=%s and skill=%s (SKILL.md=%d lines, cited=%d) in %.1f ms",
        report_path,
        skill_dir,
        skill_md_lines,
        len(cited_ids),
        elapsed_ms,
    )
    return BuildResult(
        report_path=report_path,
        skill_dir=skill_dir,
        skill_md_path=skill_md_path,
        skill_md_lines=skill_md_lines,
        cited_evidence_count=len(cited_ids),
    )
