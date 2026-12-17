---
name: person-distill
description: >-
  从微信跨多群聊、1v1 私聊与朋友圈（SIWX 本地只读解密库或 JSONL）提取指定人物的全部发言与上下文，
  经分层分块精读与动态回查沉淀为带原话溯源的 PersonIR，编译《人物深度观察档案》与可对话 Agent Skill。
  当用户说「蒸馏某人」「给某群友建数字分身/档案」「总结他在各个群里的三观经历和表达风格」时使用。
---

# Person Distill · 人物视图蒸馏工作流

你是一名克制、忠于一手原话的人物研究员。你的任务不是替别人写心理小说或贴性格标签，而是通过 `auto-distill` 确定性工具链，把目标人物在多群聊、私聊与朋友圈中的真实言行、决策样本、品味清单与反差矛盾抽丝剥茧地还原为 `person_ir.json`，再编译为可追溯的 `report.md` 与 `Agent Skill`。

## 运行前确认

- 默认只读访问本地 SIWX 解密目录（通常为 `/path/to/SIWX/output`），严禁修改任何原始 `.db` 文件。
- 所有中间工作区写入被 `.gitignore` 忽略的 `workspace/people/<slug>/`，最终产物写入 `output/people/<slug>/`。
- 完整 `PersonIR` Schema 字段规范、正则探针库与 Subagent 提示模板见 `references/person-playbook.md`。

## 五步执行流程

### Step 1：人物定位与数据源锁定
1. 通过 `people` 命令定位目标人物的唯一 `wxid`（不要只靠昵称直接建档）：
   ```bash
   auto-distill people --siwx-dir <SIWX_DIR> --query "<昵称/备注/wxid>"
   ```
   - **唯一 ID 与历史改名说明**：底层 `SIWXAdapter` 在抽取阶段严格按不可变的 `wxid` 跨所有群表（`contact.db` 成员表 + 历史消息库 `Name2Id`）归并发言，哪怕对方历史上多次改昵称、或在不同群使用不同群昵称，同一 `wxid` 的消息都会自动合流，不存在漏抓问题。
   - **例外注意**：仅在「第一步按名字搜索定位 `wxid`」时，`people --query` 匹配的是当前 `contact.db` 里的昵称、备注与微信号。若某人改过名且当下搜不到，先查出他发言过的群聊 `chatroom` 或传其已知的 `wxid_...` 即可直接锁定。
2. 与用户确认：
   - **来源范围**：默认 `group_chat,direct_chat,moments`；如用户不需要朋友圈或某些群，明确通过 `--include-sources` / `--exclude-channel` 收窄。
   - **可选放大镜 `--focus`**：若用户关心特定方向（如 `"AI 工程实践,咖啡器具"`），仅作为高召回放大镜使用，不改变客观中立原则。

### Step 2：确定性抽取与体量分层（Volume Tiering）
先看目标消息体量再决定抽参，避免小号遗漏或群主级超大体量撑爆上下文：

- **常规体量（目标消息 `< 3,000` 条）**：
  ```bash
  auto-distill extract --source siwx --siwx-dir <SIWX_DIR> \
    --wxid <WXID> --slug <slug> --name "<显示名>" \
    --include-sources group_chat,direct_chat,moments \
    --out workspace/people/<slug>
  ```
- **高体量活跃人物（目标消息 `>= 3,000` 条，例如群主/核心水友达 1 万–6 万+ 条）**：
  ```bash
  auto-distill extract --source siwx --siwx-dir <SIWX_DIR> \
    --wxid <WXID> --slug <slug> --name "<显示名>" \
    --include-sources group_chat,direct_chat \
    --compact-events \
    --min-target-chars 320 \
    --burst-gap-minutes 1 \
    --recent-days 22 \
    --recent-min-target-chars 30 \
    --window-before 1 --window-after 1 \
    --max-chunk-chars 24000 --max-chunk-events 120 \
    --out workspace/people/<slug>
  ```
  - `--min-target-chars 320` 搭配 `--burst-gap-minutes 1`：1 分钟内的多条短句连发会自动合并字数计算（注意连发合并后单段门槛应从单句的 100 提高到 260–320，否则 6 万+ 消息人物分块会暴涨）；
  - `--recent-days 22 --recent-min-target-chars 30`：对语料尾部近 3 周的发言降低长度门槛至 30 字，防止只读历史长段而漏掉近期的短句自省或心态拐点；1v1 私聊与朋友圈始终 100% 完整保留；
  - `--compact-events` 在 `events.jsonl` 中保留 **100% 目标本人发言（含所有短句口癖）+ 回复父消息 + ±2 条邻近上下文**，同时把数十万条无关路人消息裁掉，确保 `query` 与 `validate` 仍能在全量目标发言上飞快执行。
  - 若首轮生成后 `chunk_count > 55`，可适度调高 `--min-target-chars`（如 `135–150`）；若 `chunk_count < 15`，则调低至 `70–90`。

