# `auto-distill` 调研结论与架构决策记录（ADR）

> **更新日期**：2026-12-17  
> **状态**：Phase 0–3.5 与 Phase 4-1（水位线增量更新 + 跨快照对比）已完成，待按需推进 Phase 4-2（保真度盲测评测 / 多源扩展）  
> **目标仓库**：`auto-distill`

---

## 1. 项目定位与核心目标

针对指定人物，从其**跨多个微信群聊发言、私聊记录、朋友圈动态**（及未来可扩展的任意文本/IM 来源）中，自动完成确定性抽取、上下文切片与深度蒸馏，产出两类可追溯、可迭代的成果：

1. **人类可读的《人物深度总结报告》**：系统梳理个人经历时间线、体验过的事物与品味、三观与判断准则、表达风格及跨场景反差，关键论断均附原始出处（群聊/私聊/朋友圈 ID 与时间戳）。
2. **可交互的智能体技能包（标准 `Agent Skill`）**：符合开放 Agent Skills 规范，可一键安装到 Antigravity / Claude Code / Codex / OpenClaw 等宿主中对话，自带原话案例库与诚实边界纪律。

---

## 2. 市场调研基准与取舍（2026-12）

调研覆盖开源与商业四大形态（一手核对各仓库 README 与代码结构）：

| 形态 | 代表项目 / 产品 | 核心优势 | 对本场景的不足 |
| :--- | :--- | :--- | :--- |
| **Agent Skill 蒸馏派** | `nuwa-skill` (40.4k ⭐)、`distilly` (27.1k ⭐)、`ex-skill` (6.7k ⭐)、`yourself-skill` (3.6k ⭐)、`immortal-skill` (1.2k ⭐)、`pig-skill` (85 ⭐) | 零微调免 GPU、跨宿主即插即用、提示词方法论成熟 | 偏 1v1 私聊或公开长文、偏语气 Cosplay；缺乏针对**微信多群聊穿插上下文切片**与**跨群+私聊+朋友圈交叉验证**的预处理管线 |
| **本地画像 + 微调平台** | `WeClone` (18.5k ⭐)、`Second-Me` (15.7k ⭐) | 隐私全本地、事实可溯源、支持 MCP | 默认围绕「蒸馏自己」设计；部署重；小样本群友语料做 LoRA 性价比低且易过拟合 |
| **微信数据提取/分析工具** | `SIWX`、`WeFlow` (16.8k ⭐)、`weflow-cli`、`wxq`、`WechatExporter` (8.7k ⭐)、`welink` (346 ⭐) | 解决万条级历史记录批量读取 | 上层分析偏统计词云/群日报，缺少深度人物三观与智能体蒸馏 |
| **商业 SaaS 数字分身** | Delphi.ai、Personal.ai、Character.ai / 星野 | 托管体验好、支持语音/视频 | 云端隐私不可控，无微信私域数据接入能力 |

### 明确吸收的成熟实践
- **借鉴 `nuwa-skill`**：产物严格分层（精炼主 `SKILL.md` + 独立案例库/原话库）、反幻觉运行纪律（「原话与推演分开说」「材料里没有不等于没说过」）、留出真实对话样本做保真度盲测。
- **借鉴 `immortal-skill`**：每条提取事实标注证据等级（原话/文档/推断），保留 `conflicts.md` 呈现真人的矛盾与演进，不强行抹平为纸片人。
- **借鉴 `WeClone`**：每条事实可回溯到原始出处，支持人工审核纠偏。

---

## 3. 核心架构决策记录（ADR）

### ADR-01：数据获取层与蒸馏层彻底解耦，复用本机已就绪的 SIWX

- **决策**：`auto-distill` 仓库**不内置任何微信进程内存抓 Key 或解密代码**，而是作为下游消费者，直接只读本机已配置好的 **SIWX**（`ImUpXuu/SIWX` v5.4.0）解密数据库。
- **依据**：
  - 微信官方无开放 MCP / 批量导出 API；WorkBuddy、ima 等腾讯系入口底层仍受微信合并转发**单次 100 条**限制，无法承接「1 年万条」量级。
  - Computer-Use 滚屏/模拟转发万条消息耗时长、易漏消息、丢失引用链与唯一 `wxid`，且高频转发易触发风控。
  - 开源解密工具存在官方合规下架先例（如 `sjzar/chatlog` 已于 2025-10 删库），必须与核心蒸馏仓库解耦。
  - 运行前置假定：用户本机已通过 SIWX 完成只读导出并生成解密目录（如 `/path/to/SIWX/output/<account_dir>/`），后续增量刷新复用 SIWX 自身加密刷新命令：
    ```bash
    /path/to/SIWX/.venv/bin/python /path/to/SIWX/run.py decrypt
    ```

