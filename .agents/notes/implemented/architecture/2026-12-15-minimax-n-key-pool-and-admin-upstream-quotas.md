# MiniMax N 凭证池与 Admin 上游实时额度看板

## Problem

1. 现有 MiniMax 凭证路由（`agent/core/llm_providers.py` 与 `agent/core/llm_failover.py`）将凭证写死为 `primary` / `secondary` 两把 Key，未来新增第 3、第 4 个订阅账号时必须改代码，不利于按需扩充。
2. 线上使用 MiniMax M Plan（Build 档 5 小时 + 7 天周限额）及 DeepSeek 备用通道，但 ZenStory Admin 后台（`UsageCostPage`）仅展示内部账本统计，无法直接查看上游各凭证的实时周额度消耗、5 小时窗口余量、重置时间、冷却状态或 DeepSeek 账户余额，运维核对水位需反复登录供应商控制台。

## Decision

1. **MiniMax N 凭证池（100% 向后兼容）**：
   - 在 `agent/core/llm_providers.py` 新增 `KeyPoolEntry` 与 `minimax_key_pool()`：保留 `MINIMAX_API_KEY`（`primary`，必配）与 `MINIMAX_SECONDARY_API_KEY`（`secondary`，支持 `MINIMAX_API_KEY_2` 作为别名），自动扫描 `MINIMAX_API_KEY_3`、`MINIMAX_API_KEY_4`…（槽位 `key_3`、`key_4`…）。
   - 权重规则：仅 2 槽且未设 `MINIMAX_KEY_WEIGHT_*` 时完全沿用 `MINIMAX_SECONDARY_KEY_WEIGHT_PERCENT`（默认 20）；存在 3+ 槽或显式设置 `MINIMAX_KEY_WEIGHT_<n>` 时按各槽权重加权分配（默认 100 均分，`0` 即时摘流）。
   - 会话 Redis 黏性路由、单轮内存锁、平滑加权轮询（unkeyed 调用）均泛化至任意 N 槽；若已绑定槽位被摘流（权重 0）或移除，Redis 黏性读取会自动重抽并覆盖。
   - `other_keys(provider)` 按循环顺序返回全部其余活跃槽位；`llm_failover.py` 的单槽冷却与接管顺次遍历所有未冷却的活跃槽位，仅当全部活跃槽均冷却时才计为供应商失败并切备用供应商；同时暴露 `cooling_key_slots(provider_name, key_slots)` 供 Admin 只读观测。
2. **Admin 上游实时额度服务与接口（严格超级管理员鉴权）**：
   - 新增 `services/usage/admin_upstream_quota_service.py`，并发拉取：
     - MiniMax N 凭证池内每个槽位的 `/v1/token_plan/remains`（解析 `weekly` 与 `5h` 双窗口已用/剩余百分比、起止与重置时间戳、剩余秒数、已过进度及 5% 进度后的预计满周消耗率），并附带各槽权重占比与实时冷却状态。
     - DeepSeek 凭证按 `DEEPSEEK_BASE_URL` 智能识别：直连 `deepseek.com` 时查询 `/user/balance` 预付费余额；指向 `minimaxi.com` / `minimax.io` 且与某个 MiniMax 槽共用 Key 时标注 `shared_account`（避免重复请求与 404）；独立 MiniMax Key 则查询其 `/v1/token_plan/remains`；其他自定义网关返回 `unsupported`。
   - 所有错误消息均经密钥脱敏，响应与日志永不返回 API Key 或片段。
   - 在 `api/admin/usage.py` 新增 `GET /api/admin/usage/upstream-quotas?refresh=false`，严格受 `Depends(get_current_superuser)` 保护，并接入 `cached_admin_analytics`（60 秒短 TTL，支持刷新穿透）。
3. **Admin 前端展示**：
   - 在 `UsageCostPage.tsx` 顶部接入「上游凭证实时额度」卡片网格，自动随 N 号池渲染，展示 MiniMax 周额度/5 小时进度条、北京时间重置时间与倒计时、预计满周消耗、冷却状态以及 DeepSeek 余额/共用状态，并与页面顶部刷新按钮联动。

## Alternatives considered

- **单环境变量逗号/JSON 列表（`MINIMAX_API_KEYS=k1,k2,k3`）**：配置集中、只需维护一个变量；但在 Railway Variables 面板里修改/轮换或摘流单个长 Key 时容易误改整串影响全部线上凭证，因此采用独立编号环境变量，并保留现有 `MINIMAX_API_KEY` + `MINIMAX_SECONDARY_API_KEY` 零迁移兼容。
- **把上游额度也抽象适配 Claude / OpenAI 订阅接口**：Claude（`claude.ai/api/oauth/usage`）与 OpenAI（Codex OAuth）均为消费级个人 OAuth 私有接口，协议与鉴权不适用于商业多用户后端；本次对内保持通用的 `windows[]` + `balances[]` 数据结构，但只实现当前真实使用的 MiniMax 与 DeepSeek 适配器，避免过度设计。

## Consequences

- **收益**：后续扩容至 3、4… 个 MiniMax 账号只需在云平台新增 `MINIMAX_API_KEY_3` 等变量，路由、冷却接管与 Admin 实时看板自动生效；运维可在后台直观监控双窗口水位、重置时间与冷却状态。
- **成本**：Admin 页面多 1 次受 60 秒缓存保护的只读请求，上游接口异常时按单卡 fail-soft 降级展示错误，不影响原有账本指标加载。
