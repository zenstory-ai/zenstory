# 短剧视觉分镜与视频提示词官方技能（借鉴 drama-skills）

Status: implemented

关联：[2026-12-01-builtin-default-official-skills](2026-12-01-builtin-default-official-skills.md)（官方技能默认启用）、[2026-12-01-p1-2-skill-catalog-and-chapter-format-guards](../bug-fix/2026-12-01-p1-2-skill-catalog-and-chapter-format-guards.md)（L1 目录项目作用域过滤与 L2→L3 召回）、[2026-11-29-prompt-craft-v2-and-l3-genre-packs](2026-11-29-prompt-craft-v2-and-l3-genre-packs.md)（L3 资源 CAS 与 `--create` 运维工具）。

## Problem

1. **短剧工作流停在剧本正文**：ZenStory 既有 4 个官方短剧技能（`短剧改编分析`、`短剧故事概要生成`、`短剧分集集纲生成`、`短剧剧本正文生成`）覆盖到剧本成稿即止；海外付费用户明确反馈需要基于剧本继续产出面向 Seedance 2.6 等视频模型的提示词，并包含景别（shot type）、机位角度（camera angle）、运镜以及角色参考图关联。
2. **模型语法更新快且不能塞进静态前缀**：Seedance 2.6/2.5/2.0、Kling 4.5/4.0、MiniMax H3、Wan 3.0 各自有不同的输入互斥规则、时间轴写法与参考图槽位语法（`@ImageN`/`@图片N`、`<Picture N>`、`图N`），若直接写进静态系统提示既会击穿预算锁，也无法随模型迭代快速更新。
3. **开源 `drama-skills` 不能原样照搬**：`drama-skills` 面向本地 CLI、Python 校验脚本、固定中文目录与外部 API 投产，拆成 12 个技能且强依赖本地脚本和中文机读标记；而 ZenStory 是 9 语言纯文本 Web 工作台，单轮最多加载 3 个技能且不执行脚本。

## Decision

复用既有「默认内置官方技能 + L1/L2/L3 渐进式加载 + `update_official_skill_content.py --create`」机制，零数据库迁移、零工具 schema 变更，向短剧目录新增 2 个官方技能（官方目录由 20 项扩至 22 项）：

1. **技能边界与 L3 拆分**（实际正文与 L3 资源存数据库，不入 Git）：
   - `短剧视觉与分镜`（整合视觉设定、连戏锁、角色参考图链接登记、设定图提示词与分镜/首尾帧提示词；挂载 4 份去 CLI 化 L3 参考文件：`visual-assets-and-locks.md`、`image-sheet-prompts.md`、`storyboard-shot-craft.md`、`keyframe-prompts.md`）。
   - `短剧视频提示词`（支持从分镜或直接从单场剧本起草，按目标模型输出「参考图挂载清单（保留角色卡图片 URL 与槽位映射）+ 纯净可复制提示词正文」；挂载 9 份 L3 参考文件：2 份通用指南 + `seedance-2.6.md`、`seedance-2.5.md`、`seedance-2.0.md`、`kling-4.5-preview.md`、`kling-4.0.md`、`minimax-h3.md`、`wan-3.0.md`）。
   - 明确要求遵守既有文件边界：正文剧本用 `write_chapter(file_type="script")`；只要产出完整单场或整集的分镜、设定图提示词或视频提示词，默认先查后建并复用项目顶层统一目录（中文 `分镜与提示词`、英文 `Storyboards & Prompts`，按当前项目语言命名），经 `create_file(file_type="folder")` 与 `create_file(file_type="document", parent_id=<目录id>)` 归档，严禁散落根目录或混入「剧本」「素材」；仅在纯语法问答、试写 1–2 镜或作者明确不建文件时聊天直出。明确如实告知用户主流视频模型通过上传参考图 + 槽位标签引用而非直接抓取文本内 URL，同时在参考清单中原样保留角色卡提供的图片链接。
