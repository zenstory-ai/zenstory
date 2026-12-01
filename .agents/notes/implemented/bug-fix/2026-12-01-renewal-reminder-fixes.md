# Pro 续费提醒全链路修复（邮件文案、到期后横幅、编辑器提示、OAuth 深链与定时补跑）

Status: implemented

## Problem

2026-12-01 对生产环境续费提醒（邮件与工作台横幅）的只读审计发现：两套机制虽然没有后端报错，但 29 位已到期的付费 Pro 作者里只有 1 位续费（3.4%），且在文案、接口契约、触达位置、登录回跳和调度稳定性上存在五处明确缺陷：

1. **邮件文案与 `#534` 免费版 12 条终身体验上限矛盾**：邮件仍向所有用户承诺「到期后回到免费版，每天可以发 3 条 AI 消息」，但生产里 81.7%（58/71）的付费 Pro 作者 `usage_quota.ai_conversations_lifetime_used >= 12`，到期后会直接触发 `ERR_QUOTA_AI_LIFETIME_EXCEEDED`（0 条可用）。旧文案既削弱续费紧迫感，又与实际行为冲突。
2. **到期后站内提示立即消失且旧状态文案成死代码**：Pro 到期后 `GET /api/v1/subscription/me` 直接清空套餐信息（`tier="free", status="active", current_period_end=None, days_remaining=None`），导致 `useRenewalReminder` 返回 `null`、`subscriptionEntitlements.ts` 的 `expired` 分支不可达，回归的已到期 Pro 作者静默落回免费版。
3. **只放首页横幅，编辑工作台无到期感知**：`Login.tsx` 会把已有项目的老用户直接送进 `/project/:id` 绕过 `/dashboard`；编辑器聊天栏顶部 `QuotaBadge` 只显示中性 `∞`，剩余 7 天内或刚到期时没有任何续费入口。
4. **Google OAuth 丢失邮件深链与归因**：未登录的 Gmail 用户点击 `/dashboard/billing?plan=pro&source=renewal_email` 被转到 `/login` 后，点 Google 登录只读 `/login` 的 query，丢弃了 `location.state.from`，回调后落到 `/dashboard`，丢失自动打开结账弹窗与 `renewal_email` 归因。
5. **GitHub Actions 整点调度漂移 + 单日精确匹配脆弱**：`0 2 * * *` 与 `0 6 * * *` 处于 UTC 整点拥堵高峰，实际执行延迟 6.5–12.7 小时并多次跨过北京时间午夜；`_find_candidates` 只匹配精确单日（`+3` / `-1`），单次大延迟就会永久漏发一整天人群。此外 `validate_email` 位于 `try` 块外，单个异常邮箱会中断整批发送。

## Decision

1. **邮件文案按账号免费终身额度动态渲染**（`apps/server/services/infra/email_client.py`、`apps/server/services/subscription/renewal_reminder_service.py`）：
   - `_find_candidates` 左连接 `usage_quota` 读取 `ai_conversations_lifetime_used`，与免费版 `12` 条终身上限（`DEFAULT_FREE_PLAN_FEATURES`）比较。
   - 剩余 `0` 条时，中英文到期前/后邮件均明确告知免费 AI 体验额度已用完、到期后暂停 AI 写作、已有作品和文件仍可打开编辑、续费立即恢复不限条数 AI 写作；剩余 `>0` 条时，准确说明剩余免费体验条数与 12 条终身上限（剩余 ≥3 条时注明每天最多 3 条）。绝不展示内部 ¥5 成本熔断兜底。
   - `validate_email` 移入 `try` 块内，单个异常地址仅标记该条失败，不中断同批次其余作者发送。
2. **向后兼容扩展 `/api/v1/subscription/me` 并补齐到期后横幅与状态文案**（`apps/server/api/subscription.py`、`apps/web/src/types/subscription.ts`、`apps/web/src/lib/subscriptionEntitlements.ts`、`apps/web/src/hooks/useRenewalReminder.ts`、`apps/web/src/components/subscription/RenewalReminderBanner.tsx`）：
   - 保留已到期 Pro 用户的 `tier="free"` 与 `status="active"`、`current_period_end=None`、`days_remaining=None`，新增可选字段 `last_expired_plan` 与 `expired_at`：仅当最近一条付费套餐行状态为 `expired`（排除 `cancelled`）且距到期不超过 30 天时返回。接口先调 `get_user_plan` 再读订阅行，确保到期后首次请求即落盘 `expired` 并返回字段。
   - `useRenewalReminder` 新增 `expired` 档位（按 `accountId + expired_at + expired` 独立记忆关闭），在工作台首页展示「你的 Pro 已于 M月D日到期」与「续费恢复无限 AI 创作」横幅，点击带 `source=renewal_reminder` 与月付意图跳往账单页。
   - `getSubscriptionStatusLine` 在 `tier === "free"` 且存在 `last_expired_plan` 时展示「Pro 已于 M月D日 到期，现在是免费版」（无日期时回退既有 `expired` 文案），重新激活设置页与账单页的到期状态提示。
