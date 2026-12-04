# 恢复单循环 Agent 主动创建与维护大纲、角色与设定文件（作品活档案）

关联决策：
- [用单循环 agent 取代多 agent 图](../architecture/2026-11-16-single-loop-agent.md)
- [单循环 Agent 提示词细调](2026-11-22-single-loop-agent-prompt-tuning.md)
- [写作提示词手艺 v2、静态预算锁与官方技能 L3 资源 CAS 工具](2026-11-29-prompt-craft-v2-and-l3-genre-packs.md)

## Problem

生产排查（2026-12-03，只读审计 Postgres 真实项目与过去 14 天 `chat_message.tool_calls`）确认：运行时不存在阻断非正文 `create_file` / `edit_file` 的代码故障（`create_file` 成功率 90.8%，非正文 `edit_file` 成功率 ~95%，且底层模型连续稳定在 `MiniMax-M3.1-Flash` 93%–98%），但从 **2026-11-16～18 单循环上线起**，AI 主动维护 `character` / `lore`（以及短剧/多章短篇 `outline`）的行为发生断崖式下滑：

1. **量化实证（全新从零开始、AI 写了 1–25 章的作品，排除批量导入长篇）**：
   - 总体 `character` 或 `lore` 创建率从 `48.1%`（Nov 04–15）骤降至 `15.3%`（Nov 16–22）与 `19.4%`（Nov 23–Dec 03）；
   - **`novel`**：`char | lore` 占比从 `62.1%` 暴跌 3.3× 至 `18.7%–23.2%`（过去 7 天写满 ≥3 章的新长篇里，43% 零角色卡且零设定文件）；
   - **`screenplay`**：`char | lore` 占比从 `72.0%` 暴跌 5.1× 至 `14.0%–19.1%`（过去 7 天写满 ≥3 集的新短剧里，71% 零角色零设定），且 `outline` 仅 `44.7%`；
   - **`short`**：过去 7 天 79% 零非正文文件，而 86% 写入了 `project.summary`。
   - **替代流向**：模型把本该放进 `character` / `lore` 的人物小传、世界观规则和设定全塞进了 `update_project(summary)`（85%–93% 新项目有 `summary`，过去 14 天触发 61 次 `summary` 超长报错）或直接倾倒在聊天回复里，只有作者明确逐字指令「建角色卡/分开存档」时才调用 `create_file`。
2. **代码与提示词叠加压制根因**：
   - **最高近因位置反向禁令**：`get_default_character_detection()`（`apps/server/agent/prompts/base.py`）位于系统提示最末尾（`project_suffix`），无条件注入「只在作者要求建立资料……写一段正文不自动授权额外文件」；
   - **把设定导向 `summary` 并封死写后大纲同步**：`LOOP_WORKING_RULES`（`apps/server/agent/loop/prompts.py`）与 `base.py` 指示开书设定记进 `update_project(summary=...)`、不另建设定文件，且禁止「事后再用 edit_file 打磨大纲」；`_BODY_SAVED_SELF_CHECK`（`apps/server/agent/loop/engine.py`）进一步写「切勿……顺手改大纲」，`_BODY_SAVED_CONTEXT` 续跑提示只提醒继续写下一章，不提醒完成或同步剩余资料文件；
   - **反冗余禁令过宽**：`UNIFIED_EXECUTION_PROTOCOL` 的「不追加作者没要的产出」未将核心大纲/角色/设定活档案与分镜表、额外说明报告区分开；
   - **空项目上下文盲区**：`turn_context.py` 的 `_project_files_block` 在项目尚无非文件夹文件时返回空串，模型在 `<turn_context>` 里看不到 `outline` / `character` / `lore` 目录为空；
   - **L1 技能目录示例偏科**：`skills/context_injector.py` 头部示例只提了正文/大纲/开头/审稿，未并列 `创建角色` 与 `世界观设定`；
   - **数据库 `system_prompt_config` 叠加压制**：线上三条活跃行均含强反主动措辞——`novel` (v4) `content_structure` 写「按作者请求分别交付」、`screenplay` (v5) `content_structure` 明确写「只有本轮要求建立总体规划时才创建核心大纲……不因写一集自动创建」（与 `LOOP_WORKING_RULES` 直接冲突）、`short` (v4) `directory_structure` 写「资料只在本轮授权时创建」。

## Decision