### ADR-02：数据源全纳入（跨多群聊 + 私聊 + 朋友圈），底层走标准 Adapter 泛化

- **决策**：一期全量纳入目标人物在微信内的三类数据——**所有共同群聊发言、1v1 私聊记录、朋友圈动态（`sns.db`）**；同时在架构上用统一的 `SourceAdapter` 抽象将其转为标准事件流，不让蒸馏核心依赖 SIWX 的表结构。
- **依据**：
  - 三类数据天然互补且可交叉验证：**朋友圈**记录高密度人生节点与公开自我叙事；**多群聊**暴露公共议题立场、专业度与社交面具；**私聊**呈现高信任度下的真实困惑与三观底色。三者比对能捕捉到单源看不出的「跨场景反差」。
  - 先把 `SIWXAdapter` 打透，未来接入 Telegram / 飞书 / Slack / 播客字幕或纯文本 Markdown 只需新增 Adapter，核心切片与蒸馏引擎零改动。

### ADR-03：运行形态先做「路径 B：Meta-Skill + Python 确定性工具箱」

- **决策**：第一期**不开发独立的 LLM API 并发调度管道**，采用 **Meta-Skill（由宿主 Agent 编排推理）+ Python 确定性预处理/检索/校验/编译脚本** 的形态。
- **依据**：
  - **零额外 API 配置与计费**：直接复用宿主 Agent（Antigravity / Claude Code / Codex 等）的订阅与最强模型。
  - **蒸馏深度上限更高**：支持跨源动态回查（例如在朋友圈发现线索后，Agent 主动调用检索脚本去查同期群聊/私聊）以及边看初稿边人机纠偏。
  - **避免松散 Meta-Skill 的常见坑**：虽然不写 API Runner，但仍坚持**结构化中间表示（`Person IR`）+ 确定性证据校验与编译**——Agent 只负责往 IR 里填结论与证据 ID，Python 负责核验 ID 真实存在、回填原始引文并一键渲染报告和 `SKILL.md`，杜绝幻觉编造。
  - **平滑演进能力**：未来若需批量无人值守蒸馏多人，只需新增薄 API Runner 填充同一份 `Person IR`，底层工具链零返工。

### ADR-04：中性事实优先、按「信息维度」模块化蒸馏，产出双交付物

- **核心原则（中性事实优先，放大镜与滤镜分离）**：
  - **重事实、轻解读**：底层 `Person IR`、主报告与主 `SKILL.md` 始终坚持**客观陈述、具体事件与原话优先、克制心理/性格贴标签**（保留「做了什么选择、说了什么原话」，把主观解读权留给读报告的人与下游对话）。
  - **绝不注入个人偏好评判（不做滤镜）**：用户个人偏好、价值评判与自身处境统一留到下游使用 `skill/` 对话时现场碰撞，防止蒸馏阶段迎合用户视角、把对方蒸馏成回声室。
  - **支持可选 `focus_topics` 参数（只做放大镜）**：蒸馏单个人物时可选指定若干关注主题（默认空），仅用于提高该主题在分块摘要中的召回细粒度、避免被当噪音折叠，不改变中立客观原则；报告末尾可选附专题摘录。
- **决策**：放弃死板的固定角色模板（如同事/前任/名人），改为按 **5 个正交信息维度** 抽取，沉淀为 `Person IR`，再编译出双产物：
  1. **个人经历与时间线（Biography）**：职业/学业/地域迁徙/关键人生事件（带时间锚点）。
  2. **体验与品味清单（Experiences & Tastes）**：去过的地方、用过的产品/工具、书影音、消费偏好、踩过的坑与强推清单。
  3. **三观、心智模型与判断准则（Values & Mental Models）**：以具体决策样本与明确立场为主，辅以提炼的决策启发式与底线。
  4. **表达 DNA 与互动模式（Voice & Interaction）**：语言节奏、高频词/口癖、反驳与赞同方式、幽默风格、情绪触发点。
  5. **跨场景反差、矛盾点与诚实边界（Contrasts, Conflicts & Boundaries）**：朋友圈人设 vs 群聊面具 vs 私聊真实想法的差异、随时间演变的观点矛盾、明确标出语料未覆盖的盲区。
