# Topic Distill Playbook & `TopicIR` Schema Reference

## 1. 启发式扩词策略（Seed Keyword Expansion）

面对微信群聊的口语化与碎片化，建议从 4 个维度凑齐 8–20 个高召回词（宁可略宽再靠讨论串过滤，也不要过窄漏掉关键争论），并配合「微对话窗 + 两轮扩词」使用：

| 维度 | 示例（以「AI Coding 工具」为例） | 语法提示 |
| :--- | :--- | :--- |
| 核心词 & 中英别名 | `AI编程,AI写代码,vibe coding` | 普通子串大小写不敏感 |
| 具体产品/模型名 | `cursor,claude code,codex,windsurf,copilot,cline` | 覆盖群友不提大概念直接聊工具的发言 |
| 场景动词/吐槽黑话 | `补全,重构,幻觉,写单测,降智,上下文炸了` | 带 `{m,n}` 逗号的 `re:` 正则（如 `re:(cursor\|claude).{0,15}贵`）请用 `--keyword` 或 `--keywords-file` 传入，避免被 `--keywords` 按逗号切碎 |
| 关键人物/事件锚点 | 从 `query` 首轮发现的代号、项目名或某次大讨论日期 | 发现新词后用 `query --keyword` 补捞 |

### 微对话窗与两轮扩词（Two-Pass Query Expansion）

- **微对话窗（Micro-turn Window）**：`topic extract` 默认把同一会话、`--match-window-minutes 3` 分钟内连续 `--match-window-events 3` 条非噪声聊天拼接后做 `re:` 正则匹配（自动跳过 `[图片]`、`哈哈` 等噪声占位），并仅对命中片段的首尾消息打标 `match_mode="window"`，避免误标中间插话。
- **Pass 1 → Pass 2 扩词闭环**：
  1. **Pass 1**：用初始种子词跑 `topic extract`，看 `manifest.json` 中的 `keyword_hits` 与 `window_matched_events`。
  2. **剪枝与补词**：剔除 0 命中的过窄词、收紧过宽词，同时从首轮样本线程里提炼群内高频决策动词与黑话（注意尽量用 `re:(决策词).{0,25}(对象/约束)` 组合而不是单挂高频泛词），写入 `--keywords-file` 重跑 `topic extract`。

---

## 2. `topic_ir.json` 完整结构模板

```json
{
  "schema_version": "1.0",
  "slug": "ai-coding-evolution",
  "topic_name": "AI Coding 工具演进与群友态度变化",
  "snapshot_date": "2026-12-14",
  "seed_keywords": ["cursor", "claude code", "codex", "AI写代码"],
  "one_line_summary": "一句话客观概括该话题跨时间周期的主线演变、核心分歧与代表性实践。",
  "timeline": [
    {
      "period": "2024 Q3–Q4",
      "phase_title": "阶段标题（如：自动补全尝鲜期）",
      "summary": "该阶段群内讨论焦点、主流看法与具体实践情况。",
      "key_events": [
        {
          "statement": "具体发生过什么讨论或实践结论。",
          "evidence_level": "verbatim",
          "evidence_ids": ["G12ab#0-101"],
          "speaker_ids": ["wxid_example1"],
          "date_hint": "2024-10"
        }
      ],
      "shift_note": "相比上一阶段发生了什么变化（首阶段可为 null）。"
    }
  ],
  "speakers": [
    {
      "speaker_id": "wxid_example1",
      "speaker_name": "显示名（与群聊一致即可）",
      "stance_summary": "该发言人在本话题下的核心立场（重条件与边界，不做性格定性）。",
      "claims": [
        {
          "statement": "核心论点（注意：verbatim 级别时 evidence_ids 必须全为该 speaker_id 发言）。",
          "evidence_level": "verbatim",
          "evidence_ids": ["G12ab#0-101"],
          "date_hint": "2024-10"
        }
      ],
      "firsthand_experiences": [
        {
          "statement": "亲身用过什么工具/踩过什么坑/具体收益数据。",
          "evidence_level": "verbatim",
          "evidence_ids": ["G12ab#0-205"],
          "date_hint": "2026-03"
        }
      ],
      "evolution_note": "其观点随时间是否有明显变化；无变化可为 null。"
    }
  ],
  "shifts": [
    {
      "speaker_id": "wxid_example1",
      "speaker_name": "显示名",
      "earlier_period": "2024 Q4",
      "earlier_stance": "早期具体看法。",
      "earlier_evidence_ids": ["G12ab#0-101"],
      "later_period": "2026 Q2",
      "later_stance": "后期具体看法。",
      "later_evidence_ids": ["G12ab#1-512"],
      "trigger_note": "是什么真实事件或工具迭代触发了转变。"
    }
  ],
  "debates": [
    {
      "question": "未收敛的核心分歧问题",
      "position_a": "正方或 A 派系具体观点与前提。",
      "position_a_evidence_ids": ["G12ab#0-150"],
      "position_b": "反方或 B 派系具体观点与前提。",
      "position_b_evidence_ids": ["G12ab#0-155"],
      "status": "unresolved",
      "note": "双方争论焦点的上下文说明（status 可选: unresolved / converged / context_dependent）。"
    }
  ],
  "consensus": [
    {
      "statement": "跨多位发言人普遍认同的阶段性结论。",
      "evidence_level": "inference",
      "evidence_ids": ["G12ab#0-101", "G12ab#1-512"],
      "speaker_ids": [],
      "date_hint": "2026"
    }
  ],
  "boundaries": {
    "uncovered_domains": ["样本未涉及的相关子问题"],
    "low_confidence_areas": ["样本条数极少或仅有单方表达的区域"],
    "caveats": ["仅基于指定群聊/时间段可见消息整理，未发言成员观点未知"]
  }
}
```

---

## 3. Subagent 并行阅读建议

1. 先读 `manifest.json` 确认 `chunk_count` 与 `speaker_stats`。
2. 把 `chunks/chunk_0001.md` 到 `chunk_NNNN.md` 按时间顺序平均分成 2–4 组，交给并行 subagent 各自输出结构化中间笔记：
   - 本批涉及时间段与核心事件
   - 每位 `speaker_id` 提出的具体观点、一手体验与 `event_id`
   - 出现的争议点与新发现的黑话/缩略词
3. 主 Agent 汇总笔记：若发现新词则补跑 `query --keyword`；对出现多次的关键人物用 `query --sender` 核对前后变化，确认无误后组装 `topic_ir.json` 并运行 `topic validate`。
