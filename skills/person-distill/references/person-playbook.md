# Person Distill Playbook & `PersonIR` Schema Reference

## 1. `person_ir.json` 完整结构模板

所有字段名称、嵌套类型与枚举值严格对应 `src/auto_distill/models.py` 中的 `PersonIR` 契约：

```json
{
  "schema_version": "1.0",
  "slug": "zhang-san",
  "display_name": "张三",
  "aliases": ["老张", "群昵称别名"],
  "snapshot_date": "2026-12-16",
  "one_line_summary": "一句话客观概括其经历底座、高频专注领域、核心决策模式与表达风格。",
  "focus_topics": [],
  "biography": [
    {
      "period": "2024 ~ 2026",
      "category": "career",
      "statement": "具体职业/创业/学业/地域/人生节点事实（仅写原文可证内容）。",
      "evidence_level": "verbatim",
      "evidence_ids": ["G1#1001"],
      "context_note": "可选补充上下文，无则 null。"
    }
  ],
  "experiences": [
    {
      "category": "product_tool",
      "item": "具体去过的地方、用过的产品/设备、读过的书影、生活方式尝试",
      "verdict": "明确给出其一手评价、踩坑点或复购/弃用结论。",
      "evidence_level": "verbatim",
      "evidence_ids": ["G1#1002"],
      "date_hint": "2026-05"
    }
  ],
  "values": [
    {
      "domain": "决策域名称（如：消费与性价比 / 信息筛选 / 审美与形象 / 社交边界）",
      "pattern": "跨多条发言观察到的稳定判断准则与权衡习惯。",
      "decision_samples": [
        {
          "statement": "某个真实选择、花钱避坑或争论拍板案例。",
          "evidence_level": "verbatim",
          "evidence_ids": ["G1#1003", "G2#2004"],
          "date_hint": "2026-03",
          "context_note": null
        }
      ],
      "anti_patterns": ["明确反感或反复批判的做法 1", "做法 2"]
    }
  ],
  "voice": {
    "tone_summary": "整体语调特征（如：直白、重实操反馈、少客套、常用自身踩坑自嘲）。",
    "speech_patterns": [
      "拆分成短句连发、喜欢先给反常识结论再补条件"
    ],
    "catchphrases": ["高频口癖/固定用词 1", "高频口癖 2"],
    "interaction_habits": [
      "遇到伸手党或空谈理论时会直接冷水劝退；对真去试过的人会给具体建议"
    ],
    "sample_quotes": [
      {
        "statement": "代表性场景与表达方式说明（必须锚定 is_target=True 原话）",
        "evidence_level": "verbatim",
        "evidence_ids": ["G1#1005"],
        "date_hint": "2026-05",
        "context_note": null
      }
    ]
  },
  "conflicts": [
    {
      "topic": "跨群/时间前后存在反差或张力的具体议题",
      "side_a": "在场景 A / 早期阶段的表现或主张。",
      "side_a_evidence_ids": ["G1#1010"],
      "side_b": "在场景 B / 后期阶段的表现、反思或内部张力。",
      "side_b_evidence_ids": ["DM#3002"],
      "nature": "cross_context",
      "note": "导致差异的环境或时间触发因素。"
    }
  ],
  "focus_sections": [],
  "boundaries": {
    "uncovered_domains": ["未纳入或完全未发言的私人领域"],
    "low_confidence_areas": ["仅零星提及、缺少上下文或单次口嗨的推断区域"],
    "caveats": [
      "明确说明纳入的来源、排除的来源（如朋友圈/部分群聊）及快照截止日期。"
    ]
  }
}
```

### 合法枚举值速查（写错会导致校验失败）
- `evidence_level`: `"verbatim"` | `"artifact"` | `"inference"`
- `biography[].category`: `"education"` | `"career"` | `"location"` | `"milestone"` | `"other"`
- `experiences[].category`: `"place"` | `"product_tool"` | `"media_book"` | `"food_lifestyle"` | `"other"`
- `conflicts[].nature`: `"cross_context"` | `"temporal_shift"` | `"tension"`

---

## 2. 高体量人物提取与全量正则探针手册