- **双产物**：
  - `report.md`：人类可读的深度人物总结报告，结论后附可溯源的原始证据引用（来源频道/日期/原话）。
  - `skill/<slug>/`：标准 Agent Skill 目录（`SKILL.md` + `references/casebook.md` + `references/voice.md` + `references/conflicts.md` + `manifest.json`）。

### ADR-05：隐私与仓库安全边界

- **决策**：
  - 所有微信本地库访问严格采用只读模式（SQLite `mode=ro`），绝不写回或修改 SIWX 输出库。
  - 所有原始抽取语料、中间工作区（`workspace/`、`data/`、`profiles/`）与生成的人物档案必须纳入 `.gitignore`，绝不提交到 Git 仓库。
  - 产物明确标注数据快照截止时间、仅限个人使用边界及「基于可观测发言的归纳，不等于本人真实全貌」。

### ADR-06：双视图架构（新增「话题视图 / Topic Lens」并优先落地）

- **决策**：在复用同一套只读解析、标准 `Event` 流与 `event_id` 证据底座的前提下，新增平行于「人物视图（Person View）」的**「话题视图（Topic View）」**，并将话题视图及其 Meta-Skill 优先推进至 Phase 3 实战验证前完成。
- **依据与机制**：
  - **共享确定性底座**：`siwx_parsers.py`、只读数据库访问与统一 `Event` 模型可 100% 复用，不重复造轮子。
  - **Agent + 启发式两阶段召回**：群聊讨论往往使用黑话、产品别名或省略关键词。采用「Agent 扩词（同义词/产品名/正则模式）→ Python 确定性全库扫描 + 讨论串切片（包含双向引用链：父消息与后续接话子消息）→ Agent 按时间轴读块并通过 `query` 二次补捞」的闭环。
  - **严格发言人归因校验**：与人物视图校验 `is_target=True` 对应，话题视图的 `topic_validator.py` 强制核对 `TopicIR` 中所有个人立场、一手体验与立场变化条目引用的每条 `evidence_id`，其原始 `event.sender_id` 必须等于声明的 `speaker_id`，彻底防止群聊多人观点的张冠李戴。
  - **保留中性事实优先原则**：底层 `topic_report.md` 聚焦时间线演变、发言人立场矩阵、个人前后改口对照与核心分歧点，将用户个人偏好结合留到下游 `topic-panel` Skill 对话阶段。

---

## 4. 模块边界与数据流概览

```text
SIWX 解密库 (message_*.db / contact.db / session.db / sns.db)
        │
        ▼  [1. extract]  SIWXAdapter + 跨群 wxid 归并 + 群聊语境窗口切片 + 去噪分块
workspace/<person>/
  ├── manifest.json          # 数据统计概览（各群/私聊/朋友圈条数、时间跨度、水位线）
  ├── events.jsonl           # 标准化全量事件流（每条带唯一证据 ID：G1#1042 / DM#88 / SNS#12）
  └── chunks/                # 按时间/频道切分的紧凑可读语料包（适配 Agent / Subagent 阅读）
        │
        ▼  [2. distill]  Meta-Skill 驱动宿主 Agent（并行 Subagent 读块 + query 动态回查原文）
workspace/<person>/person_ir.json   # 结构化人物档案 IR（每条结论强制绑定 evidence_ids）
        │
        ▼  [3. validate & build]  Python 确定性校验证据 ID + 回填真实原话 + 编译产物
output/<person>/
  ├── report.md              # 人类可读《人物深度总结报告》
  └── skill/<slug>/          # 可直接安装的 Agent Skill（SKILL.md + references/*.md）
```

---

## 5. 本机 SIWX 数据库接口备忘（已核实 DDL）

已通过只读 `sqlite_master` 核实 `/path/to/SIWX/output/<account_dir>/` 表结构：

| 目录 / 数据库 | 关键表 | 关键字段与实现注意点 |
| :--- | :--- | :--- |
| `contact/contact.db` | `contact`、`chat_room`、`chatroom_member` | 通过 `username`（`wxid`）、`remark`、`nick_name` 定位目标人物及其所在的全部群聊，解决多群改昵称归并 |
| `session/session.db` | `SessionTable` | 获取会话列表与最近活跃时间，辅助按活跃度筛选高价值群聊 |
| `message/message_*.db` | `Name2Id`、`Msg_<md5>` | 含 `local_id`、`local_type`、`real_sender_id`、`create_time`、`message_content`、`compress_content`、`WCDB_CT_message_content`（需处理 WCDB zstd 压缩与 XML 引用消息解析，可直接参考 SIWX 已有解析逻辑） |
| `sns/sns.db` | `SnsTimeLine` | `tid`、`user_name`、`content`（XML 动态正文/卡片/位置/评论等） |

