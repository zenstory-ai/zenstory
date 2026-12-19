# Agent Note: 素材库短篇适配与 50 万字上限放开

Status: implemented

本文记录素材库第一阶段优化：**支持商业短篇的识别、分节与全文无损直出拆解**，并将付费单本字数上限从 30 万字放开至 50 万字。长篇默认阶段开关（[素材拆解按阶段细分开关](../../implemented/feature/2026-09-27-material-decompose-stage-defaults.md)）与免费试拆全部风控不变量（[免费试拆安全上线](../../implemented/feature/2026-11-06-material-trial-safe-launch.md)）保持不变。

## Problem

1. **短篇适配差**：
   - `services/material/novel_text.py`（及前端镜像 `novelChapterSplit.ts`）遇到无章节标题的纯文本短篇，或商业短篇常见的中文序号（`一、`）、连续裸数字分节（`1`/`01`）、视角方括号标（`【男主视角】`）会直接报 `ERR_MATERIAL_NO_CHAPTERS` 或切分异常。
   - 所有上传素材均走长篇分章管线，1 万字商业短篇被切碎提取，且 `extract_novel_meta_task` 容易对现代世情/复仇短篇硬凑修炼体系与世界观。
2. **字数上限停在 30 万字**：
   - `MAX_TEXT_CHARACTERS = 300_000` 拦住了 30–50 万字的常见中长篇参考样本。

## Decision

1. **短篇分节增强与 50 万字上限**：
   - `apps/server/api/materials/constants.py`（`MAX_TEXT_CHARACTERS = 500_000`）、`apps/web/src/lib/materialUploadValidation.ts`（`MATERIALS_UPLOAD_MAX_CHARACTERS = 500_000`）与全部 9 语种 `materials.json` 统一提至 50 万字；免费试拆上限（前 3 完整章、≤15,000 字、¥1 终身预算、每信任 IP 每日 1 次）不变。
   - `novel_text.py` 与 `novelChapterSplit.ts` 同步支持中文序号、连续裸数字分节（仅在无标准章标题且数字构成连续序列时启用）、视角方括号标；对 100–30,000 字且无任何标题的短篇按单篇（`chapter_number=1, title="全文"`）入库，超过 30,000 字仍无标题继续报 `ERR_MATERIAL_NO_CHAPTERS`。
2. **基于 LLM 的长短篇题材路由（不按字数一刀切）**：
   - 新增 `classify_novel_format_task`（`apps/server/flows/atomic_tasks/parsing/novel_classification_tasks.py`）与模板 `novel_classification.j2`：读取书名、结构元信息与开篇/结尾片段，对照 `oh-story` 题材特征输出 `novel_type`（`web_short` / `web_long`）与 `detected_genre`，持久化至 `Novel.source_meta`（重试直接复用，零数据库迁移）。
   - 当分类为 `web_short` 且入库总字数 `<= 50_000` 时，由 `StageExecutor` 路由至短篇无损直出管线；其余情况（所有长篇、长篇前 3 章试拆、超过 5 万字的超长文本）完全沿用 `main` 既有长篇链路与默认开关，对现网长篇零改动。
3. **短篇无损全文直出管线（`short_novel_analysis_flow`）**：
   - 全文一字不截通读，分 2 次前缀友好调用（`short_novel_core.j2` + `short_novel_structure.j2`，单篇 ~¥0.04）：
     - Call 1 产出结构化短篇 `synopsis`（故事核、情绪走法、五段结构、完整梗概）、分节摘要与 10–25 条高信号 `plots`。
     - Call 2 产出 3–6 个 `stories`、1–2 条 `storylines`、核心 `characters`（免费试拆仍受 `TRIAL_MAX_CHARACTER_ENTITIES=5` 约束），以及严格不幻觉的可选 `golden_fingers` / `world_view`。
   - 短篇直出默认产出完整剧情、情节点与故事线，并向对应 `IngestionJob` 写入 `SHORT_DIRECT_ENABLED_STAGES` 快照，保证前端详情页直接可见。
4. **API 与前端适配**：
   - `MaterialListItem` 与 `MaterialDetailResponse` 暴露 `novel_type`、`detected_genre`。
   - `MaterialCard` 展示中性形态/题材 `Badge`，`MaterialOverview` 在允许列表元数据区展示作品形态与识别题材，`MaterialContentDetail` 兼容预格式化的短篇 `chapter_range`（如 `第1节 - 第3节`、`全文`），不重复拼接 `第 ... 章`。

## Alternatives considered

- **按纯字数阈值（如 ≤3 万字）分流短篇/长篇**：零额外 LLM 调用，但会把长篇前 3 章试拆（~9,000 字）或连载开篇误判为短篇；改由轻量 LLM 分类（~¥0.003）同时符合仓库“自然语言语义判断交由模型”原则。
- **在同一批次同时重写长篇 Stage 1 / Stage 2A 并默认重开长篇剧情拆解**：一步到位但改动面过大、直接牵动现网长篇断点恢复与计费稳定性；拆为独立后续批次（备份已保留在 `backup/material-full-pipeline`），先以零长篇回归风险交付短篇与 50 万字。

## Consequences

- **收益**：商业短篇（有/无章节标题）可直接上传并获得高信噪比全文拆解（含故事核、五段结构、剧情、故事线、情节点、角色）；付费单本支持至 50 万字；现网长篇主链路零改动。
- **代价与约束**：每次新拆解增加 1 次轻量体裁分类调用（~¥0.003，重试复用缓存）；长篇剧情拆解重开留待下一批次单独在 staging 压测后推进。
