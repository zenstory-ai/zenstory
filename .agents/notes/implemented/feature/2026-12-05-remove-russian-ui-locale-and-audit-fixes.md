# 移除俄语（ru）官方 UI 语言支持并修复 Staging 实测与 CI 稳定性问题

关联决策：[2026-12-05-multilingual-adaptation-and-ten-ui-locales.md](./2026-12-05-multilingual-adaptation-and-ten-ui-locales.md)

## Problem

1. 业务范围调整：不再提供俄语（`ru`）产品界面官方 locale，工作台 UI 官方支持语言调整为 9 种（`zh` / `zh-TW` / `en` / `id` / `pt` / `es` / `ja` / `ko` / `vi`），同时必须保证历史 `ru` 偏好、`?lang=ru` 与浏览器 `Accept-Language: ru` 安全回退至英文且不禁止俄语自由创作。
2. Staging 真实浏览器与真实模型回归（`new-user-product-audit`）发现 3 处本地化缺陷：
   - `AgentService.process_stream` 构造 `AgentRequestContext` 时遗漏 `language=language`，导致 `load_skill` / `read_skill_resource` 始终按默认 `zh` 执行，聊天输入框上方 `matchedSkills` 蓝色胶囊在非简体界面泄漏原始简体中文技能名，同时 `load_skill` 的非中文语言围栏未生效。
   - 线上/Staging 已发布官方技能共 20 个，但 `official_skill_translations.py` 仅覆盖 15 个，漏掉 `场景描写`、`代入感强化`、`对话生成`、`反转设计`、`冲突设计`。
   - `SEOProvider` 将 `zh-TW` 归入 `zh` 并复用简体 `zh-CN` 静态壳 `<title>`，导致繁中首页标签页标题显示简体中文。
3. 主干 `main` CI（run `47497263170`）在 Attempt 1 暴露 `test_client_disconnected_round_metric_preserves_tools_and_stop_reason` 固定 `0.05s` 睡眠导致的异步落库竞态失败，在 Attempt 2 因 `backend-test (other)` 触及 `timeout-minutes: 10` 被取消。

## Decision

1. **移除 `ru` UI 官方 locale，保留俄语写作兼容**：
   - 删除 `apps/web/public/locales/ru/`（17 个命名空间 JSON），并从 `localeNamespaces.ts`、`localeBundleBackend.ts`、`models/user_preference.py` 与 `core/i18n.py` 的白名单与默认会话标题表中移除 `ru`。
   - `get_ui_language` 与 `resolve_user_language` 对数据库中遗留的非空不支持语言（如旧 `ru`）统一回退至 `en`；前端 `i18next` 对 `?lang=ru`、旧 `localStorage` `ru` 与浏览器 `ru-RU` 拒绝匹配并回退 `en`，不发 `ru` chunk 请求、无 404/白屏。
   - 保留 `title_sequence.py`、`novel_text.py`、`novelChapterSplit.ts` 与 `mcp_tools.py` 对俄语章节/正文写作的完整支持。
2. **修复 Staging 实测 3 处本地化缺陷**：
   - `agent/service.py`（以及 `runner.py` / `loop/engine.py` 兜底构造）透传 `language` 至 `AgentRequestContext`，并让显式选择技能与技能目录对 `zh-TW` 同样输出本地化 `display_name`。
   - `config/official_skill_translations.py` 补全全部 20 个官方技能的 `OFFICIAL_SKILL_EN` 与 `OFFICIAL_SKILL_ZH_TW`，并在单测校验两表键集合严格一致。
   - `SEOProvider.tsx` 与 `seo-config.ts` 为 `zh-TW` 独立解析路由元数据，不再将 `zh-CN` 静态壳标题误判为匹配 `zh-TW`。
3. **修复主干 CI 测试竞态与超时边界**：
   - 将 `test_client_disconnected_round_metric_preserves_tools_and_stop_reason` 的固定 `asyncio.sleep(0.05)` 改为有界轮询（最长 3s）等待 `AgentRoundMetric` 提交。
   - 将 `.github/workflows/ci.yml` 中 `backend-test` 的 `timeout-minutes` 从 `10` 调整为 `15`。

## Alternatives considered

- **仅从语言选择器隐藏 `ru` 但保留翻译包与后端白名单**：
  - 最强论点：对已保存 `ru` 的老账号可继续维持俄语界面，无需回退处理。
  - 拒绝原因：仍需长期维护 17 份俄语翻译文件、Vite 构建产物与 i18n 键同步门禁，与明确移除俄语 UI 官方支持的诉求相悖；安全回退至 `en` 即可兼顾零 404 与零维护债。
- **把 `backend-test (other)` 直接拆分为更多矩阵分片而非放宽超时**：
  - 最强论点：可缩短单个 job 最长墙钟时间。
  - 拒绝原因：改动 CI 分片规则范围较大且引入额外 runner 启动与依赖安装开销；当前 `other` 耗时在 8–10 分钟临界线上，将 `timeout-minutes` 调至 `15` 即可低风险消除 95% 处误杀。

## Consequences

- **收益**：UI 官方语言收口为 9 种主流语言，构建体积更轻、维护面更窄；旧 `ru` 偏好与浏览器请求安全回退英文；所有非简体用户均可获得完整的本地化技能胶囊、`load_skill` 语言围栏、20 个官方技能全量中/繁/英译名与正确的繁中页签标题；主干 CI 消除断连落库竞态与 10 分钟临界超时。
- **代价**：俄语母语用户将使用英文界面（仍可自由用俄语写作与分章）；`backend-test` 单 job 最大容忍时长增加 5 分钟。
