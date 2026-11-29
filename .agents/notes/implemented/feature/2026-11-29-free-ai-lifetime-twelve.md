# 免费版 AI 消息增设终身 12 条体验上限（保留每日 3 条）

## Problem

生产数据统计显示，免费账号「每日 3 条、永久重置」规则下，7.4% 活跃 ≥4 天的未付费用户消耗了全部免费模型成本的 49.4%（单人最高连用 20 天烧 ¥44.09、最长连用 45 天）；与此同时，真实付费用户的转化窗口高度集中：自实行每日 3 条以来（11/15 至今）100%（18/18）的付费用户在发出 ≤7 条免费消息内完成转化，11 月全月 100% 在 ≤10 条内完成转化。继续向长期不付费账号每日无限重置免费额度，几乎不带来新增转化，反而持续消耗模型成本。

本决策在[免费版每日 AI 消息调整为三条](2026-10-13-free-ai-three-per-day.md)与[同网络免费共享额度](2026-11-05-free-account-network-shared-quota.md)基础上叠加终身上限，不降低免费试用期的单轮写作质量，也不改动 Pro 与其他自定义付费方案权益。

## Decision

- **双锁策略（仅限 `free` 方案）**：免费账号保留 **每日最多 3 条** AI 消息（北京时间 00:00 重置，防新号首日刷号爆发），同时新增 **终身累计最多 12 条**体验上限（`ai_conversations_lifetime = 12`）。用满 12 条后不再每日重置；阅读、手写编辑、历史版本与 TXT 导出继续免费保留。Pro 及其他自定义付费方案默认 `ai_conversations_lifetime = -1`（不限），且 Pro 期间对话不消耗免费终身计数。
- **数据模型与历史回填迁移（`20261129_000000`）**：
  - `usage_quota` 新增非空整型列 `ai_conversations_lifetime_used`（默认 `0`）；
  - 迁移时按各账号历史在 `chat_message`（含冷归档表 `chat_message_archive`）中已发出的 `role = 'user'` 消息数直接回填 `ai_conversations_lifetime_used`，并与当前 `ai_conversations_used` 取较大值，使历史已超 12 条的长期未付费老账号上线即自然停止每日刷新；
  - 锁定并更新 `subscription_plan` 中 `free` 方案的 `features.ai_conversations_lifetime = 12`，保留其余 JSON 字段。
- **原子预扣、返还与独立错误码**：
  - 复用 `QuotaService.reserve_ai_conversation` / `release_ai_conversation` 既有事务：免费账号在同一条原子 `UPDATE` 中同时校验 `ai_conversations_used < 3` 与 `ai_conversations_lifetime_used < 12` 并同步 `+1`；无产出失败或优雅停止返还时同步 `-1`（跨北京零点返还不扣减新日 `ai_conversations_used`，但仍按幂等预扣记录退还 `ai_conversations_lifetime_used`）；
  - 终身额度用尽时返回独立错误码 `ERR_QUOTA_AI_LIFETIME_EXCEEDED`（HTTP 402），区别于当日耗尽 `ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED`；
  - 免费试用期单轮工具步数与墙钟上限维持不变，避免削弱试用体验影响转化；同时将免费账号内部每日成本兜底 `FREE_DAILY_BUDGET_UNITS` 从 ¥15 下调至 **¥5**（继续严格内部静默，不向用户展示金额、比例或第二套额度）。
- **前端与文档一致呈现**：
  - `/api/v1/subscription/quota` 的 `ai_conversations` 增量返回 `lifetime_used` 与 `lifetime_limit`，`/api/v1/subscription/catalog` 的 `entitlements` 增量返回 `ai_conversations_lifetime`（向后兼容旧前端）；
  - 当今日 3 条用完且终身仍有余量时，保留「北京时间明天 00:00 恢复」提示并展示体验总进度；当 12 条全部用完时，**不再显示明日重置时间**，明确告知免费 AI 写作体验已全部用完并引导升级 Pro；
  - 同步更新顶栏额度徽章、聊天额度卡、首页拦截弹窗、订阅页、定价页、管理后台方案配置及中英文帮助文档。

## Alternatives considered

- **取消每日 3 条，改为一次性赠送 10–15 条体验包**：虽然最直观，但会把每个新注册账号的首日爆发额度抬高 3–5 倍，显著放大换号刷量与一日游客（占未付费用户 75.6%）的成本风险，因此拒绝。
- **同步收紧 Free 单轮工具步数（如 10 步 / 180 秒）**：可进一步限制单条消息最坏成本，但可能削弱免费用户在有限 12 条体验内感受完整长文写作能力的转化效果，因此本批暂不做，先观察终身 12 条上线后的成本与转化表现。
- **存量老账号从 0 重新计 12 条**：实现无需历史回填，但会让现有头部长期未付费账号再白用 4 天，违背立即筛选与清退长期白嫖用户的目标，因此选择按历史消息数直接回填。

## Consequences

- **收益**：在不提高单号首日刷量价值、不牺牲试用写作质量的前提下，截断长期高频免费账号的无限续命成本（基于近 14 天真实消耗测算可直接节省 ~35% 免费模型成本），同时 100% 覆盖 11 月全部真实付费用户的转化前试用需求。
- **成本与注意项**：需执行一次带历史消息回填的 Alembic 迁移，发布前须在 Staging PostgreSQL 验证迁移、幂等性、回滚与前后端展示；少量历史免费消息恰好超过 12 条且从未付费的老账号将在上线后立刻进入升级提示态（原有作品与导出不受影响）。