2. **9 语种翻译表同步更新**（`apps/server/config/official_skill_translations.py`）：
   - 在全部 8 份非简中翻译表补齐 `短剧视觉与分镜` 与 `短剧视频提示词` 的地道本地化名称与简介（英文为 `Short-Drama Visuals & Storyboard` 与 `Short-Drama Video Prompts`），确保无 CJK 泄漏、无重名冲突且支持全部 9 语种检索与反向映射。
3. **L1 目录作用域与 L3 模型卡召回提示**（`apps/server/agent/skills/context_injector.py`）：
   - 将两项新技能加入 `OFFICIAL_SKILL_SCOPE_LABELS`（`[仅短剧剧本]` / `[Screenplay only]`）与 `OFFICIAL_SKILL_EXCLUSIVE_PROJECT_TYPES`（`frozenset({"screenplay"})`），仅在短剧项目 L1 目录展示，避免污染长篇与短篇小说项目的系统提示前缀（其他项目类型显式点名仍可加载）。
   - 在 `CATALOG_HEADER_LINES` / `CATALOG_HEADER_LINES_EN` 的第 2 步 L3 召回说明中补充「目标视频模型参考文件」提示，确保模型命中 Seedance 2.6 等点名需求时主动调用 `read_skill_resource` 读取对应模型卡。

## Alternatives considered

- **在 `screenplay` 默认项目模板新增「图片提示词 / 视频提示词」文件夹**：最强理由是新建短剧项目即显性展示提示词能力、归档位置固定。未采用：会令短剧默认目录膨胀至 7 个、对纯实拍文字编剧造成空目录干扰，且不覆盖存量老项目；改由技能在首次实际产出完整单场/整集分镜或提示词时按需自动创建并复用 1 个统一目录（`分镜与提示词` / `Storyboards & Prompts`），既保住纯编剧项目树整洁，又保证新老项目归档一致。
- **把 `drama-skills` 的 `assets` / `image-prompts` / `storyboard` / `video-prompts` 原样拆成 4 个官方技能**：最强理由是与开源仓库结构一一对应、职责更细。未采用：ZenStory 单轮最多加载 3 个技能（`MAX_LOADED_SKILLS_PER_REQUEST = 3`），4 个下游技能叠加剧本技能会让单轮连贯拆分镜 + 出视频提示词撞上限，同时增加 Web 端技能列表噪音。收敛为 2 个技能后，单轮可无缝完成「剧本 → 分镜 → 视频提示词」。
- **合并成 1 个「短剧分镜与视频提示词」大技能**：最强理由是用户只需认识 1 个技能名。未采用：分镜 + 视觉设定 + 生图提示词 + 9 份视频模型卡合计资源文件逼近单技能 20 文件上限，L2 指令也会过长，且用户仅想直接从已有剧本/分镜写 Seedance 2.6 提示词时会拉入无关分镜规则。
- **把图片上传托管成公网 URL 供外部视频模型抓取**：最强理由是用户可直接粘贴工作台生成的公开链接。未采用：ZenStory 上传走私有 S3，开放公网匿名外链会引入图床滥用、鉴权与合规风险，且 Seedance 2.6 等视频模型本身采用上传图片 + `@ImageN` 槽位引用机制，不依赖提示词文本内 URL。

## Consequences

- **收益**：`app.zenstory.ai` 的 9 语种短剧用户无需配置本地 CLI 或 API 即可直接将剧本推进至分镜与主流视频模型（含 Seedance 2.6）提示词，支持继承角色卡外貌设定与图片链接；零表结构迁移、零工具 schema 变更、14 项静态提示预算锁零膨胀；后续新增视频模型只需通过 `update_official_skill_content.py` 增补 L3 参考文件即可生效。
- **代价与后续**：官方技能正文与 L3 资源需通过 `update_official_skill_content.py --create` 分别同步到 staging 与授权后的 production 数据库（在落库前，代码里的翻译与作用域条目处于幂等休眠状态，不影响既有 20 项技能）；跨镜出图出片与剪辑仍由开源 `drama-skills` 承接。