只通过提示词再平衡与缓存安全的 `<project_files>` 结构化呈现解决问题，**不引入关键词/正则意图判断**、**不改动 `TOOL_SCHEMAS` / `EXPOSED_TOOLS_SHA256`**、**不抬高静态提示词预算锁 `PROMPT_BUDGETS` 上限**：

1. **共享协议与角色维护规则（`apps/server/agent/prompts/base.py`，ZH + EN）**：
   - `get_default_character_detection()`：改为「角色资料与维护 / Character Profiles & Maintenance」——规划或写作中首次确立**主要角色**且无角色卡时主动建卡，已有主要角色发生实质状态变化（身份揭示、关系转折、阵营变更、重伤/退场）时用 `edit_file` 同步；同时明确保留克制边界（只讨论/只审查/作者要求不改文件时不建不改，一次性过场龙套与极小局部微调不单独建卡，不重复建同名卡）。
   - `UNIFIED_EXECUTION_PROTOCOL(_EN)`：保留「不追加分镜表、拍摄执行版、额外说明文档等冗余产出」，明确豁免随创作自然建立或维护的核心大纲、主要角色卡与关键设定（作品活档案）。
   - `LOOP_TOOL_USAGE_PROTOCOL(_EN)`：明确 `update_project(summary)` 仅作简短作品索引，不作人物小传、世界观规则与分章规划的倾倒处；仅极简的一两句开书梗概留给 `summary`，一旦包含具体核心规则、主要人物或分章规划，应在 `lore` / `character` / `outline` 建档维护。
2. **单循环工作方式（`apps/server/agent/loop/prompts.py`，ZH + EN）**：
   - 原位替换原「不要为此另建设定文件」与「也不要事后再用 edit_file 打磨大纲」措辞：恢复开书或创作中确立主要角色、核心规则/世界观与多章/分集规划时的主动建档与实质变更同步（覆盖多章长篇、分集短剧与多章短篇，单篇短篇与纯讨论/小微调仍免建多余文件）；收窄禁令为「不为润色反复打磨大纲」，允许成稿确立或改写关键剧情/角色/设定时用 `edit_file` 同步事实。
   - 严格守住 `PROMPT_BUDGETS`（`LOOP_WORKING_RULES` 4128/4204，`LOOP_WORKING_RULES_EN` 10038/10151）与国际化契约（零硬编码中文文件名、英文静态桶零 CJK）。
3. **写后自查与续跑提醒（`apps/server/agent/loop/engine.py`，ZH + EN）**：
   - 收窄 `_BODY_SAVED_SELF_CHECK(_EN)`：保留禁止为凑字数或润色措辞反复改正文/大纲与禁重调 `write_chapter`，新增允许在新成稿确立或改写核心剧情、主要角色或设定时按需同步对应 `outline`/`character`/`lore` 文件（中文清单仍保持 `< 260` 字符）。
   - 扩展 `_BODY_SAVED_CONTEXT(_EN)` / `_BODY_SAVED_REPLIED_CONTEXT(_EN)` / `_BODY_RESAVED_CONTEXT(_EN)` 的续跑提示，从「仅续写下一章」扩展为「继续处理未完成的章节或待建/待同步的大纲、角色、设定文件」。
4. **L1 技能目录与英文默认项目配置（`apps/server/agent/skills/context_injector.py`、`apps/server/agent/prompts/__init__.py`）**：
   - `CATALOG_HEADER_LINES(_EN)` 在长篇与短剧示例中并列点出 `创建角色 / 世界观设定`（`Create a Character / Build the World`）。
   - `ENGLISH_PROJECT_TYPE_CONFIG`（`novel` / `short` / `screenplay`）的 `content_structure` 补入与中文一致的活档案维护说明。
5. **缓存安全、TOAST 安全的空资料目录提示（`apps/server/agent/loop/turn_context.py`）**：
   - `_project_files_block()` 在零非文件夹文件（且项目未删除）或缺少标准参考目录文件时，按 `project_type`（`novel`/`screenplay` 查 `outline`/`character`/`lore`，`short` 查 `outline`/`character`）在 `<project_files>` 内确定性输出一行空资料目录提示（中英双语，不查 `File.content`）。
   - 该块位于 `<turn_context>` 且完整纳入 `context_fingerprints["project_files_sha256"]`：跨轮无变更时自动折叠为 `<project_files unchanged="true"/>`，新建资料文件后立即自动失效刷新，不破坏系统提示静态前缀或历史 KV 缓存。
