# 熔断器：批量替换算作写入推进，只读缺失不计入连续失败

关联：[2026-11-25 熔断器跨文件校准](2026-11-25-tool-guards-and-breaker-calibration.md)、[2026-11-04 锚点失败不提前熔断](2026-11-04-anchor-misses-do-not-trip-early.md)、[2026-12-01 update_project 超限软跳过](2026-12-01-update-project-field-too-long-soft-skip.md)、[2026-10-03 工具失败熔断](2026-10-03-agent-tool-failure-circuit-breaker.md)。

## Problem

`ToolFailureBreaker` 的请求级「连续未推进」计数（`MAX_TOOL_FAILURES_PER_REQUEST=10`）只在跨文件有效写入后清零，而「有效写入」只认 `_MUTATION_TOOL_NAMES` 里的单文件写工具、按顶层 `id` 判定。由此出现两类误熔断：

1. `batch_replace_files` 的结果没有顶层 `id`，改动文件列在 `data.files[*].id`。熔断器本身不认它；当前只靠 `runtime/tool_executor.py` 里一段在熔断器外、直接改写其私有字段的补丁清零。判定规则分散在两处，熔断器单测也覆盖不到。
2. 只读工具按 id 读取全部落空（`read_files` 等返回 `files_not_found`）与成功读取交替出现时，成功读取不算推进，缺失却每次都计入连续计数，一轮持续在读、在推进的任务会凑满十次，以 `ERR_AGENT_TOOL_FAILURE_LIMIT` 致命结束（照常计费）；而同参数重复读取本来三次就会正确熔断。

## Decision

- 熔断器的 `_verified_mutated_file_ids` 统一判定写入推进：`batch_replace_files` 在 `status` 为 `success`/`partial`、顶层 `mutation_applied is True`、非 `dry_run`，且 `data.files` 至少列出一个文件 id 时算推进；只要有一个改动文件不同于上一次写入目标，就清零连续计数。只认结果里的文件 id，不从参数推断。删除 `tool_executor.py` 里重复的补丁，行为不变。
- 只读工具（`read_files` / `search_files` / `query_files`）的 `files_not_found` 不再累加 `consecutive_failures`，但照常计入 `total_failures`（`lifetime_failure_cap`，默认 30）与同参数连续三次熔断；它也不清零已有的写入失败连续计数。成功读取仍不算推进。
- 保持不变：同参数三次、`edit_file` 的 `file_not_found` 恢复族三次（猜 id）、30 次累计上限、计费与退还口径（熔断仍不退款，见 [model-error-only-refund](2026-11-20-round-billing-model-error-only-refund.md)）。
- 未在 `files_not_found` 结果里附「本请求见过的有效 id」：熔断器不跟踪读取结果里的 id，加这一项不是小改动，留待单独评估。

## Alternatives considered

- **成功的 `read_files` 也算推进、清零连续计数。** 最强理由：直接对应「一直在读、在推进」的事实，规则对称。被否：锚点失败的恢复提示本身就要求「先重读再改」，读成功就清零会让「改失败→重读→改失败」只剩 30 次累计上限兜底，等于撤掉了零写入进展十次即停的防线（2026-11-25 记录明确只读不重置）。
- **只读缺失完全不计入熔断（同 `tool_not_found`）。** 最强理由：只读调用没有副作用，最省事。被否：同 id 反复读取的空转就再也停不下来，只剩 `max_turns`；保留同参数三次与累计上限更有界。
- **把只读缺失纳入一个提前熔断的恢复族（如 3 或 5 次）。** 最强理由：能更早截住盲猜 id 的读取。被否：这与本次误熔断方向相反；只读盲猜没有写入风险，由同参数三次和累计上限截停即可，与 update_project 超限、锚点失败「只计累计上限、不提前致命」的先例一致。

## Consequences

- 批量替换推进的判定收归熔断器一处，熔断器单测可直接覆盖；读取间歇落空的长轮次不再在第十次缺失时被致命截停。
- 代价：纯粹盲猜读取 id、每次换一个 id 的轮次，要到累计 30 次（或 `max_turns`）才停，比原来的 10 次多烧一些 token；同 id 重复读取仍三次即停。