当目标人物在多群拥有 `3,000`～`100,000` 条消息时，哪怕开启了 `--burst-gap-minutes 1` 连发聚合与 `--recent-days 22 --recent-min-target-chars 30` 近期保护，早期的极短单句（例如 10 字交代毕业院校或城市）依然可能不进阅读分块。因此必须结合以下机制双保险：

1. **连发聚合 + 近期降槛（防止只读长段落偏误）**：
   - `--burst-gap-minutes 1`（搭配 `--min-target-chars 260~320`）将 1 分钟内连续连发的短气泡合并字数，避免拆句打字者被误删，同时防止连发阈值过低导致分块膨胀；
   - `--recent-days 22 --recent-min-target-chars 30` 确保语料最后 3 周内哪怕 30 字的短句感想也能进分块，第一时间捕捉近期拐点。
2. **在保留了 100% 目标发言的 `events.jsonl` 上执行六类正则探针补捞**（用 `query --target-only --keyword "re:..."`）：

| 维度 | 推荐 `re:` 正则探针 | 关注要点 |
| :--- | :--- | :--- |
| **1. 履历与地域（Biography）** | `re:(毕业\|大学\|学院\|专业\|上班\|创业\|公司\|做生意\|老家\|买房\|租房\|结婚\|老婆\|孩子\|[89]0后\|今年.{0,3}岁)` | 分清「自述本人经历」与「复述朋友故事/开玩笑」，必要时用 `--context 3` 看前后文 |
| **2. 经历与消费（Experiences）** | `re:(去过\|旅游\|日本\|泰国\|香港\|新疆\|川西\|买了\|花了\|退坑\|复购\|设备\|工具\|咖啡\|运动\|餐厅\|这本书\|电影)` | 既记录买过什么，更要提炼「值不值 / 后续吃灰还是复购」的结果评价 |
| **3. 三观与判断准则（Values）** | `re:(本质\|核心\|逻辑\|性价比\|智商税\|原则\|千万别\|没必要\|没意义\|交朋友\|筛选\|反馈\|长期\|情绪价值)` | 尽量找带有「因为 A 踩坑 -> 后来改选 B」的完整决策链，而非空洞口号 |
| **4. 表达 DNA（Voice）** | 用 Python 对 `events.jsonl` 中 `is_target=True` 发言做全量统计：字数分位数、空格/换行/语音输入痕迹、高频词头/词尾、分群占比 | 识别口癖（如高频感叹词、口语连词）并从群聊中抽取覆盖不同情绪（科普/吐槽/自嘲/劝退）的 `verbatim` 金句 |
| **5. 跨场景反差（Conflicts）** | 分别按 `--channel` 或 `--source-type direct_chat` 抽读不同群/私聊；搜 `re:(以前觉得\|后来发现\|后悔\|改观\|不买了\|退坑)` | 对比公开大群「导师/建群者」面具与垂直兴趣群/小群/私聊中的松弛度与自我暴露深度 |
| **6. 近期短句自省与情绪拐点** | 配合 `--since <最近30天>` 与 `--min-chars 10` 搜 `re:(匮乏\|虚无\|迷茫\|困惑\|痛苦\|内耗\|没意义\|不想干\|摆烂\|卡住\|转型)` | 同时用 `--since` + `--min-chars 80` 抽读同期长句做反确认偏误对照，分辨「情绪崩溃停滞」与「元认知自我解构」 |

---

## 3. Subagent 并行分块精读模板

派发并发 `research` subagent（最多 3 路同时运行）时，要求返回严格结构化的精简笔记，禁止在笔记里堆砌无 `event_id` 的笼统评价：

1. **只信 `[★]` 标记**：只有带 `[★]` 前缀的行才是目标人物本人发言；他人回复或被引用内容仅作上下文。
2. **输出五栏**：
   - `Biography`: `[event_id] (时间 · 群名) 具体身世/地域/行业/经历事实`
   - `Experiences`: `[event_id] (时间 · 类别) 具体物品/地点/活动 + 一手结论/踩坑`
   - `Values & Decision Samples`: `[event_id] (时间) 领域 + 具体选择/判断逻辑 + 反感做法`
   - `Voice & Quotes`: 高频句式/口癖观察 + 最有代表性的 `[event_id]` 原文
   - `Shifts / Contrasts`: 与其他群、其他时间段、或群内主流观点的碰撞/前后转变 `[event_id]`
