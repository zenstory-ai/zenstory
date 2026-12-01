# P1-2：技能目录项目类型区分、L3 题材包两步召回与正文重复章标题/空行确定性护栏

## Problem

2026-11-29 发布后的 44.5 小时生产审计暴露三类高频质量漂移：

1. **短篇项目跨技能误召回与直角引号漂移**：在短篇项目（`project_type="short"`，会话 `6fa50a39`）中，模型跳过 `load_skill('短篇写作')`，直接猜路径连续调用 `短剧故事概要生成` 的 4 份资源文件，直到第 3 轮才读到 `短篇写作/references/题材-世情打脸.md`；同时在无历史章节的新短篇中擅自输出直角引号 `「」`，迫使作者专门要求转为全角双引号 `“”`。
2. **长篇 `write_chapter` 重复章标题与空行漂移**：在长篇项目（会话 `54f4c02e`）使用 `write_chapter` 重写章节时，尽管作者连续 3 次明确要求「正文中不要有空行」「不要私自增加章标题在正文前面」，模型仍反复在 `<file>` 首行写入重复章标题并在段间插入空行。
3. **L3 题材包二次召回偏低**：在已加载 `续写正文` / `创建大纲` 等技能的会话中，因目录文案仅写「按需」，大量轮次停留在 `load_skill` 而跳过紧接着的 `read_skill_resource(references/题材-*.md)`（仅 5 会话 / 6 次读取）。

## Decision

1. **L1 技能目录显式标注项目类型边界、强化两步 L2→L3 召回并支持按 `project_type` 确定性过滤**（`apps/server/agent/skills/context_injector.py`）：
   - 在 `CATALOG_HEADER_LINES` / `CATALOG_HEADER_LINES_EN` 中明确两步调用契约：（1）严格按当前项目类型先调 `load_skill`，点名「短篇不是短剧，切勿误调 `[仅短剧剧本]` 技能」，并明确禁止跳过 `load_skill` 直接猜路径调用 `read_skill_resource`；（2）`load_skill` 返回的 `resources` 包含匹配题材或阶段的参考文件（如 `references/题材-*.md`）时，首次排纲或动笔前立即调 `read_skill_resource` 读最匹配的 1 份再动手，不停在 `load_skill`。
   - 对官方原名且有明确项目类型归属的技能追加确定性作用域标注（`[仅短篇]`、`[仅短剧剧本]`、`[短剧改编]`、`[长篇正文]`、`[长篇大纲]` 及英文无 CJK 对应标签）；通用官方技能、用户自建、社区及自定义改名技能不加标签。
   - `build_skill_catalog` 新增可选参数 `project_type: str | None = None`（默认向后兼容），并由 `AgentService._prepare_loop_turn`（`apps/server/agent/service.py`）通过同会话 `session.get(Project, project_id)`（与随后的 `MessageManager.build_system_prompt` 复用 SQLAlchemy identity map，零额外 SQL 查询）传入当前项目类型；传入已知类型（`novel`/`short`/`screenplay`）时，仅过滤互斥的单一格式官方原名技能（短篇隐藏三项短剧生成技能、短剧隐藏短篇写作、长篇隐藏两者），顺序按 `(user_id, language, project_type)` 严格确定以保住 KV 前缀缓存。
2. **静态提示词在预算锁内原位收紧**（`apps/server/agent/prompts/__init__.py`、`apps/server/agent/prompts/base.py`、`apps/server/agent/loop/prompts.py`）：
   - `GENRE_NORMS["short"]` / `GENRE_NORMS_EN["short"]` 与 `GENRE_NORMS["novel"]` / `GENRE_NORMS_EN["novel"]` 显式指明对应项目类型技能与题材参考（短篇用「短篇写作」、勿调「短剧*」），短篇规范与 `LOOP_WORKING_RULES` 同步收紧中文对白默认 `“”` 规则（严禁擅自用 `「」`）。
   - `OUTPUT_PROTOCOL`、`_LOOP_TOOL_USAGE_FILE_WRITES` 规则 7、`LOOP_WORKING_RULES` 与 `_WEB_FICTION_VOICE`（含英文版）统一对齐「正文首行绝不重复章标题」与「作者要求无空行或已有章节单换行时全程单换行（含场景切换不插空行）」。
   - 全部 14 项静态提示段均严格保持在 `test_prompt_budget_lock.py` 既有字符上限内，不改动上限、不改动 `TOOL_SCHEMAS`。
