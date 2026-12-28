# Bug Fix Note: 临近硬时限仍只在思考的模型调用提前截停并按时限收尾

Status: implemented

关联：[接近请求墙钟时限时收尾](2026-10-21-wall-clock-wrap-up.md)、[时限收尾与墙钟硬超时都以暂停卡和继续入口结束](2026-10-31-wall-clock-pause-card-and-receipt.md)、[按模型错误退还的轮次计费](2026-11-20-round-billing-model-error-only-refund.md)（计费口径不变）。

## Problem

墙钟收尾（`AGENT_RUN_WRAP_UP_AFTER_S`，默认 780 − 240 = 540 秒）只在**每次模型调用之前**生效：runner 的 `_TurnBudgetController.prepare_call` 在输入末尾追加 `LOOP_TIME_LANDING_PROMPT`。一次在 540 秒之前开始的调用，如果一直流式输出思考（思考增量不断到达，`stream_timeouts.py` 的 120 秒空闲超时不会触发），就会一直跑到 780 秒的墙钟硬时限，由 `api/agent.py` 的 SSE 泵截断。作者因此要等约 13 分钟；这一轮如果没有任何写入，以 `ERR_AGENT_RUN_TIMEOUT` 错误卡结束，被截断的那次调用在用量账本里记为 0 token。

## Decision

1. 新增配置 `AGENT_RUN_REASONING_CUT_AFTER_S`（`config/agent_runtime.py`，可用同名环境变量覆盖），默认 `max(AGENT_RUN_WRAP_UP_AFTER_S, AGENT_RUN_WALL_CLOCK_TIMEOUT_S − 60)`，即 720 秒。60 秒余量覆盖流的关闭、暂停卡、历史保存与额度帧。`AgentRunMeter.reasoning_cut_after_s` / `past_reasoning_cut` 用请求开始时刻计时，与收尾时刻同一个时钟。
2. runner Hook 2（流式循环）每收到一段思考增量时检查：请求已过截停时刻，**且**这次调用到目前为止只有思考——没有 `TextDelta`（所以也没有 `<file>` 正文开头）、没有 `ToolCallStart` / `ToolCallArgsDelta`、没有拒答增量——就停止这次调用。判断只看结构化流事件和已用时间，不看思考内容。
3. 截停与重复早停、泄漏 tool_call 早停走同一套关流（`finally` 里 `aclose`，超时转后台 teardown），模型计时记 `interrupted`。随后把这次 run 标成墙钟收尾（`landing_injected=True`、`landing_limit=wall_clock`），进入 Hook 7 已有的时限收尾分支：发 `ITERATION_EXHAUSTED(layer=tool_call, limit=wall_clock)` 暂停卡，`MESSAGE_END.stop_reason=run_deadline_exceeded`；写后自查 run 里照旧经 `RunExecutionPolicy.defer_wall_clock_soft_landing` 交回外层循环。engine、StreamAdapter、待写空文件核验、暂停卡回放与续做全部沿用现有路径，没有新的终态。
4. 被截停的这次调用不产生输出项：`run_items` 保留截停前的完整线格式，不回放半截思考；上一调用的输出上限标记不套到这次收尾上（`output_capped` 不置）。2026-12-04 补充（#548）：当 `reasoning_deadline_cut` 导致 `completed_items` 尾项停在 `function_call_output` 或未回复的 `role="user"` 项时，追加一条与 `history.py` 口径一致的极简合成 `{"role": "assistant", "content": ...}` 收口项（`in_self_check` 干净完结场景则与实际收尾文案对齐或回退未回复的自查提示；顽固工具循环触发 `wall_clock_landing_exhausted` 仍按既有测试跳过缓存），并收紧 `is_well_formed_wire_prefix` 仅接受 `role == "assistant"` 尾项，彻底消除跨轮 `wire_prefix_cache` 清空与双连续 `user` 消息叠加；同时在 `iteration_exhausted` 事件与落库 `status_cards` 上附带结构化 `saved_files: bool`，零写入时暂停卡不再误称「已写好的内容均已保存」。收口项的角色已由 [2026-12-28 一轮怎样结束](2026-12-28-agent-round-endings.md) 从 assistant 改为系统提醒。
5. 不截停的情况：调用已经开始正文、`<file>` 正文、工具调用或拒答（照旧跑到硬时限，与改动前一致）；截停时刻之前，无论这次调用已经想了多久（合理的长思考存在，不按思考时长单独截停）。
6. 观测：截停时记一条 WARNING「Reasoning-only model call cut near the wall-clock limit」（`elapsed_s`、`reasoning_cut_after_s`、`call_reasoning_length`、`model_turns`），之后照旧有「Agent run soft-landed near the wall-clock limit」。
7. 计费不变：是否计费、是否退还仍由 `StreamBillingTracker` 按已有事实判定；本改动不改谁被计费或退还。被截停调用的用量仍由 `FailoverStreamClient` 写一条 0 token 的取消记录（与其他早停一致）。账本里这类轮次的 `billing_reason` 从改动前硬超时的 `run_deadline_exceeded` 变成 `completed`（与已有的软收尾轮次一致），计费结果相同，按 `billing_reason` 统计硬超时的看板会少计这部分。暂停卡文案用「时间用完了，已经写进文件的内容都保存了」，不说模型写了阶段总结，因为被截停的调用没有写。

