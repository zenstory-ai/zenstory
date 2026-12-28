# 正常暂停与真正出错分开统计

## Problem

两处统计把「没做完」和「出错」算在一起，数字变化时看不出是哪一种：

- 管理后台「体验健康」的异常终止率包含单轮时间、连续运行次数、工具步数用完的轮次。这些轮次已写的内容照常保存，作者可以继续，属于设计内的暂停；混在一起后，真正的错误被淹没，放宽或收紧单轮上限也会让「故障率」跟着变。
- `agent_round_metric.tool_failures_count` 把 `edit_file`、`batch_replace_files` 部分生效（`status=partial`）和收尾阶段拒绝新调用（`wall_clock_wrap_up`）都算成工具失败。前者已经写入一部分内容，后者根本没有执行工具。

## Decision

1. `models/chat_message_ux_summary.py` 的 `PAUSE_REASONS` 列出四种暂停：`run_deadline_exceeded`、`iteration_exhausted`、`max_turns_exceeded`、`model_call_budget_exhausted`。其余提前结束的原因（运行错误、熔断、空文件回滚、泄漏或未执行的工具调用、输出截断、重复输出、未记录原因等）仍是异常。一轮同时有暂停原因和其他问题（例如到时限前还有一次未执行的工具调用，或步数用完时回滚了空文件）时，沿用已存的那一个原因，按暂停算。
2. 拆分只在读取时做。窄表仍存 `round_category=abnormal` 和原来的 `abnormal_reason`，写入、迁移和回填 SQL 都不变；`admin_ux_metrics_service` 的窄表聚合与缺行回退都按这个常量计数；暂停数与异常数在同一条查询里得出，并发写入不会让两者对不上。历史窗口因此按新口径重算，本期与上期可以直接比较。
3. `GET /api/admin/dashboard/ux-health` 新增 `paused_rounds`、`paused_rate`、`pauses`；`abnormal_*` 只剩真正出错。健康、暂停、异常、主动停止、断线五类相加等于总轮次，健康完成率的定义不变。页面分两组列出原因，并补上原先直接显示代码名的原因文案。
4. `AgentRunMeter.record_unfinished_tool_call` 单独记录 `partial` 与 `wall_clock_wrap_up`，放在 `timing_report()["tool_failures"][工具]["unfinished"]`，不进 `count` 和 `error_types`。`tool_failures_count` 由 `count` 求和，因此自动排除这两种。`file_body_pending` 仍算失败，它有单独的列可以扣除。

熔断、计费、停止条件、返回给模型的工具结果都没有改。

本篇改变了[体验健康第一阶段](../feature/2026-11-22-admin-ux-health-metrics-phase1.md)中异常终止的范围，以及[额度用完与撤销冲突提示](2026-10-24-used-up-day-and-undo-conflict-hints.md)中部分成功计入失败的做法。

## Alternatives considered

- **在窄表新增 `paused` 分类并回填。** 最强理由：表里的分类与页面一致，直接查表的人不会误读。未采用：要改写历史行，还要同步修改迁移和回填脚本里的同一段 SQL；滚动发布期间新旧代码会写出两种分类。原因已经存在表里，读取时就能分开。
- **按暂停卡（`iteration_exhausted`）判断，而不是按原因。** 最强理由：没有发出暂停卡的时限中断属于硬超时，能准确归到异常。未采用：窄表不存卡片，读取时要回到大字段，正是建窄表要避开的开销；这种情况很少，见下方代价。
- **从 `tool_failures_count` 里事后减去 `partial`。** 最强理由：不用改计数器。未采用：`error_types` 每个工具只保留 8 种，超出的并入 `other`，减不准。

## Consequences

- 异常终止率只反映需要修的问题；单轮上限的调整体现在暂停率上。
- 没写出任何内容就碰到时限的轮次，原因同样是 `run_deadline_exceeded`，会算作暂停。发布交接提前中断的轮次存的也是这个原因，发布会让暂停率略微上升。窄表分不出这两种，要看它们，查 `agent_round_metric`：前者是 `deadline_exceeded` 且 `write_succeeded` 为假、`billing_reason` 不是 `server_restarting`，后者是 `billing_reason = 'server_restarting'`。
- `tool_failures_count` 的历史行没有重算，口径从包含本改动的版本上线起切换，前后不能直接对比。同期[未知文件 ID 改为报错](2026-12-28-search-and-delete-report-unknown-file-ids.md)又让一部分以前算成功的调用计入失败，对比趋势时要一并考虑。
- 直接查窄表的人仍会看到 `abnormal`，需要按 `PAUSE_REASONS` 自行拆分。
