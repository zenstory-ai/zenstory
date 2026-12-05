# 小语种定向路由 DeepSeek（免费试用 + 美元 Pro 门禁与会话粘性）

关联决策：[减少 DeepSeek 切换与摘要成本](../architecture/2026-11-25-reduce-deepseek-failover-and-summary-cost.md)、[Creem 美元支付接入](2026-11-24-creem-usd-checkout.md)。

## Problem

线上巡检与 11 组实测对照证实：`MiniMax-M3.1-Flash` 在西语、印尼语、越南语等小语种长正文写作中会高频出现多语种字符乱码与 JSON 碎片污染，即便去掉全部工具与提示词、调整温度和推理强度仍无法根治；而生产环境已作为备路配置的 `deepseek-flash` 在相同小语种长正文测试中表现稳定且无乱码污染。但 DeepSeek 白天高峰期单价高于 MiniMax，若直接对所有非中文用户开放，人民币 Pro 订阅用户（支付宝 Zpay 订阅）可能通过切换小语种界面套利。

## Decision

在 `apps/server/agent/core/locale_routing.py` 实现三层确定性路由策略，并通过 `AgentRequestContext.preferred_provider` / `ModelTurnInput.preferred_provider` 显式透传至 `process_stream`、`compaction`、`runner` 与 `FailoverStreamClient`：

1. **6 语小语种白名单**：仅 `id`、`pt`、`es`、`ja`、`ko`、`vi` 触发 DeepSeek 优先路由；`zh`、`zh-TW`、`en` 继续留在主路 MiniMax。
2. **账户资格硬门禁（每轮实时校验）**：仅对 **免费用户**（已受 3 条/天、12 条终身、同 IP 限额及内部 ¥5 日成本兜底约束）或 **当前有效订阅来源为 Creem 美元支付的 Pro 用户** 开放 DeepSeek 优先路由；Zpay 人民币 Pro、兑换码 Pro、管理员手动发放 Pro 及未知来源付费用户一律留在主路 MiniMax（即便该会话在免费阶段曾粘性路由过 DeepSeek，升级人民币 Pro 后立即回收至主路）。
3. **会话级粘性与零迁移持久化**：首轮路由结果写入助手消息的 `message_metadata["llm_provider_route"]`，后续轮次在通过资格门禁的前提下沿用该会话原路由，避免用户会话中途切换 UI 语言导致 Prompt Cache 抖动；无需新增数据库列或 Alembic 迁移，且 `wire_prefix_cache` 已按 `provider_cache_key` 隔离不同供应商与协议面。
4. **故障回退与开关**：当 DeepSeek 出现故障或熔断时，既有 `llm_failover` 的 5 分钟瞬时切槽与熔断器仍自动回退至 MiniMax；提供 `LLM_MINOR_LOCALE_DEEPSEEK_ENABLED` 环境变量作为紧急开关（默认开启，当环境未配置 DeepSeek 供应商或仅单供应商时自动无操作）。

## Alternatives considered

1. **同时加入文本 Unicode 汉字比例脚本检测**：可在免费用户切换小语种界面写中文时再加一层兜底；但免费账户已有 12 条终身与每日限额，总差价极低（约 ¥0.1–0.2），且首版仅靠支付币种门禁已将人民币 Pro 套利空间降至 0，避免不必要的误判复杂度，留作后续按巡检数据按需追加。
2. **在 `chat_session` 表新增 `pinned_llm_provider` 列**：查询更直观，但需要生产发布前手工执行 Alembic DDL 迁移与双环境对齐；复用 `ChatMessage.message_metadata`（已有 `(session_id, created_at)` 索引）零迁移上线且同样持久。

## Consequences

- **收益**：6 个小语种的免费试用与美元 Pro 创作者默认走 `deepseek-flash`，彻底避开 MiniMax 小语种长文乱码；人民币 Pro 与中/繁/英流量继续走 MiniMax，守住成本边界；Prompt Cache 命中率与故障切换能力保持完整。
- **代价**：每轮写作请求前增加一次轻量只读 DB 查询（订阅/历史/最近助手消息元数据，在 PostgreSQL 路径已 offload 到工作线程）；人民币 Pro 用户即便手动切换到小语种界面也仍使用 MiniMax。