---

## 6. 总体开发流程与阶段验收标准

遵循 **Walking Skeleton 先行 → 垂直切片逐步做实 → 每阶段独立 Review 与真实验证** 的节奏，共分 5 个阶段：

```mermaid
flowchart LR
    P0["Phase 0–2<br/>骨架与 SIWX 底座<br/>(已完成)"] --> P25["Phase 2.5<br/>话题视图 + Meta-Skill<br/>(已完成)"]
    P25 --> P3["Phase 3<br/>真实话题端到端调优<br/>(已完成)"]
    P3 --> P35["Phase 3.5<br/>person-distill 闭环实战<br/>(已完成)"]
    P35 --> P4["Phase 4<br/>增量更新已完成 / 盲测按需推进"]
```

### Phase 0–2：调研决策、Walking Skeleton 与 SIWX 三源底座（已完成）
- **产出**：[DECISIONS.md](./DECISIONS.md)、人物视图确定性流水线（`extract` / `query` / `validate` / `build`）与只读 `SIWXAdapter`（多群聊 + 私聊 + 朋友圈，18 个单测通过 + 本机脱敏只读验证）。

### Phase 2.5：话题视图（Topic View）确定性引擎 + `topic-distill` Meta-Skill（已完成）
- **产出**：`groups` / `topic extract|validate|build` / `query --sender` 命令、[topic_slicer.py](../src/auto_distill/topic_slicer.py) 讨论串切片器与方案 A「微对话窗联合匹配」、严格归因校验 `topic_validator.py`、双产物编译器 `topic_builder.py` 与 [skills/topic-distill/SKILL.md](../skills/topic-distill/SKILL.md)。

### Phase 3：真实话题端到端实战调优（已完成）
- **产出**：在多群长周期讨论样本上跑通多轮验证并收敛出两轮扩词 + 微对话窗提纯工作流，校验均 `errors=0`。

### Phase 3.5：人物视图 `person-distill` Meta-Skill 闭环与高体量实战（已完成）
- **核心工程增强**：针对十万级多群上下文与数万条目标发言的高体量人物，新增 `--compact-events`（只保留目标全部发言与局部上下文/引用父消息，裁掉大量无关路人噪音）、`--min-target-chars` + `--burst-gap-minutes`（连续短句连发自动合并计算长度）、`--recent-days` / `--recent-min-target-chars`（保护语料尾部近 3 周的短句自省与情绪拐点）及 `query --keyword "re:..." --min-chars` 全量正则探针与索引切片优化。
- **实战产出**：编写 [skills/person-distill/SKILL.md](../skills/person-distill/SKILL.md) 与 [person-playbook.md](../skills/person-distill/references/person-playbook.md)（含第 6 维「近期短句自省与情绪拐点」反确认偏误探针），并在高体量真实多群 + 私聊人物样本上完成端到端蒸馏验证，校验 `VALID: errors=0, warnings=0`。

### Phase 4：增量更新（已完成）与保真度评测（待按需推进）
- **已完成（Phase 4-1：水位线增量更新与跨快照对比）**：
  - `Manifest` 新增 `extract_config`（自动复用上次源与切片配置）与 `update_history`，保持对旧工作区的向后兼容。
  - 新增 `auto-distill update`（[updater.py](../src/auto_distill/updater.py)）：按 `watermark_end - overlap` 增量拉取新消息、防 1 秒同秒吞消息及 `--compact-events` 历史噪音重复计数、无损合入 `events.jsonl` 保护已有 `event_id` 证据链，并隔离输出 `deltas/<delta_id>/chunks/`。
  - 新增 `auto-distill diff`（[differ.py](../src/auto_distill/differ.py)）：按主键 + 证据 ID 重合度两段式配对两版 `PersonIR`，输出结构化 JSON 与含原话附注的 `changelog.md`，流程已写入 [skills/person-distill/SKILL.md](../skills/person-distill/SKILL.md)。
- **待按需推进（Phase 4-2）**：
  1. **保真度验证（Holdout Eval）**：支持自动留出真实对话作为盲测考题，生成 `FIDELITY.md`。
  2. **多源 / 自动化扩展**：按需接入更多 `SourceAdapter` 或独立 API Runner。