3. **编辑工作台聊天头补齐轻量到期/已到期续费胶囊**（`apps/web/src/components/subscription/QuotaBadge.tsx`）：
   - 仅在 `compact` 模式（`ChatPanelHeader`）复用 `subscriptionQueryKeys.status()` 缓存：有效 Pro 剩 `<= 7` 天时，用可点击的 `Pro 剩 X 天` / `今日到期` 警告胶囊替换 `∞`；最近 30 天内已到期 Pro 显示 `Pro 已到期` 胶囊。
   - 胶囊直接链接 `/dashboard/billing?plan=pro&source=renewal_reminder_editor`（在线支付关闭时降级 `/dashboard/billing?source=renewal_reminder_editor`），点击写入 `payment_cycle_intent=month` 并记录 `renewal_reminder_editor` 曝光与点击；超过 7 天仍保持静默 `∞`。
4. **Google OAuth 跨跳保留并校验 `state.from`**（`apps/web/src/lib/authFlow.ts`、`apps/web/src/pages/Login.tsx`、`apps/web/src/pages/OAuthCallback.tsx`）：
   - 点击 Google 登录前，将 `location.state.from` 规范化为安全站内相对路径（拒绝外域 URL、`//` 协议相对路径、反斜杠、控制字符以及 `/login`、`/auth/callback` 等认证循环路径）连同可选账号归属 `fromUserId` 写入 `sessionStorage`（无 `from` 时清理旧值）。
   - `OAuthCallback` 单次消费该记录，在校验账号归属通过后优先跳回原路径；无有效回跳路径时沿用既有 `planIntent` 与 `/dashboard` 逻辑。
5. **错峰 GitHub Actions 调度并加有界补跑窗口**（`.github/workflows/renewal-reminders.yml`、`apps/server/services/subscription/renewal_reminder_service.py`）：
   - cron 从整点 `0 2 * * *` / `0 6 * * *` 调整为 `17 1 * * *`（09:17 BJT）与 `23 5 * * *`（13:23 BJT），避开 UTC 整点拥堵高峰。
   - `_find_candidates` 从单日精确匹配拓宽为有界 3 天补跑窗口（`before_expiry`：到期前 1–3 个北京日；`after_expiry`：到期后 1–3 个北京日），继续由按计费周期加行锁的 `subscription_history` 认领去重；`_claim` 增加状态校验，且保持失败发送不自动重试以避免重复发信。

## Alternatives considered

- **将已到期 Pro 的 `/subscription/me` 直接改成 `status="expired"` 或 `tier="pro"`**：最强理由是不用新增字段，前端既有 `status === "expired"` 分支直接生效。未采用：会破坏现有依赖 `tier === "free"` 与 `status === "active"` 判断当前实际权益和 UI 状态的客户端与测试契约，且在滚动发布期间会导致旧版前端误判免费用户权限。
- **在编辑器里单独加一整条横幅（类似首页 `DashboardBanner`）**：最强理由是视觉更醒目。未采用：编辑器高度宝贵且 `DESIGN.md` 与此前决策明确约束续费横幅不挤占编辑区，替换聊天头 `∞` 胶囊既无额外纵向占位，也能在 300px 窄栏与 390px 手机端保持零折行、零溢出。
- **把 `from` 编码进 OAuth `state` 查询参数经后端透传**：最强理由是不依赖浏览器 `sessionStorage`。未采用：需要改动后端 OAuth 协议与回调重定向校验面；现有 `oauth_plan_intent` 已采用 `sessionStorage` 同标签页传递且验证稳定，沿用同一机制改动最小、安全边界清晰。
- **发送失败（`delivered=false`）时在补跑窗口内自动重试**：最强理由是临时网络抖动后能补发成功。未采用：Resend 超时场景无法确认对端是否已投递，自动重试会引入重复发信风险，违背既有「宁可漏发也不重复发」与不自动重试外部付费接口的原则。

## Consequences

- 收益：续费邮件不再给出与 12 条终身上限矛盾的承诺；已到期 Pro 作者回到首页或编辑器都能立即看到明确的到期日期与续费入口；Gmail 作者点击邮件深链走 Google 登录不再丢失结账弹窗与 `renewal_email` 归因；GitHub Actions 延迟跨天时 3 天补跑窗口兜底且不重复发信。
- 代价：`/subscription/me` 对已到期订阅多一次按 `plan_id` 查询（仅发生在已失效非免费行）；编辑工作台在 `compact` 模式下会读取一次共享的 `subscription-status` 缓存（与首页、设置共用同一缓存键）；`sessionStorage` 跨标签页不共享（若用户在另一个标签页完成 OAuth，会回退到 `/dashboard`）。
