# 非中文 UI 语言统一纳入 DeepSeek 定向路由（含 `en` 及未覆盖外语回退）

关联决策：[小语种定向路由 DeepSeek（免费试用 + 美元 Pro 门禁与会话粘性）](2026-12-05-minor-locale-deepseek-routing.md)。

## Problem

线上 7 天真实外语会话巡检（2026-12-08）显示：活跃的 11 位 `ui_language="en"` 创作者中，仅 2 位在写英文，其余 **9 位（82%）都在写非英语小语种**（西语 2、俄语 2、葡语 1、越南语 1、日语 1、印尼语 1、孟加拉语 1）。原因包括：

1. 不在 9 语 UI 列表里的语种（俄语、孟加拉语、法语、德语等）按 `core/i18n.py` 统一回退到 `en`；
2. 大量拉美/东南亚海外创作者的操作系统或浏览器语言为英文；
3. 2026-12-05 多语种上线前注册的海外老账号在 `user_preference` 中已持久化为 `en`。

原策略仅把 `id`/`pt`/`es`/`ja`/`ko`/`vi` 6 语路由至 DeepSeek 而排除 `en`，导致在 `en` 界面下创作西语等小语种长文的用户仍停留在 MiniMax 上并触发严重汉字/多语种乱码（例如 2026-12-05 一份 37,910 字西语大纲出现 32 处汉字/英文乱码）。

## Decision

在 `apps/server/agent/core/locale_routing.py` 中将 `"en"` 加入 `MINOR_LOCALE_DEEPSEEK_LANGUAGES`（扩为全部 7 个非中文 UI 语言：`en`/`id`/`pt`/`es`/`ja`/`ko`/`vi`）：

1. 经过 `resolve_user_language` / `resolve_accept_language` 归一化后的全部非中文外语流量（含回退到 `en` 的俄语、法语、德语、孟加拉语等未覆盖语种）均在符合账户资格门禁时默认路由至 `deepseek-flash`。
2. 原有的防套利硬门禁、会话粘性与回滚开关保持不变：仅 **免费用户** 与 **Creem 美元 Pro** 具备资格；`zh`、`zh-TW`、空/未知语言标签及所有 Zpay 人民币 Pro、兑换码 Pro、管理员赠与 Pro 继续严格留在主路 MiniMax；紧急开关仍为 `LLM_MINOR_LOCALE_DEEPSEEK_ENABLED`。

## Alternatives considered

1. **首轮用浏览器 `Accept-Language` 或语言识别库区分纯英文与其他外语**：可把纯写英文的海外免费/美元 Pro 留在 MiniMax 以节省少量差价；但当前 `ui=en` 全站日均仅 ~3.4 轮（纯英文不足 1 轮），且单纯看用户消息会漏判「英文 starter card + 葡语/西语稿件」场景，还需引入额外语言识别依赖或增大维护面。等未来英文流量显著放大后再按需拆分更稳妥。
2. **仅引导老用户切换 UI 语言**：只能覆盖浏览器语言在 9 语内的部分老账号，对英文系统环境和俄语/法语/德语/孟加拉语等非 9 语创作者依然无效。

## Consequences

- **收益**：极小改动即可立即覆盖 82% 滞留在 `ui=en` 的小语种创作者以及全部未纳入 9 语 UI 的海外语种，避免 MiniMax 长文乱码；零新依赖、零迁移、零自然语言启发式。
- **代价**：纯英文写作的免费试用与美元 Pro 也会走 DeepSeek；按当前日均不足 1 轮的纯英文流量边际成本极低，且美元 Pro 定价可覆盖，后续英文放量时可再演进拆分。