6. **后续数据库 `system_prompt_config` 运维同步（不在本 PR 代码变更内，须经 Admin API 在 staging 验证后同步生产）**：
   - `novel`（当前 v4，需传 `expected_version=4`）：更新 `content_structure`，将「总纲、章节细纲、正文和角色/设定资料按作者请求分别交付；不强制先建一整套档案。」改为「总纲/分章大纲、主要角色卡与核心世界观设定作为作品活档案随创作按需建立与同步，不强制开局一次建全，也不应把详细人设与规则全塞进项目简介。」
   - `screenplay`（当前 v5，需传 `expected_version=5`）：更新 `capabilities`（将「只交付本轮所要，不擅自扩成整套生产方案。」明确限定为不擅自追加分镜表、拍摄执行版等制作方案）与 `content_structure`（移除「只有本轮要求建立总体规划时才创建核心大纲……不因写一集自动创建」，改为允许/鼓励多集短剧按工作方式维护分集大纲、主要角色卡与核心设定）。
   - `short`（当前 v4，需传 `expected_version=4`）：更新 `directory_structure`，移除「资料只在本轮授权时创建。」，改为多章短篇或角色关系复杂时可维护角色卡与大纲，单篇短稿无须强建多余大纲。
   - 修改接口：`PUT /api/v1/admin/prompts/{project_type}`（提交后自动调用 `reload_prompts()`）。

## Alternatives considered

- **放开 `create_file` 支持内联 `content` 参数以消除多卡建档的 2 轮 `<file>` 串行摩擦**：最强理由是新建 1 份大纲 + 2 张角色卡 + 1 份设定能从 8 次串行往返降到 1–2 轮，且可消除过去 14 天约 55 次并行 `create_file` 锁拒错误。暂不采用：修改 `CreateFileInput` 会变更 `EXPOSED_TOOLS_SHA256`、绕过编辑器实时流式打字与现有 `<file>` 残稿补存/空文件纠偏协议，影响面大；先通过低风险的提示词再平衡 + `<project_files>` 可见性修复主因（模型根本不尝试建档），上线观察真实新建率后再决定是否单独评估资料卡批量写入协议。
- **在服务端增加规则引擎或正则检测（例如写完 3 章仍无角色卡时强制注入提醒或自动生成）**：最强理由是可保证 100% 触发。未采用：直接违背 `AGENTS.md`「不以关键词/正则/启发式做自然语言语义判断或强行扩大写范围」约束，且容易在作者纯讨论或单篇短稿场景误触发多余写入。
- **通过提高 `PROMPT_BUDGETS` 上限追加一段独立的「作品活档案规范」**：最强理由是规则更醒目、改动不必删旧句子。未采用：与原有反主动措辞并存会让模型同时看到互相打架的规则，且增大每轮静态前缀缓存开销；采用原位替换既消除规则冲突，又保持全部预算锁零上调。

## Consequences

- **收益**：
  - 消除系统提示最末尾 `get_default_character_detection()`、`LOOP_WORKING_RULES`、`_BODY_SAVED_SELF_CHECK` 与 `UNIFIED_EXECUTION_PROTOCOL` 的四层叠加压制，恢复大纲/角色/设定活档案的合理主动维护，同时保留反冗余文档（分镜表/说明报告）与反自查反复微调护栏；
  - 明确区分 `update_project(summary)` 简要索引与 `character`/`lore`/`outline` 文件的职责，缓解 `summary` 塞爆与超长失败；
  - `<project_files>` 确定性暴露空资料目录且完全兼容温缓存指纹去重；
  - `PROMPT_BUDGETS` 与 `EXPOSED_TOOLS_SHA256` 均无变更，国际化双轨零退化。
- **代价与后续**：
  - 发布后静态系统提示文本变化会导致当前活跃会话的前缀缓存一次性失效一次，随后跨轮照常命中；
  - 代码修复上线前，若线上数据库 `system_prompt_config` 三条行（尤其是 `screenplay` v5 的「不因写一集自动创建核心大纲」）尚未通过 Admin API 同步更新，中文 `screenplay`/`short`/`novel` 仍会受到 DB 侧旧文案的部分抵消——需在 PR 合并部署 staging 后按本记录第 6 节同步更新 DB 配置并在真实对话里验证新建率恢复情况。
