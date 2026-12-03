# Agent Note: 区分模型看到过与没看到的插话，终止帧告诉前端

Status: implemented

关联：[生成槽心跳与 busy 409（含 F-28 封口）](2026-10-05-steering-run-heartbeat-and-busy-409.md)。本笔记不改变那里的入队、封口与落库决定，只补充「是否交给过模型」这一结构化事实。

## Problem

运行中插话（`POST /agent/steer`）只在 run 边界进入模型输入：runner 在 run 开头取出的插话直接放进本次输入，工具边界与引擎边界取出的插话记进 `state["pending_steering"]`，等下一次 run 开头才交给模型。本轮最后一个边界之后才到的插话（墙钟收尾、轮数用完、出错、停止时）只会被 `service.py` 收尾时的 drain 取出；边界取出后没等到下一次 run 的插话也一样。按 F-28 的决定，这些插话照样作为 user 行落库，和真正被模型用过的插话写法完全相同。刷新后它们看起来像已经得到回应，作者在当场也收不到任何提示。

## Decision

- `runtime/runner.py`：构造 run 输入时，把这次放进输入的插话条数（`pending_steering` 加本次开头取出的）累加到 `state["steering_delivered"]`（`record_steering_delivered`）。插话按取出顺序交付（先 pending、再本次开头取出的），所以这个计数就是「本轮取出的插话里已交给模型的前缀长度」。放进一次模型请求的输入就算交付，不再区分那次请求之后是否失败。
- `service.py`：`get_steering_messages` 在原有的文本列表之外，按同一顺序记下每条插话的 id 与入队时间（队列里的本地时间换成 UTC）。`_steering_row_metadata()` 据交付前缀生成每行的 `{"kind": "steering", "consumed_by_model": bool, "enqueued_at": ...}`；所有落库路径（正常保存、无 assistant 产出的追加、取消 / 失败补存、整轮落库后单独追加的晚到插话）都把它写进插话行的 `message_metadata`（`MessageManager` 新增与 `steering_messages` 按下标对齐的 `steering_metadata`）。
- 终止帧：`done_event` / `error_event` 新增可选字段 `unconsumed_steering: [{id, content}]`，没有这类插话时不出现，旧前端忽略它。
  - 正常 done：保存前的封口 drain 之后计算。
  - 流内致命 error 事件与 `process_stream` 异常：本轮不会再开 run，在发 error 帧之前先 drain 并封口（此后 `/agent/steer` 回 404，前端照 F-28 改作下一条消息），error 帧带上该字段；异常路径先取出的插话由 finally 照常落库。
  - 作者停止：取消后的后台补存在 drain 之后、交回消息 id 之前写入 `RunOutcome.unconsumed_steering`，路由层停止当场的 done 帧据此带上字段。原先「整轮已落库时先交回消息 id」挪到这次 drain 之后，多等一次队列操作。
- 前端：`agentApi` 在 done / error 帧带该字段时先调用 `onUnconsumedSteering(texts)` 再走原有终止回调；ChatPanel 在本轮结束处逐条显示「这句补充在本轮结束后才送到，AI 没有看到。」与「放回输入框」，点击只把文字接到输入框草稿末尾，不发送、不计额，下一轮开始时清掉。刷新后，历史里 `kind="steering"`、`consumed_by_model=false` 的 user 行在气泡下显示同样的说明和按钮；这类行在会话末尾时不再显示「没有收到回复 · 重新发送」（那会直接计额发出）。
- 跨轮历史（`loop/history.py`）不变：没看到的插话行照旧作为普通作者消息回放给之后的轮次。

## Alternatives considered

- **按文本比对 `pending_steering` 与已取出列表判断哪些没交付**。最强理由：不必改 runner，结束时剩下的 `pending_steering` 正好是未交付的尾部。被否：同一句话可能发两次，文本比对只能靠位置推断，而交付计数是 runner 构造输入时的直接事实，更难出错。
- **未交付的插话不再回放给之后的轮次（或回放时加标注）**。最强理由：模型下一轮可能把这句当作上一轮已经处理过的要求，或者作者放回输入框再发一次后模型看到两遍。被否：作者的要求本身仍然有效，下一轮模型看到它通常是想要的结果；不回放会让作者以为已经说过的话彻底消失。改变回放还会影响 wire prefix 缓存与压缩的作者原话记录，超出本次范围。前端提示和放回输入框已经让作者自己决定。
- **终止时把没看到的插话自动作为下一条消息发出**。最强理由：作者不用再点一次。被否：那是一次计额的生成请求，违反「不自动重试生成 POST」；作者可能已经改了主意。
- **新增独立的 SSE 事件代替终止帧字段**。最强理由：流内 error 事件发出时，引擎还没收尾，单独事件可以晚点再发。被否：前端以 done / error 作为本轮结束，单独事件可能落在终止帧之后被忽略；在发 error 帧前先封口 drain 就能把信息放进终止帧本身。

## Consequences

- 收益：刷新前后作者都能看出哪句补充 AI 没看到，并一键放回输入框自行决定；数据里可以统计晚到插话的比例。
- 代价：插话行多一段 `message_metadata`；出错时 drain 封口提前到发 error 帧之前，这之后到达的插话回 404、按 F-28 改作下一条消息，而不是被兜底 drain 写进本轮历史。停止路径交回消息 id 多等一次队列操作。墙钟硬超时由路由层提前补发的 done 不带该字段（补存还没开始），刷新后由历史行显示；连接断开后在后台跑完的一轮没有终止帧送到前端，同样只在刷新后显示。旧数据里的插话行没有 metadata，按已看到处理，不显示提示。

## Verification

- `apps/server/tests/test_agent/test_steering_unconsumed.py`：runner 交付计数；正常收尾时晚到插话落库为 `consumed_by_model=false`、边界交付的为 `true`，done 带 `unconsumed_steering`；没有晚到插话时 done 不带字段；流内 error 帧带字段；作者停止时补存在交回消息 id 之前写入 `RunOutcome.unconsumed_steering`。
- 前端：`src/lib/__tests__/agentApi.test.ts`（done / error 帧先回调未看到的插话）、`src/components/__tests__/MessageList.test.tsx`（刷新后按 metadata 显示说明并放回输入框）、`src/components/__tests__/round3_frontend_chatpanel.test.tsx`（本轮结束后显示说明、放回输入框不发送、接在已有草稿之后）。