3. **正文写入的确定性、有界结构格式护栏**（`apps/server/agent/tools/file_ops/crud.py`、`apps/server/agent/stream_adapter.py`）：
   - `strip_duplicate_leading_chapter_title`：仅对应用内 AI 写入的 `draft` 正文（`normalize_quotes=True` 及 `StreamAdapter` 新写/整章替换/中断补存路径）生效，且至少保留一行正文；当首个非空行经去 Markdown `#`/加粗/书名号后与文件标题归一一致，或带有与文件标题相同章号且无句末标点/引号/分句逗号的短标题行时，确定性剥离该首行及紧随空行；散文句（如「第一章的时候……」「第一章：他冷笑一声。」）、异章号、单行文件及非 `draft` 文件（`script`/`outline`/`character` 等）一律不动，幂等执行，且 `_save_new_body` / `_start_abort_save` 在计字前剥离以保证回报字数与落库正文一致。
   - `normalize_ai_draft_blank_lines`：仅对应用内 AI 写入的中文 `draft` 正文生效；当参考正文（当前章旧稿段落数 ≥ 4 时取旧稿，否则取同项目上一章）满足「≥ 4 段且段间零空行」的严格单换行体例，且新稿存在「≥ 4 段且 ≥ 80% 段间为空行」的整章均匀空行漂移时，折叠段间空行并保留首尾换行与 CRLF；稀疏场景空行（< 80%）、双换行项目、英文稿件、无参考首章与非 `draft` 文件原样保留，字数不变且幂等。
   - 不做自然语言关键词解析（不扫描作者聊天文本猜是否要空行或引号），也不在代码中强转合法 `「」` 为 `“”`，保留既有 `utils/cjk_quotes.py` 契约以免误伤明确选用直角引号的作品。

## Alternatives considered

- **在服务端代码里把所有新章的 `「」` 自动改写成 `“”`**：最强理由是能 100% 消除新短篇里的 `「」` 漂移，零依赖模型服从提示词。未采用：若轻小说或港台体例作者明确要求使用直角引号，无条件转换会在保存时静默改坏作者明确要求的正文，且必须引入被 `AGENTS.md` 禁止的自然语言正则判断才能区分「作者要求」与「模型漂移」；同时会破坏 `test_cjk_quotes.py` 对全角引号幂等性的既定契约。因此 `「」` 漂移通过阻断跨技能误召回与强化中英提示词解决，代码层仍只归一 ASCII `"` / 全角 `＂`。
- **只改提示词、不加重复章标题与单换行折叠护栏**：最强理由是改动面最小、不存在误剥离风险。未采用：既有提示词已明确写过「绝不在 `<file>` 内重复写章标题」与「沿用单换行体例」，线上审计仍出现连续三轮违规；对 `draft` 首行同章号标题的纯结构比对和严格单换行参考下的 ≥80% 均匀空行折叠均属有界呈现格式化，边界清晰、误伤概率极低。
- **无论参考章体例如何，一律删除正文所有空行**：最强理由是能兜住所有「不要空行」场景，包括模型在单换行稿件里仅插 1–2 个场景空行的情况。未采用：双换行作品、英文小说以及允许场景切换空行的中文作品会被静默破坏排版；仅在参考章严格零空行且新稿 ≥80% 均匀空行时折叠，其余靠收紧后的提示词约束。

## Consequences

- **收益**：短篇/长篇/短剧的官方技能在 L1 目录具备清晰边界且支持按项目类型确定性过滤；两步 `load_skill` → `read_skill_resource` 路径与防猜路径规则直接进入静态目录头；`write_chapter` 新建与整章替换不再在正文顶部残留重复章标题，严格单换行长篇重写也不再被整章双换行破坏排版，字数回执与撤销锚点保持一致；14 项静态提示预算锁与 `EXPOSED_TOOLS_SHA256` 零变动。
- **代价**：若单换行项目里模型仅插入 1–2 处场景切换空行（< 80%），或全新首章无参考章节时出现空行/直角引号漂移，仍依赖收紧后的提示词由模型遵循；流式打字期间编辑器仍短暂显示模型原始首行，待保存结束事件刷新为服务端清理后的正文（与既有引号归一、首段缩进补齐一致）。