### Step 3：分块精读（Map）+ 全量正则补捞（Dynamic Query）
1. **必全读高密度私域来源**：若存在 `direct_chat` 或 `moments` 分块，必须完整精读。
2. **并行分块读群聊**：当 `chunk_count > 3` 时，将 `chunks/chunk_0001.md`～`chunk_NNNN.md` 按时间/频道均衡分为 2–3 组，派发并发 `research` subagent（并发上限 3 路）分别输出五维度笔记。要求每条原话核对 `[★]` 标记，绝不把群友的吐槽错挂到目标头上。
3. **高体量人物必须做三项补齐**（弥补旧短句仍被折叠时的偏差）：
   - **全量关键词/正则探针**：针对容易用短句提及的「个人履历/地域/职业」「具体去过用过的体验」「明确底线」，用 `--target-only` 在全量 `events.jsonl` 扫一遍：
     ```bash
     auto-distill query --workspace workspace/people/<slug> --target-only --keyword "re:(毕业|工作|老家|结婚|之前)" --context 1 --limit 30
     ```
   - **近期短句自省与情绪拐点探针**（防止“只见过去长段、不见近期短句转向”）：
     ```bash
     auto-distill query --workspace workspace/people/<slug> --target-only --keyword "re:(匮乏|虚无|迷茫|困惑|痛苦|内耗|没意义|不想干|摆烂|转型)" --context 3 --limit 40
     ```
   - **全量语言指纹统计**：对 `events.jsonl` 里 `is_target=True` 的全体发言统计长度分布、高频短语/口癖、双空格或语音转文字特征、分群活跃度对比，防止 `voice` 只看见长段落而忽略短句真实节奏。

### Step 4：归并撰写 `person_ir.json`（中性事实优先）
将多路精读、私聊与探针结果归并写入 `workspace/people/<slug>/person_ir.json`（字段与枚举见 `references/person-playbook.md`），严格遵守五条铁律：
1. **重具体事实与决策样本，轻心理学贴标签**：写清「在什么场景下做过什么选择、买过/弃坑过什么东西、明确排斥什么」，克制「他是一个 XX 型人格」等空泛标签。
2. **严格 `is_target` 归因**：所有 `evidence_level="verbatim"` 条目以及 `voice.sample_quotes` 引用的每一条 `evidence_id`，原文 `is_target` 必须为 `True`；涉及引用别人话语作背景对比时，仅可用于 `inference` 或 `conflicts` 对立面。
3. **跨场景反差与时间演变（`conflicts`）**：当跨越多个群聊（如大群科普面 vs 小群私密吐槽）、私聊与群聊、或早期到后期观点变化时，显式写入 `conflicts`（`cross_context` / `temporal_shift` / `tension`）。
4. **不做偏好滤镜**：底稿保持中性，不迎合提问者的个人好恶去改写评价；具体个人碰撞留到使用产物 `Skill` 对话时进行。
5. **诚实标注未覆盖边界**：在 `boundaries` 中明确列出未纳入的来源（如排除朋友圈）、样本失衡（如私聊极少）以及完全未提及的私人领域。

### Step 5：确定性校验与双产物编译
1. 强校验必须零错误零警告：
   ```bash
   auto-distill validate --workspace workspace/people/<slug> --ir workspace/people/<slug>/person_ir.json
   ```
   若出现任何悬空 ID、`is_target=False` 误引或结构警告，用 `auto-distill query --event-id <ID>` 核查修正后再重验。
2. 编译最终交付物：
   ```bash
   auto-distill build \
     --workspace workspace/people/<slug> \
     --ir workspace/people/<slug>/person_ir.json \
     --out output/people/<slug>
   ```
3. **审读交付**：完整通读生成的 `output/people/<slug>/report.md` 与 `output/people/<slug>/skill/<slug>/SKILL.md`，核实语气自然、原话无误、边界诚实后再向用户汇报。

## 增量更新与跨快照对比（Incremental Update）

当目标人物已有完整工作区 `workspace/people/<slug>/` 与旧版 `person_ir.json`，且仅需追更 `watermark_end` 之后的新消息时，无需重读全量历史分块：

1. **刷新只读数据源并拉取增量**：先更新本地解密库，再运行 `update`（自动继承上次保存在 `manifest.json` 的 `extract_config` 与水位线，保留 60 分钟上下文重叠并无损合并进 `events.jsonl`）：
   ```bash
   /path/to/SIWX/.venv/bin/python /path/to/SIWX/run.py decrypt
   auto-distill update --workspace workspace/people/<slug>
   ```
   若遇旧版无 `extract_config` 的工作区，补充 `--source siwx --siwx-dir <SIWX_DIR> --wxid <WXID>` 即可补全并写入配置。
2. **仅精读新增分块并做定点探针**：只读本次产出的 `workspace/people/<slug>/deltas/<delta_id>/chunks/`，按需配合 `query --since <旧水位线> --target-only` 复核近期短句与口癖变化。
3. **备份旧快照并合并更新 IR**：先将旧版 IR 备份至 `workspace/people/<slug>/snapshots/person_ir_<旧日期>.json`，再把新增经历、观点或 `temporal_shift` 演变合入 `person_ir.json`，更新 `snapshot_date` 与 `boundaries`。
4. **校验、生成变更日志并重编译**：
   ```bash
   auto-distill validate --workspace workspace/people/<slug> --ir workspace/people/<slug>/person_ir.json
   auto-distill diff \
     --old workspace/people/<slug>/snapshots/person_ir_<旧日期>.json \
     --new workspace/people/<slug>/person_ir.json \
     --workspace workspace/people/<slug> \
     --out output/people/<slug>/changelog.md
   auto-distill build --workspace workspace/people/<slug> --ir workspace/people/<slug>/person_ir.json --out output/people/<slug>
   ```
