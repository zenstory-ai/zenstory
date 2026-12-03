# Bug Fix Note: 没写文件就出错的一轮也记录「已中断」终态

Status: implemented

关联：[停止 / 断线终态](../architecture/2026-10-09-stop-output-definition-and-round-outcome.md)、[请求未完成事实不随空占位撤回而丢失](2026-10-26-request-incomplete-delivery.md)、[只因上游模型错误退还](2026-11-20-round-billing-model-error-only-refund.md)。

## Problem

一轮以 `error` 帧收尾时，路由层把这一帧的交付回执（`written_files` / `unwritten_files`）存进 `error_delivery`，收尾时用 `elif self.error_delivery and ...` 决定是否把 `stop_kind="error"` 的终态写回助手消息。本轮没有写任何文件时回执是空字典，条件为假，`stop_outcome` 不落库。

实时界面上作者看得到出错卡（不落库），刷新或重进项目后，这条助手消息只剩思考块或工具卡，没有「已中断 · 未计入 / 计入今日 AI 消息」那行收尾说明，看不出这一轮出错了、额度怎么算。这与 2026-10-26 那次「交付字典为空就被当成没有事实」是同一类问题。

## Decision

- 路由层另存一个布尔 `error_frame_seen`：只在 `with_delivery` 的非时限 error 分支（与 `error_delivery` 同一处）置真。收尾条件改为 `elif self.error_frame_seen and self.knows_stop_contract`，回执为空时也按 `reason="error"` 写 `stop_outcome`，`charged` 取真实结算结果，`saved_output` 按保存回执（没写文件即 `false`）。
- 时限截停自己产生的超时 error 帧不经过这个分支（`with_delivery` 在 `deadline_exceeded` 后直接放行），时限路径仍由 `deadline_cut` 分支按暂停卡 / 超时记终态，行为不变。
- 计费规则不变：谁计入、谁退还仍按 [只因上游模型错误退还](2026-11-20-round-billing-model-error-only-refund.md)。上游模型错误退还的一轮记 `charged=false`，工具连续失败熔断等计入的一轮记 `charged=true`。
- `stop_outcome` 结构不变，不新增错误码字段；前端 `RoundEndNote` 已能按 `reason="error"` 显示「已中断」与「未计入今日 AI 消息」，无需改动。
- 回归测试：`tests/test_api/test_agent_stream_hardening.py::test_error_without_writes_still_records_the_round_end_after_reload`（退还的上游模型错误、计入的工具熔断两种情形）。

## Alternatives considered

- **复用 `tracker.saw_error_event`**：它已经记录了「见过 error 帧」，不必新增字段，最省改动。但时限截停补发的超时 error 帧也经泵的 `on_item` 被 tracker 观察到；放进这个 `elif` 会抢在 `deadline_cut` 分支之前命中，已经写进文件、本该记「未完成」并补暂停卡的时限一轮会被记成 `error`，丢掉刷新后的暂停卡与继续按钮。因此不复用。
- **让 `error_delivery` 在空回执时也非空（例如塞一个占位键）**：只改一处赋值即可。但它会把占位键带进 `build_stop_outcome(**delivery)` 和前端回执，混淆「事实」与「回执内容」，与 2026-10-26 的做法（另存独立布尔）不一致。
- **在 `stop_outcome` 里加错误码让前端显示简短原因**：刷新后能说明为什么中断。但这需要前端为每个错误码定义文案与翻译，是新的产品语义，超出本次修复范围；先保证终态本身落库。

## Consequences

- 收益：没写文件就出错的一轮在刷新后与实时一样有收尾说明，额度是否计入一目了然。
- 成本：路由层多一个状态字段；出错且助手消息未落库时，后台收尾任务照常等消息 id（服务端在 `finally` 交回 `None`），不写任何东西。