## Alternatives considered

- **收尾时刻之后按思考时长截停（例如单次调用思考超过 N 秒就停）**。最强理由：不依赖距离硬时限还有多少，能更早把作者从长等待里放出来。没采用：合理的长思考存在（长章节规划、复杂改稿），按时长截停会误伤本可在时限前完成的调用；只有离硬时限只剩收尾余量时，「继续等」的结果才几乎一定是被硬截断。
- **截停任何还在流式输出的调用（含已开始正文或工具调用的）**。最强理由：硬时限之前一定收尾，行为最简单。没采用：已经开始的 `<file>` 正文被中途切断会留下半章，工具参数被切断会丢掉一次有效调用；这两类按现有硬超时路径（残稿补存、有写入时发暂停卡）处理更稳，且它们通常很快结束。
- **把 `AGENT_RUN_WRAP_UP_AFTER_S` 再提前**。最强理由：一行配置改动，调用开始前就提醒收尾的机会更多。没采用：收尾时刻只影响调用开始前，一次从 500 秒开始的长思考调用照样能跑到硬时限；而且提前收尾会让所有长请求更早停下，代价落在正常轮次上。
- **截停后在同一 run 里再发一次带收尾提醒的调用，让模型写阶段总结**。最强理由：作者看到模型写的总结而不只是暂停卡。没采用：此时离硬时限只有约 60 秒，又是一次可能先长思考的调用，很可能再次撞上硬时限，反而回到改动前的结果；暂停卡已经给出「做到这里、可继续」与已保存文件的结构化回执。

## Consequences

- 收益：开始得早、一直只在思考的调用不再拖到 780 秒；这类轮次在约 720 秒以暂停卡和「继续」入口结束，记可续做的 `run_deadline_exceeded`，不再以通用超时错误卡结束；干净收尾还能保住跨轮 `wire_prefix_cache`。
- 代价：在 720 秒之后才开始、带收尾提醒的总结调用，如果开头先思考，也会在第一段思考到达时被截停，作者只看到暂停卡而看不到模型写的总结（按改动前它大概率被 780 秒硬截断）。被截停调用的输出 token 仍记 0，账本略低于实际消耗。
- 发布交接（`is_draining()`，`AGENT_DRAIN_STOP_AFTER_S` 提前时限）使用另一个时钟，本改动不覆盖；交接期间仍只靠调用前的收尾提醒。
- 未做（遗留项）：被硬时限或本截停取消的调用记一个**估算**输出 token。`llm_usage_event` 现在没有「估算」标记列，`UsageTokens` 只有实测字段，加标记需要迁移和下游报表调整，超出本批次范围。
- 回归：`tests/test_agent/test_native_runner_core.py` 的 `test_reasoning_only_call_past_cut_point_lands_with_wall_clock_pause_card`（改动前失败）、`test_reasoning_only_call_before_cut_point_is_not_cut`、`test_call_that_started_text_or_tool_call_is_not_cut_past_cut_point`。
