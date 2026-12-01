# `update_project` 字段超限改为非致命软跳过并放宽阶段/文风上限

## Problem

在 commit `41928207` 将 `update_project/project_field_too_long` 加入 `ToolFailureBreaker` 的致命提前熔断族（`_EARLY_TRIP_RECOVERY_FAMILIES`）后，生产近 44 小时内 11 次 `tool_failure_circuit_open` 中有 9 次由它触发，且 `update_project` 失败率升至 10.7%（38/356，全部为 `project_field_too_long`，集中在 1000 字上限的 `current_phase` 与 `writing_style`）。

典型故障链：模型先通过 `write_chapter` 写完并保存整章正文（聊天泡泡尚无文字），随后在写后收尾调用 `update_project(current_phase=...)` 传入约 1487 字 → 失败后仅微删至 1350 → 1212 字 → 第 3 次直接触发致命熔断，立刻截停 SDK run 并发出 `ERROR`，导致已保存章节的用户只收到空助手回复与报错提示，被迫再回复「继续」。

## Decision

1. **放宽长篇高频超限字段上限**：经用户批准，将 `config/project_status.py` 中 `current_phase` 与 `writing_style` 的硬上限从 `1000` 放宽至 `2000`（建议目标 `1400`、主动提醒阈值 `1600`），同步新增向后兼容的 Alembic 迁移 `20261201_000000_widen_project_status_fields.py`（使用 `batch_alter_table` 兼容 PostgreSQL 与 SQLite），并同步 `agent/prompts/base.py` 两处文案及 `test_prompt_budget_lock.py` 的 `EXPOSED_TOOLS_SHA256`。
2. **明确化超限删减与跳过指引**：`normalize_project_status_payload` 一次性收集全部超限字段（`ProjectStatusFieldViolation`）；`update_project` 返回的 `project_field_too_long` 错误明确给出各字段需删减的精确字数与比例（`chars_to_cut`）、字段精炼规则，以及「不影响已保存章节、可直接跳过 `update_project` 回复作者」的选项。
3. **辅助记忆超限改为非致命软跳过 + 软停止收尾**：
   - 将 `_PROJECT_FIELD_TOO_LONG_FAMILY` 移出致命 `_EARLY_TRIP_RECOVERY_FAMILIES`，也不再叠加到 `consecutive_failures` 以免与先前已恢复的编辑失败凑满 10 次误触发致命 `TRIP_REASON_TOTAL`（仍受 `total_failures >= lifetime_failure_cap` 兜底）。
   - 第 2 次超限返回精确字数与跳过建议的 `retry_hint`。
   - 第 3 次超限不置致命 `trip`，而是标记 `update_project_soft_skipped=True`、返回 `update_project_skipped=True` 与停调指引，并在 `runner._ModelCallCountingFilter` 下一次模型调用前注入一次性软跳过提醒（附 `_landing_write_facts` 结构化写入事实，不改 `instructions`、不置 `landing_injected`），让模型正常输出总结回复并 `end_turn` 落库与缓存。
   - 若固执模型忽略第 3 次软跳过继续第 4 次超限，触发非致命 `ToolFailureSoftStop`：`runner._stop_run_after_tools` 同步停下 SDK run，记录 WARNING 日志，按结构化写入事实补发确定性收尾回复后正常 `MESSAGE_END(stop_reason="end_turn")`（不发 `ERROR`、不留空回复、消耗清除 `soft_stop` 避免污染后续合法纠偏轮）。
   - `update_project` 的其他非超限错误（如数据库锁等）仍保留原有致命熔断保护。

## Alternatives considered

1. **在服务端对超限字段静默截断保存**：最强论据是可以让 `update_project` 100% 永不因超限失败，零重试开销。拒绝原因：静默截断会破坏作者/AI 记忆尾部重要规则或截断半句，且让模型误以为完整内容已写入；相比之下，2000 字宽限 + 明确删减比例 + 第 3 次软跳过既保留原记忆完整，又避免误写残缺记忆。
2. **仅放宽 1000→2000 而不改熔断器**：最强论据是改动极小、能消除当下 1487 字左右的报错。拒绝原因：长篇连载到几十章时 `current_phase` 仍可能触及 2000 字上限，只要 `project_field_too_long` 仍是致命熔断，触顶时依旧会抹掉 `write_chapter` 后的正常助手回复；因此必须以非致命软跳过/软停止作为主防线。

## Consequences

- **收益**：消除 `update_project/project_field_too_long` 导致的生产致命熔断与写章后空回复；1000–2000 字的合理长篇阶段与文风记录一次保存成功；第 3 次软跳过保留热前缀缓存且不发多余暂停卡；第 4 次固执重试有界停止并保证非空、符合写入事实的回复。
- **代价**：`EXPOSED_TOOLS_SHA256` 因 `UPDATE_PROJECT_TOOL` schema 里的 `2000`/`1400` 数值变化发生一次预期刷新，上线切换瞬间热缓存会自然重建一轮；生产发布需先执行向后兼容的 `alembic upgrade head`（PostgreSQL 放宽 `VARCHAR(1000)` → `VARCHAR(2000)` 为元数据级瞬时操作）。
