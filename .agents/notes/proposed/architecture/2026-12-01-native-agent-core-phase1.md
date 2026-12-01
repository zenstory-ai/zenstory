# 以轻量显式原生 Agent Core 替代 `openai-agents` SDK（Issue #501 Phase 1）

## Problem

ZenStory 服务端写作 agent 在过去一年中先后经历了三代技术栈演进（LlamaIndex + 自定义多角色图编排 `agent/graph/` → 单循环 agent + `openai-agents-python`），但在引入 `openai-agents-python` 并锁死在 `0.21.1` 后，适配层膨胀至约 **3,786 行**（`runner.py` 1,910 行、`model.py` 891 行、`tools_adapter.py` 765 行、`usage_hooks.py` 220 行）——除 ZenStory 自身业务守卫与提示外，其中约 **1,200–1,600 行** 是纯粹用于对抗 SDK 限制的绕过胶水与竞态补丁。复盘 git 历史与既有决策记录（[single-loop-agent](../../implemented/architecture/2026-11-16-single-loop-agent.md)、[minimax-responses-api](../../implemented/architecture/2026-11-23-minimax-responses-api-prompt-cache-key.md)、[two-tier-llm-stream-timeouts](../../implemented/architecture/2026-11-26-two-tier-llm-stream-timeouts.md)）后，可以确认问题并非“选错某一个框架”，而是通用 Python Agent 框架与长上下文生产级写作 agent 之间存在四重结构性控制反转（IoC）冲突：

1. **依赖锁死（`apps/server/requirements.txt`）**：`openai-agents>=0.22` 要求 `starlette>=1.3.1`，但服务端因 `prefect==3.7.2` 在 `fastapi>=0.141` 下运行期报错而锁死 `fastapi==0.123.7`（`starlette<0.51`），导致 ZenStory 永久滞留在 `0.21.x`，既拿不到安全/协议修复，也背着整套重型 SDK 传递依赖。
2. **字节级 KV 前缀缓存与最低公约数 IR 的冲突**：300k–750k token、10–13 分钟的长写作轮次高度依赖 96%–99% 的 KV 前缀缓存命中率（5–10 倍成本与首字延迟差距）。通用框架为了“屏蔽厂商差异”引入统一的中间消息 IR 与动态 schema 重序列化，反而破坏了 MiniMax `/v1/responses`（不透明 `encrypted_content`、`prompt_cache_key`、`store=False`、禁用 `tool_choice="none"`）与 DeepSeek `/v1/chat/completions`（工具轮强制 `reasoning_content`）的双协议现实；目前 `compaction.py` 与 `model.py` 甚至被迫直接导入 SDK 私有符号（`chatcmpl_converter.Converter`、`_materialize_responses_tool_params`、`FAKE_RESPONSES_ID`）来勉强对齐线格式。
3. **隐藏后台生产者与同步业务不变量的竞态**：`Runner.run_streamed` 内部起后台任务向 `_event_queue` 推事件，而 `runner.py` → `loop/engine.py` → `StreamAdapter` 在消费侧拉取。这种生产者/消费者解耦造成了六处脆弱补丁：
   - `result.cancel(mode="after_turn")` 存在竞态，被迫滥用 `tool_use_behavior`（`_stop_run_after_tools`）并额外写 `_is_new_model_turn_event` 防越界护栏；
   - `create_file(下一章)` 在生产者侧早于 `StreamAdapter` 落库上一章 `</file>`，被迫在 `on_llm_end` 里加 `PendingBodyStreamedMixin` 抢跑放行；
   - SDK 即使在 `tracing_disabled=True` 下仍用 `ContextVar` 包裹流式 span，跨 task 超时会抛 `ValueError: Token was created in a different Context`；
   - `openai-agents 0.21` 的 Chat Completions 流处理器丢弃真实 `finish_reason`（恒写 `status="completed"`），被迫用 `OUTPUT_CAP_RATIO = 0.98` 猜截断；
   - `OpenAIResponsesModel` 将 `response.incomplete(reason="max_output_tokens")` 与 `response.failed` 统一转为致命 `ModelBehaviorError`，被迫在 `model.py` 伪造 `ResponseCompletedEvent` 并合成 `openai.APIError`；
   - `Runner.run_streamed` 不支持运行中插话注入，且 `Agent.as_tool` 吞掉子 agent 的流式 SSE 事件并合并轮次预算，直接阻塞后续 `#502` 子循环能力。
4. **“150 行循环税”**：在多角色图编排已删除、付费向量检索已暂停、持久化/压缩/缓存/限流/计费全部由 ZenStory 自持（PostgreSQL + Redis `wire_prefix_cache`）的前提下，第三方 SDK 实际只承担了约 150 行 `while` 工具循环和两套 OpenAI 线协议 SSE 解析器，却强加了 ~1,200–1,600 行对抗型胶水/补丁代码、私有内部耦合与不可升级的依赖锁死。

**Phase 1 严格边界**：本阶段仅以轻量显式的 pi 风格原生 Agent Core 替换 `openai-agents` 运行时（直接构建在已安装的 `openai>=3.0.0,<4` `AsyncOpenAI` 之上），**不改数据库表结构、不改前端 SSE 协议（`core/events.py` / `StreamAdapter`）、不改 Redis `wire_prefix_cache` 外壳格式、不改既有配额/成本兜底/计费退还规则**，先通过环境变量开关灰度切换与实网验证，再彻底移除 `openai-agents` 依赖。

---

## Proposal

构建极简、显式、单协程拉取（pull-based single coroutine）的原生运行时 `apps/server/agent/runtime/`，将原有与 SDK 无关的业务守卫从 `agent/openai_agents/` 解耦迁出，以单一事实源的线协议转换器与两套薄 SSE 适配器直连 `AsyncOpenAI`，并通过 `AGENT_RUNTIME_BACKEND=openai_agents|native` 实现零风险分阶段切换与秒级回滚。

### 1. 模块布局与公共边界

#### 目标目录结构

```text
apps/server/agent/runtime/
├── __init__.py                  # 公共入口：run_agent_streaming()（按 AGENT_RUNTIME_BACKEND 分发）
├── types.py                     # 强类型内部契约：ModelTurnInput、ProviderStreamEvent 联合类型、
│                                # ProviderTurnResult、ProviderIncompleteResponseError、RunExecutionPolicy、
│                                # StreamModelAdapter 协议
├── wire.py                      # ItemWireConverter：主循环与 compaction.py 共用的单一线格式事实源
├── stream_timeouts.py           # 两级流超时（first_event / idle）+ 2s 后台异步 teardown（脱离 SDK ContextVar）
├── adapters/
│   ├── __init__.py
│   ├── responses.py             # ResponsesStreamAdapter（MiniMax /v1/responses）
│   └── chat_completions.py      # ChatCompletionsStreamAdapter（DeepSeek /v1/chat/completions 与 MiniMax 回滚）
├── failover_client.py           # FailoverStreamClient（主备路由、双 Key 粘性、preamble 扣留、纯思考 failover、零 token 失败记账）
├── tool_executor.py             # 顺序工具执行器（concurrency=1）、5 层同步守卫管道、tool_not_found 处理
├── usage_metering.py            # 单次模型调用记账、agent_usage_attribution、log_thinking_before_answer、闭合 <file> 探针
├── runner.py                    # run_native_streaming_agent：显式单协程拉取循环、7 个生命周期钩子、软着陆与早停
└── guards/                      # 从 agent/openai_agents/ 迁出的纯业务模块（零 agents.* 依赖）
    ├── __init__.py
    ├── events.py                # MCP payload 解析、tool_error_text、parse_json_object（含 json_repair）
    ├── intra_run_trimmer.py     # IntraRunToolOutputTrimmer（直接操作 list[dict] + instructions_chars）
    ├── repeat_read_guard.py     # RepeatReadGuard
    ├── repeat_edit_guard.py     # RepeatEditGuard
    ├── tool_failure_breaker.py  # ToolFailureBreaker
    └── reasoning_loop_guard.py  # ReasoningLoopGuard
```

#### 公共边界与兼容性契约

- **保持完全不变的上游/下游契约**：
  - `agent/core/workflow_events.py`：`StreamEvent` / `StreamEventType` / `FileBodyResume` 零改动；`StreamAdapter` 消费同一事件流，前端 SSE 帧零变更。
  - `agent/core/writing_state.py`：`WritingState` 键集合不变（`history_items`、`run_items`、`pending_steering`、`request_context`、`run_meter`、`run_outcome`、`tool_failure_breaker`、`repeat_read_guard`、`repeat_edit_guard`）。
  - `agent/tools/tool_context.py`：`AgentRequestContext` 直接透传至原生循环、工具执行器与守卫，**彻底不再依赖 `RunContextWrapper`**；过渡期（PR 1–3）保留 `unwrap_request_context` 兼容旧后端。
  - `RunExecutionPolicy` 迁入 `agent/runtime/types.py`，PR 1–3 在 `agent/openai_agents/runner.py` 保留同名 re-export，避免破坏任何现有调用方。
- **过渡期 re-export 策略**：PR 1–3 期间，`agent/openai_agents/{events,intra_run_trimmer,repeat_read_guard,repeat_edit_guard,tool_failure_breaker,reasoning_loop_guard}.py` 保留为指向 `agent/runtime/guards/` 的薄 re-export shim，确保现有 21 个 Bucket D 测试文件与旧后端零破坏；PR 4 删除 `agent/openai_agents/` 整目录。

---

### 2. 规范化 LLM Item IR（零线格式迁移成本）

Phase 1 **不发明新的中间消息对象模型**，继续将 OpenAI Responses 风格的纯 JSON-serializable `dict` 列表作为规范化内存会话记录（`state["history_items"]`、`state["run_items"]` 与 Redis `wire_prefix_cache` 的 `items`）：

| 语义角色 | 规范化 Item Dict 形态 | 备注 |
|---|---|---|
| 用户/系统续跑输入 | `{"role": "user", "content": "..."}` | 含 `<turn_context>`、插话、续跑说明、摘要消息 |
| 助手输出消息（模型实时输出） | `{"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "...", "annotations": []}]}` | Responses 与 ChatCompletions 适配器统一产出此结构（仅供应商返回真实唯一 `id` 时附带 `"id"`，绝不写 `FAKE_RESPONSES_ID`），保障滚动发布期 Redis 与 `openai-agents` 双向跨读及 `_response_message_text` / `_last_response_is_thinking_only` 口径一致 |
| 助手纯文本（DB 冷回放输入） | `{"role": "assistant", "content": "..."}` | `loop/history.py` 冷库回放产出；`ItemWireConverter` 同时兼容此简写形态与上方 `type="message"` 形态 |
| Responses 原生思考项 | `{"type": "reasoning", "id": "...", "summary": [...], "content": [{"type": "reasoning_text", "text": "..."}], "encrypted_content": "...", "status": "completed"}` | 透传上游原始字段，`encrypted_content` 绝不改写或参与字数预算 |
| ChatCompletions 思考项 | `{"type": "reasoning", "summary": [{"type": "summary_text", "text": "..."}]}` | **不携带** `encrypted_content`，**不伪造** `__fake_id__`；向 `/v1/responses` 发送时自动过滤，向 `/v1/chat/completions` 回放时拼回 `reasoning_content` |
| 工具调用 | `{"type": "function_call", "call_id": "...", "name": "...", "arguments": "...", "status": "completed", ...}` | 仅当供应商返回真实唯一 `id` 时保留 `"id"` 字段，绝不写入 `FAKE_RESPONSES_ID` |
| 工具结果 | `{"type": "function_call_output", "call_id": "...", "output": "..."}` | 与 `function_call` 严格成对 |

**零迁移成本保证**：
- `wire_prefix_cache.py`：`is_well_formed_wire_prefix`、`WIRE_PREFIX_CACHE_SCHEMA_VERSION=1` 与 `zsgz1:` gzip+base64 外壳零改动；**滚动发布期间 `openai_agents` 与 `native` 写入的 Redis 条目可互相读取并直接命中上游 KV 缓存**。
- `loop/history.py`：DB 冷回放产出的 `{"role": ...}` / `{"type": "function_call"}` / `{"type": "function_call_output"}` 原样兼容，`estimate_provider_items_tokens` 继续自动排除 `encrypted_content`。
- `loop/compaction.py`：Stage 1 `archive_old_tool_results` 的 FIFO `call_id` 匹配与 Stage 2 前缀复用零格式变动。
- `IntraRunToolOutputTrimmer`：直接调用纯 Python 方法 `trim_items(items, instructions_chars=...)`，排除 `encrypted_content` 与滞回台阶语义完全不变。

---

### 3. 协议适配层与状态机设计

#### 3.1 统一内部流事件（`agent/runtime/types.py`）

适配器向上层 `FailoverStreamClient` / `runner.py` 仅输出 8 种极简强类型事件（零 `openai-agents` 类型）：

- `ResponseStarted()` — 仅生命周期信号，不计首字进度、保留在 preamble 中
- `ReasoningDelta(delta: str)` — 非空思考增量（计 `ttft_ms`，**不置 `answered`**）
- `TextDelta(delta: str)` — 非空正文增量（计 `ttft_ms` 并置 `answered=True`）
- `RefusalDelta(delta: str)` — 非空拒答增量（计 `ttft_ms` 并置 `answered=True`）
- `ToolCallStart(output_index: int, item_id: str, call_id: str, name: str)` — 触发瞬态 `THINKING(step="tool_preparing")`
- `ToolCallArgsDelta(output_index: int, item_id: str, delta: str)` — 非空工具参数增量（计 `ttft_ms`、置 `answered=True` 并驱动字节/时间节流进度）
- `ToolCallDone(output_index: int, item_id: str, call_id: str, name: str, arguments: str)` — 清理进度 tracker
- `ResponseDone(output_items: list[dict[str, Any]], usage: Any, output_capped: bool, stop_basis: str)` — 终态事件，携带本轮完整规范化输出项、原始 usage 与真实截断判定

#### 3.2 `ResponsesStreamAdapter`（MiniMax `/v1/responses`）

- **硬性传输约束（防止静默绕过 ¥5 成本兜底）**：**必须**调用 `await client.responses.create(**kwargs)`（附 `stream=True`），**严禁**调用 `client.responses.stream()`。原因：`services/usage/model_call_guard.py` 仅包裹 `client.responses.create`、`client.responses.with_streaming_response.create` 与 `client.chat.completions.create`，不包裹 `.stream()`；调用 `.create(..., stream=True)` 可确保每次模型调用都经过 `sanitize_responses_kwargs` → `reserve_model_call` → `max_retries=0` → `notify_model_transport_start()`（置 `RunOutcome.provider_attempted=True`）→ `_BudgetedAsyncStream` 逐帧结算与取消保守结算。
- **请求参数构造**（与当前 `OpenAIResponsesModel` 逐字节对齐）：
  - `model=provider.model`、`instructions=system_prompt`、`input=ItemWireConverter.to_responses_input(items)`、`tools=ItemWireConverter.serialize_tools_responses()`、`include=[]`、`store=False`、`temperature=1.0`、`top_p=0.95`、`max_output_tokens=AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS`、`stream=True`；
  - 若 `prompt_cache_key_for_session(session_id)` 非空则写入 `prompt_cache_key`；若 `provider.reasoning_effort_for(requested)` 非空则写入 `reasoning={"effort": effort}`；
  - **永不**传递 `tool_choice="none"`（防止 MiniMax 剥离 ~4.3k tools 段击穿 KV 缓存）。
- **事件状态机**：
  - `response.created` → `ResponseStarted()`。
  - `response.reasoning_text.delta` / `response.reasoning_summary_text.delta`（仅非空 `delta`）→ `ReasoningDelta`。
  - `response.output_text.delta`（非空）→ `TextDelta`；`response.refusal.delta`（非空）→ `RefusalDelta`。
  - `response.output_item.added`（`item.type == "function_call"`）→ `ToolCallStart(output_index, real_id, call_id, name)`。
  - `response.function_call_arguments.delta`（非空）→ `ToolCallArgsDelta`；`response.function_call_arguments.done` / `response.output_item.done` → `ToolCallDone`。
  - `response.completed` → 提取 `response.output` 序列化为规范化 `dict` 列表（完整保留 `encrypted_content`、`content[].reasoning_text`、`summary`、`id`、`status`），发 `ResponseDone(..., output_capped=False, stop_basis="completed")`。
  - `response.incomplete`：
    - 若 `incomplete_details.reason == "max_output_tokens"` → **原生非致命**发 `ResponseDone(output_items=..., usage=resp.usage, output_capped=True, stop_basis="response_incomplete_max_output_tokens")` 并正常结束流（彻底消除伪造 `ResponseCompletedEvent` 与 `ModelBehaviorError` 绕路）。
    - 其他原因（如 `content_filter`）→ 抛出原生强类型异常 `ProviderIncompleteResponseError(reason=reason, provider=provider.name)`。其精确计费与错误处理契约与现网保持一致（对齐 `runner.py:1864-1872` 与 `stream_errors.py`）：不属于 `is_upstream_provider_error` → `unrecovered_provider_error=None` → 不触发 failover → 映射为 `ErrorCode.AGENT_RUN_FAILED`、`retryable=True`、`is_model_error=False`（不带 `error_source="model"`），因此在 `provider_attempted=True` 后 `refundable=False`（按 `model-error-only-refund` 照常计费；仅当 `provider_attempted=False` 时可退还）。
  - `response.failed` / `error` / `response.error` → 转换为流内 `openai.APIError(status_code=None, body=...)`（复用 `llm_failover.is_in_stream_error` 与 `is_upstream_provider_error`：未出正文时自动切备源并 pin 会话；已出正文或备源耗尽时经 `unrecovered_provider_error` 置 `terminal_model_failure=True` 并触发上游模型错退费）。
  - 流在未收到终态事件前意外 EOF → 抛出 `openai.APIConnectionError`，走同一 failover / 上游错误退费路径。

#### 3.3 `ChatCompletionsStreamAdapter`（DeepSeek `/v1/chat/completions` 与 MiniMax 回滚）

- **硬性传输约束**：**必须**调用 `await client.chat.completions.create(**kwargs)`（附 `stream=True, stream_options={"include_usage": True}`），**严禁**调用 `.stream()`，保证 `install_async_cost_guard` 全覆盖。
- **请求参数构造**：
  - `model=provider.model`、`messages=ItemWireConverter.to_chat_messages(system_prompt, items)`、`tools=ItemWireConverter.serialize_tools_chat()`、`temperature=1.0`、`top_p=0.95`、`max_tokens=AGENT_OPENAI_AGENTS_MAX_OUTPUT_TOKENS`、`stream=True`、`stream_options={"include_usage": True}`；
  - 可选 `reasoning_effort=provider.reasoning_effort_for(requested)`；
  - **严格剥离** `store` 与 `prompt_cache_key`，确保主备切换永不向 DeepSeek 泄漏未知参数。
- **事件状态机与边界处理**：
  - 首个 chunk 到达 → 仅发一次 `ResponseStarted()`。
  - **多 chunk usage 与尾帧保护**：只要 `chunk.usage is not None`，以**覆盖赋值**更新 `latest_usage = chunk.usage`（防止重复 usage chunk 双倍累加）；即使某 chunk 已带 `finish_reason` 也**绝不提前 `break`**，必须消费至流自然结束以接收末尾 `choices=[]` 的最终 usage chunk。
  - **空 role / 保活 delta 过滤**：`not chunk.choices`、非 0 号 choice（仅记录一次 warning 后忽略）、以及 `delta` 中 `content`/`reasoning_content`/`reasoning`/`refusal`/`tool_calls` 全为空串或 `None` 的帧一律跳过，不触发 `ttft_ms`、不置 `answered`、不重置流空闲超时。
  - **思考增量**：读取 `delta.reasoning_content`（兼容字段回退 `delta.reasoning`），非空时追加 `reasoning_buf` 并发 `ReasoningDelta`（计 `ttft_ms`，不置 `answered`）。
  - **正文/拒答增量**：非空 `delta.content` 追加 `text_buf` 并发 `TextDelta`（置 `answered=True`）；非空 `delta.refusal` 追加 `refusal_buf` 并发 `RefusalDelta`（置 `answered=True`）。
  - **`tool_calls` 按 `index` 拼装**：维护有序 `dict[int, _ToolCallAcc]`；按 `tc.index` 合并分片 `id`、`function.name`、`function.arguments`；当某个 `index` 首次拿到 `name` 时发 `ToolCallStart(output_index=idx, item_id="", call_id=acc.call_id, name=acc.name)`；每次非空 `arguments` 增量发 `ToolCallArgsDelta`（置 `answered=True`）。
  - **真实 `finish_reason == "length"` 检测**：记录非空 `choice.finish_reason`。流结束时：
    - 若 `finish_reason == "length"` → `output_capped=True, stop_basis="finish_reason_length"`（彻底替代 `0.98` 启发式猜测；仅当 `finish_reason is None` 时保留 `OUTPUT_CAP_RATIO` 作为畸形代理兜底）；
    - 若 `finish_reason == "content_filter"` 且无任何正文与工具调用 → 抛出 `ProviderIncompleteResponseError(reason="content_filter")`（走与 3.2 相同的非模型错误计费契约：`ErrorCode.AGENT_RUN_FAILED`、`retryable=True`、`is_model_error=False`、进入传输后 `refundable=False`）。**注意**：相较于 `openai-agents 0.21`（忽略截断 `finish_reason` 并在 `ChatCmplStreamHandler` 内合成 refusal 而非抛异常），此处属于**有意识的显式行为收紧**，PR 1–2 双后端差异测试须将其标注为预期差异单独断言；
    - 依次为每个拼装完成的工具调用发 `ToolCallDone`，随后按顺序组装规范化 `output_items`：`[reasoning_item?, assistant_message_item?, function_call_items...]`（其中 `assistant_message_item` 统一采用 `{"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": text_buf, "annotations": []}]}`，不写 `FAKE_RESPONSES_ID`），发 `ResponseDone`。

#### 3.4 `ItemWireConverter`（`agent/runtime/wire.py`，单一事实源）

主循环与 `agent/loop/compaction.py` 共享同一模块，彻底删除对 `agents.models.*` 私有类的全部导入：

1. **`serialize_tools_responses()`**：从 `agent/tools/registry.py:get_exposed_tools()` 按 `LOOP_TOOL_NAMES` 固定顺序生成 Responses 工具列表，严格保持与旧 SDK 逐字节一致的键序与字段：`{"name": ..., "parameters": input_schema, "strict": False, "type": "function", "description": ...}`。
2. **`serialize_tools_chat()`**：生成 Chat Completions 工具列表，严格保持 `{"type": "function", "function": {"name": ..., "description": ..., "parameters": input_schema, "strict": False}}`（**必须保留 `"strict": False`**，否则破坏 `test_loop_agent.py` 及既有前缀缓存）。
3. **`to_responses_input(items)`**（供主循环与 `compaction._responses_input` 共用）：
   - 保留合法 Responses `reasoning`（含 `encrypted_content`）、`message`、`function_call`、`function_call_output` 与 `user`/`assistant` 简写项；
   - 过滤掉来自 Chat Completions 的合成 `reasoning` 项（含 `provider_data` 或缺少 `encrypted_content` 的 `type == "reasoning"` 项），防止跨协议 failover 或滚动发布命中旧缓存时触发 `/v1/responses` 400/422；
   - 剥离残留的 `id == "__fake_id__"` 与 `provider_data` 键（向后兼容旧 SDK 写入 Redis 的热缓存条目）。
4. **`to_chat_messages(system_prompt, items, *, replay_reasoning=True)`**（供主循环、`compaction._request_messages` 与 DeepSeek 400 预检共用）：
   - `messages[0] = {"role": "system", "content": system_prompt}`；
   - 统一提取 `type == "reasoning"` 项的思考文本（同时支持 Responses 的 `content[].reasoning_text` 与 Chat Completions 的 `summary[].summary_text`），直接内联合并到紧随其后的助手消息的 `"reasoning_content"` 字段（无需再做浅拷贝桥接函数）；
   - 将同轮连续的 `function_call` 项合并进同一条 `role="assistant"` 消息的 `tool_calls` 数组；当该助手轮无附带正文时严格输出 `"content": None`（JSON `null`，非 `""`，与旧 `Converter.items_to_messages` 逐字节一致）；
   - 将 `function_call_output` 转为 `{"role": "tool", "tool_call_id": call_id, "content": output}`；将 Responses `type == "message"` 展平为 `{"role": "assistant", "content": "..."}`。
5. **`rejects_missing_tool_turn_reasoning(provider, items)`**：当 `provider.kind.requires_tool_turn_reasoning` 为真（DeepSeek）时，直接对 `to_chat_messages("", items)` 的结果扫描最后一条 `role == "user"` 之后的所有消息，若存在带 `tool_calls` 却无非空 `reasoning_content` 的 `assistant` 消息则返回 `True`，跳过无效 failover 并保留原错。

---

### 4. 7 个生命周期钩子与不变量严格排序

原生循环 `run_native_streaming_agent` 以单一 `async def` 生成器驱动，每一步的同步边界显式可见，彻底消灭 SDK 后台任务竞态：

```mermaid
flowchart TD
    A["0. Run Init: 预算预检 / !continuing -> read_guard.begin_agent_run / initial_steering / build_run_input / MESSAGE_START / on_model_transport_start"] --> B["1. Pre-Call 钩子: promote_pending_reads -> begin_model_reply -> record_model_call -> Trimmer -> Soft-Landing"]
    B --> C["2. In-Stream 钩子: 两级超时 + 2s teardown / Preamble & 纯思考 Failover / 重复与泄漏早停 / Tool-Arg 进度"]
    C --> D["3. Post-Call (Pre-Tool) 钩子: 计耗时 -> 写 transcript -> 单次 llm_usage_event -> last_prompt_tokens -> thinking 日志 -> offer_reply_prebody / mark_latest_pending_body_streamed"]
    D -->|"无 function_call"| G["7. Run Finalization: 截断/软着陆/MESSAGE_END / 写 run_items / pending_steering"]
    D -->|"有 function_call"| E["4. Tool Execution (concurrency=1): TOOL_USE -> 5层守卫 + session_scope + tool_call_scope -> TOOL_RESULT -> boundary_steering"]
    E --> F["5. Post-Tool 同步停机检查 + 6. Steering 边界"]
    F -->|"未停机且未达 max_turns"| B
    F -->|"命中停机或达 max_turns"| G
```

#### 逐阶段精确顺序与不变量

0. **Stage 0 — Run Init（进入模型循环前）**：
   - 预算预检（`run_meter.exhausted` 直接发 `MODEL_CALL_LIMIT_ERROR_TYPE` 并返回）；
   - 按 `state["run_items"]` 判定是否续跑（`continuing`）：**仅当 `not continuing` 时调用 `read_guard.begin_agent_run()`**（对齐 `runner.py:1109-1110`：首次 run 清零单 run 读取计数，同轮续跑沿用 `state["run_items"]` 时保留已读计数）；
   - 消费初始插话（`_inject_initial_steering`）与待消费插话（`_take_pending_steering`），按 `build_run_input` 只追加构造 `transcript_items`，发 `MESSAGE_START`，并进入 `on_model_transport_start(run_outcome.mark_provider_attempted)` 作用域。

1. **Hook 1 — Pre-Call（每次模型调用前，严格按序执行）**：
   1. `req_ctx.promote_pending_reads()`（上一条回复读到的文件快照至此生效，独立 `try/except` 兜底）；
   2. `req_ctx.begin_model_reply()`（递增 `_reply_seq` 并记录 `_waiting_at_reply_start`，不受步骤 1 异常影响）；
   3. `run_meter.record_model_call()`，递增本 run 计数 `model_turns += 1`；
   4. `call_items = trimmer.trim_items(transcript_items, instructions_chars=len(system_prompt))`（1.5M 字符安全阀；未超限时零拷贝原样返回，超限时返回临时副本，永不修改 `transcript_items`）；
   5. 软着陆注入（不落盘、不写入 `transcript_items`）：当 `remaining = min(max_turns - model_turns, max_model_calls - run_meter.model_calls) < SOFT_LANDING_TURNS` 或 `run_meter.past_wrap_up` 为真时，在 `call_items` 末尾追加临时 `user` 收尾提醒（`LOOP_SOFT_LANDING_PROMPT` / `LOOP_TIME_LANDING_PROMPT` + `_landing_write_facts`），绝不改动静态 `system_prompt`；**严格对齐 `runner.py:554-564`：只要 `run_meter.past_wrap_up` 为真，即便同时命中了 `remaining < SOFT_LANDING_TURNS`，也必须调用 `run_meter.record_wall_clock_landing_call()`**，确保接近 `max_turns` 时跨过 `AGENT_RUN_WRAP_UP_AFTER_S` 仍能武装 L3 `wall_clock_wrap_up` 拦截；
   6. 启动单次调用计时并调用 `FailoverStreamClient.stream_turn(...)`（底层经 `install_async_cost_guard` 完成免费成本预留、`max_retries=0` 与 `provider_attempted=True` 置位）。

2. **Hook 2 — In-Stream（消费供应商流期间）**：
   - **两级超时 + 2s 后台 teardown（拉取协程时钟修正）**：沿用 `first_event_timeout_s`（MiniMax 95s / DeepSeek 65s）与 `stream_idle_timeout_s`（120s / 90s），超时或 `GeneratorExit` 时用 `_schedule_stream_teardown` 后台 2s 有界关流、绝不阻塞 failover 或在 `GeneratorExit` 内 `await`。**关键拉取架构修正**：在旧 SDK 中生产者独立于 `StreamAdapter` 运行，而原生单协程在 `yield StreamEvent(TEXT)` 期间会同步等待 `StreamAdapter` 的 DB 正文落库（上限 `STREAM_FILE_SAVE_TIMEOUT_S = 15s`）或下游慢消费；因此 `stream_timeouts.py` 的 Phase 2 `idle_timeout_s` 必须**仅累计等待上游 `aiter.__anext__()` 的静默时间，扣除在 `yield` 处挂起于下游消费者的时间**，防止正常 DB 保存或慢网客户端误触发上游模型空闲超时（Phase 1 `first_event` 仍在首条有效进度前严格按墙钟计时，空保活帧不重置两阶段计时器）。
   - **Preamble 扣留、服务身份回传与双分支 Failover**：
     - 在首个有效输出（`ReasoningDelta`/`TextDelta`/`RefusalDelta`/`ToolCallArgsDelta`）或终态到达前扣留 `ResponseStarted`；在 **preamble 放行时刻（首个有效进度）以及空流正常收尾时刻**（对齐 `model.py:743, 818`），必须回调 `on_served=run_meter.record_served_model` 与 `on_served_provider=run_meter.record_served_provider`，确保 `run_meter.last_served_model`、`last_served_provider_key`（`provider:model:key_slot[:responses]`）与 `last_served_reasoning_effort` 准确填充供 `wire_prefix_cache` 校验与 `run_report` 记账。
     - 严格保留 `model.py:772-781` 的双分支错误处理策略：`llm_failover.is_provider_unavailable(exc)` → 调 `arecord_failure(provider, session_id, exc)`（计入全局熔断器或冷却单 Key 并返回 `key_cooled`）；`llm_failover.is_in_stream_error(exc)`（含转换后的 `response.failed` 流内 `openai.APIError(status_code=None)`）→ 仅调 `apin_session_to_other(provider, session_id)`（单会话 pin，不计全局熔断，防止单个作者内容触发全站切备源）。
     - 仅流出思考（`answered == False`）遇上述可切换错误时，校验 `not rejects_missing_tool_turn_reasoning(backup, call_items)` 后无缝切换备源；已流出正文/拒答/工具参数（`answered == True`）后不再切换，按 `is_upstream_provider_error` 记录 `unrecovered_provider_error`。MiniMax 双凭证保持 `key_slot` 粘性、同槽不互切，单 Key 429/账号错仅冷却该 Key 并以 `key_cooled=True` 阻止 `arecord_success` 将会话 pin 到备源。
   - **流中早停守卫**：`ResponseStarted` 时重置本轮文本/思考缓冲与 `ReasoningLoopGuard`；`TextDelta` 上在 `overdue_file_bodies()` 时执行头部 `leaked_tool_call` 检测（命中即立刻中止流，仅将此前已完成的平衡前缀记入 `completed_items` 交回 `FILE_BODY_RESUME`），每 256 字符执行 `find_repetition_start` 检测；`ReasoningDelta` 上逐块送入 `ReasoningLoopGuard.feed`（命中即中止流并发 `REPETITION_LOOP_STOP_REASON` + `ERROR`）。
   - **工具参数流式进度**：`ToolCallStart` 发瞬态 `THINKING(step="tool_preparing")`；`ToolCallArgsDelta` 按 `TOOL_ARG_PROGRESS_BYTES=1500` / `TOOL_ARG_PROGRESS_INTERVAL_S=2.0` 节流发进度，按 `real_item_id` 或 `idx:{output_index}` 索引（不再需要 `FAKE_RESPONSES_ID` 过滤）。
   - **异常/取消记账**：未收到 `ResponseDone` 就发生异常、`CancelledError` 或 `GeneratorExit` 时，写入 0-token `llm_usage_event`（`_record_failed_attempt`），且 `_BudgetedAsyncStream` 的 `finally` 自动调度保守取消成本结算。

3. **Hook 3 — Post-Call / Pre-Tool（收到 `ResponseDone` 后、执行本轮工具前）**：
   1. 结束本轮 `model` 阶段计时（`outcome="completed"`）；
   2. 将 `ResponseDone.output_items` 追加至 `transcript_items`，记录 `last_response_output_capped` 与 `last_response_stop_basis`；
   3. 调用 `schedule_llm_usage_record(attribution, model=served_model, usage=usage, timing=call_timing)` 写入单次 `llm_usage_event`（保留单次调用时间戳用于峰谷电价精确计费）；
   4. 更新 `run_meter.last_prompt_tokens`；
   5. 记录 `log_thinking_before_answer`（独立 `try/except`，不中断运行）；
   6. **`offer_reply_prebody` 与 `mark_latest_pending_body_streamed` 竞态分析**：
      - **拉取式单协程消除了什么竞态**：在 `<file>第1章</file> + create_file(第2章)` 的常见路径下，当 `native_runner` 在 Hook 2 `yield StreamEvent(TEXT)` 吐出含 `</file>` 的分片时，`AgentTextShaper` 在见到 `<` 后已处于直通模式，`StreamAdapter` 会在同一个协程内同步 `await _complete_file_write()` 完成落库并调用 `_clear_pending_empty_file_guard(第1章)`，**然后**才恢复生成器继续读取流直至 Hook 3 与 Hook 4。因此原 SDK 中“生产者抢跑在 `StreamAdapter` 之前执行 `create_file(第2章)`”的异步队列竞态已从根源消失。
      - **仍必须保留与谨慎处理的三处细节**：
        1. **`offer_reply_prebody()` 不可删除，必须留在 Hook 3（工具执行前）**：当本条回复开始时没有任何待写文件，模型先写 `<file>正文</file>` 再在同一条回复里调用 `create_file`（先写后建），`StreamAdapter` 此时只能把正文暂扣在 `_held_reply`（`PREBODY_FILE_ID`），等待 `create_file` 返回 `body_in_reply=True` 才认领落库；而 `create_file` 依赖 `req_ctx.take_reply_prebody()`，故 Hook 3 仍须在工具执行前检查 `extract_reply_prebody(reply_text)` 并调用 `req_ctx.offer_reply_prebody()`。
        2. **`mark_latest_pending_body_streamed()` 建议保留为幂等防御层**：若 `StreamAdapter` 已在流中清掉待写条目，该方法为 O(1) 无害空操作；但当测试直接消费 `run_native_streaming_agent`（无 `StreamAdapter`）、`process_file_markers=False`、或 `</file>` 因尾缓冲尚未在 `TEXT` 阶段触发完成而需等 `TOOL_USE` 触发 `_end_reply_text()` 时，保留该标记可确保 100% 行为等价。
        3. **下游保存耗时与上游空闲超时隔离**：如 Hook 2 所述，`StreamAdapter` 在 `yield` 内同步落库耗时不计入上游 LLM 空闲超时。

4. **Hook 4 — Tool Execution（顺序执行 `concurrency=1`）**：
   - 若 `ResponseDone.output_items` 中不含 `function_call`，直接跳至 Hook 7 正常结束 run。
   - 否则按出现顺序**逐个串行**处理每个 `function_call`：
     1. 一次性解析 `raw_arguments`（`parse_json_object` + `json_repair`）；
     2. 先 `yield StreamEvent(TOOL_USE, {"id": call_id, "name": name, "status": "complete", "input": parsed_args})`（确保 `AgentTextShaper.end_segment(before_tool_call=True)` 与 `StreamAdapter._delete_targets` 在工具执行前就位）；
     3. 若 `name not in TOOL_FUNCTIONS`：构造本地化 `tool_not_found` 结构化错误，经 `failure_breaker.observe`（不计入熔断）后直接作为结果返回模型，不抛致命异常；
     4. 否则依次通过 **5 层同步守卫管道**（直接传 `req_ctx: AgentRequestContext`，零 `RunContextWrapper`）：
        - **L1（熔断/无进展短路）**：`failure_breaker.is_open` / `read_guard.is_open` 直接返回短路说明，保证多工具批次里后续 `call_id` 仍产出成对 `function_call_output`（零悬空调用）；
        - **L2（待写 `<file>` 逾期守卫）**：检查 `req_ctx.overdue_file_bodies()`，依次判定精确 `delete_file` 取消豁免、非冲突辅助工具插队额度（上限 2）、同目标重复 `write_chapter`/`create_file` 吸收额度（上限 1），其余硬挡回 `file_body_pending`；
        - **L3（墙钟收尾工具拦截）**：`run_meter.wall_clock_landing_injected` 且非精确取消时同步挡回 `wall_clock_wrap_up`；
        - **L4（编辑收敛 & 重复读取守卫）**：`RepeatEditGuard.plan()`（软跳过串行微调/刚写章节自读拦截/升级计数）→ `RepeatReadGuard.plan()`（第 4 次同键重读拦截）；
        - **L5（受控执行与后置记账）**：在 `run_meter.measure_stage("tool")` + `req_ctx.tool_call_scope(call_id)` 内调用工具 handler（每个生产工具自行经 `req_ctx.session_scope()` 独立开关短生命周期 DB Session），随后执行 `_record_pending_empty_file_type`、`_record_business_failure`、`read_guard.observe`、`edit_guard.observe`、`_attach_pending_file_reminder`、精确取消清理待写条目、`failure_breaker.observe`（及 `batch_replace_files` 跨文件成功重置）；
     5. 将 `{"type": "function_call_output", "call_id": call_id, "output": output_text}` 追加进 `transcript_items`；
     6. 立即 `yield StreamEvent(TOOL_RESULT, {"tool_use_id": call_id, "name": name, "result": mcp_text_result(output_text)})`（让 `StreamAdapter` 立即武装 `_pending_file_write` / `_arm_chapter_replace` / `_bind_reply_prebody` / 推送 `file_edit_*`）；
     7. 在工具结果后调用 `_consume_boundary_steering`（若有新插话则发 `steering_received`）。

5. **Hook 5 — Post-Tool 同步停机检查（取代 `_stop_run_after_tools` 与 `_is_new_model_turn_event`）**：
   - 本批全部工具执行并产出成对 `function_call_output` 后，在进入下一次模型调用前同步检查（按优先级）：
     1. `failure_breaker.trip is not None` → 退出循环，发 `MESSAGE_END(TOOL_FAILURE_STOP_REASON)` + `ERROR`；
     2. `read_guard.trip is not None` → 退出循环，发 `MESSAGE_END(NO_PROGRESS_STOP)` + `ERROR`；
     3. `run_meter.exhausted` → 置 `run_meter.budget_stopped = True`，发 `MESSAGE_END(MODEL_CALL_BUDGET_STOP_REASON)` + `ERROR`；
     4. 本批存在 `file_body_pending` 且 `req_ctx.overdue_file_bodies()` 非空 → 正常退出循环，交回 `loop/engine.py` 走 `FILE_BODY_RESUME`；
     5. `run_meter.wall_clock_landing_exhausted` → 正常退出循环，按墙钟软着陆收尾。
   - 若本轮全部工具执行完毕且 `model_turns >= AGENT_TOOL_CALL_MAX_ITERATIONS` → 置 `max_turns_exhausted = True` 退出循环。

6. **Hook 6 — Steering 边界（Phase 1 保持兼容，预留 Phase 2 扩展口）**：
   - **Phase 1 行为**：工具边界消费到的插话继续暂存 `mid_run_steering`，在 run 结束时写入 `state["pending_steering"]`，由 `loop/engine.py` 决定追加续跑 run 并附带 `STEERING_FOLLOWUP_CONTEXT`（100% 兼容现有 `service.py` 的 `unconsumed_steering` 缓存跳过判定与全部 steering 回归测试）。
   - **Phase 2 可选扩展**：由于原生循环已完全显式掌控 `transcript_items`，后续只需加开关（如 `AGENT_NATIVE_MID_RUN_STEERING`）即可在 Hook 5 之后直接将 `{"role": "user", "content": steering_text}` 追加进 `transcript_items` 在同一次 run 内生效，零架构返工。

7. **Hook 7 — Run Finalization（收尾与异常边界）**：
   - 严格沿用现有终态优先级：早停（`repetition_stopped` / `leaked_tool_call_stopped`）→ `failure_breaker.trip` → `read_guard.trip` → `run_meter.budget_stopped` → 纯思考撞输出上限（`output_at_cap and _last_response_is_thinking_only` → `OUTPUT_TRUNCATED_STOP_REASON` + `ERROR`）→ 轮数/预算/墙钟耗尽（含 `RunExecutionPolicy.defer_wall_clock_soft_landing` 延迟交回）→ `MESSAGE_END`（命中上限时带 `OUTPUT_CAPPED_KEY=True`）。
   - 异常传播路径：对照 `FailoverStreamClient.unrecovered_provider_error` 判定 `is_model_error`，按 `refundable = is_model_error or not provider_attempted` 设置事件字段，仅 `is_model_error` 时携带 `error_source="model"` 驱动 `StreamAdapter` 置 `RunOutcome.terminal_model_failure=True`，100% 守住 [model-error-only-refund](../../implemented/bug-fix/2026-11-20-round-billing-model-error-only-refund.md) 与免费每日/终身/同 IP 网络配额不变量。
   - `finally` 块：`finish_timing`、`run_meter.record_agent_run`、更新 `state["run_items"]`（仅干净完成或 `leaked_tool_call` 平衡截断时写入；异常/超轮数清空）、写入 `pending_steering`，并在 `GeneratorExit` 时用 `_schedule_background_aclose` 避免在 `finally` 中挂起。

---

### 5. 灰度发布、回滚策略与测试迁移计划

#### 5.1 运行时切换与零发版回滚

- 在 `apps/server/config/agent_runtime.py` 新增环境变量开关：
  - `AGENT_RUNTIME_BACKEND`（合法值 `openai_agents` | `native`，非法值安全回退默认值）。
  - PR 1–2 默认 `openai_agents`；Staging 全量实网验证通过后，PR 3 将默认值切为 `native`，生产上线保留即时将环境变量改回 `openai_agents` 的秒级零发版回滚通道；完成稳定观察期后由 PR 4 移除旧后端与 `openai-agents` 依赖。
- **滚动发布 Redis `wire_prefix_cache` 防碰撞保障**：
  - 现行 `tools_schema_sha256()` 哈希的是 provider-neutral 的 `get_exposed_tools()` 而非最终线格式 JSON；若 `native` 与 `openai_agents` 的线格式存在哪怕 1 字节差异，仍会通过 Redis 校验却导致上游 KV 缓存 miss。
  - 因此 Phase 1 **强制要求双后端字节级等价**（含 `/v1/responses` 的 `tools` 键序、`strict: false`、`include: []` 与 `/v1/chat/completions` 的 `content: null`、`strict: false`），并由自动化差异测试锁死；如后续某次优化需要有意改变顶层请求字段，必须同步在 `wire_prefix_cache` 校验键上追加线格式版本号盐值。

#### 5.2 分阶段 PR 拆分（PR 1 – PR 4）

| 阶段 | 范围与改动 | 默认后端 | 验收门禁 |
|---|---|---|---|
| **PR 1：纯业务解耦 + 原生 Core 实现** | 1) 将 6 个零 SDK 依赖模块迁入 `agent/runtime/guards/`，在 `agent/openai_agents/` 留 re-export shim；<br>2) 实现 `agent/runtime/{types,wire,stream_timeouts,adapters/*,failover_client,tool_executor,usage_metering,runner}.py` 与 `AGENT_RUNTIME_BACKEND` 分发；<br>3) 落地双后端字节等价套件 `test_wire_parity_native_vs_sdk.py` 与全部 10 项隐藏回归缺口用例。 | `openai_agents` | 全部现有测试零修改通过 + 原生单测 + 双后端原始请求字节 100% 一致（含滚动发布 Redis 双向跨读） |
| **PR 2：压缩统一 + Bucket A/B 测试迁移** | 1) `loop/compaction.py` 在 `native` 后端下切换至 `ItemWireConverter`（校验前缀逐字节一致）；<br>2) Bucket A（10 个真实 HTTP/SSE 测试文件）参数化覆盖 `("openai_agents", "native")`；<br>3) Bucket B（12 个轻量类型替身文件）去除 `RunContextWrapper`/`ModelInputData` 依赖；<br>4) 部署 Railway Staging 并开启 `AGENT_RUNTIME_BACKEND=native`。 | `openai_agents`（Staging 显式设为 `native`） | Bucket A 双后端全绿 + Bucket B 全绿 + Staging 冒烟通过 |
| **PR 3：Staging 实网验收 + 生产灰度切流** | 在 Staging 针对真实 MiniMax `/v1/responses` 与 DeepSeek `/v1/chat/completions` 跑完完整实网清单（见 5.4）；验收通过后将默认后端切为 `native` 并随受控发布上线生产，保留 `AGENT_RUNTIME_BACKEND=openai_agents` 即时回滚能力。 | `native` | Staging 实网清单全项留证 + 生产观察期 KV 缓存命中率、TTFT、错误/退费率无回归 |
| **PR 4：移除 `openai-agents` SDK 与收尾** | 1) 迁移 Bucket C（13 个 SDK 内部/monkeypatch 测试文件）与 Bucket D（21 个纯 import 路径文件）；<br>2) 将 PR 1–3 验证过的原始线报文冻结为 `tests/test_agent/fixtures/wire_parity_golden.json`；<br>3) 删除 `agent/openai_agents/` 目录与 `requirements.txt` 中的 `openai-agents` 行；<br>4) 更新 `apps/server/agent/AGENTS.md` 并将本决策记录移至 `implemented/`。 | 仅 `native` | 全量 `pytest` + `ruff check` + 零 `import agents` 静态检查 + 黄金字节契约全绿 |

#### 5.3 存量 56 个测试文件分桶迁移方案与 10 项必补缺口

盘点全仓共 15 个生产文件（其中仅 6 个直接导入 `agents.*`）与 56 个测试文件（27 个含 `agents.*`，29 个仅含 `agent.openai_agents.*`）：

- **Bucket A（10 个真实 HTTP/SSE 测试，最高价值防护网）**：`test_minimax_responses_api`、`test_wire_prefix_cache`、`test_cost_budget`、`test_tool_failure_breaker`、`test_round3_runner`、`test_llm_failover`、`test_repeat_read_guard`、`test_repetition_loop`、`test_output_truncated_stop`、`test_output_truncation_continuation`。PR 1–3 参数化双后端并行跑，移植其中 4–5 个小 SDK 类型子用例。
- **Bucket B（12 个轻量 SDK 类型替身测试）**：去除 `RunContextWrapper`（直传 `AgentRequestContext`）、替换 `ModelInputData`/`CallModelData`/`MaxTurnsExceeded` 为原生类型，将 `test_loop_agent_e2e` 与 `test_file_body_resume` 的 scripted model 迁移至原生 `StreamModelAdapter` 替身。
- **Bucket C（13 个 SDK 内部与 monkeypatch 测试）**：`Converter` 断言迁移至 `ItemWireConverter` 契约测试；`Runner.run_streamed` / `_build_agent` / `build_failover_chat_model` 补丁改为注入原生适配器替身；PR 4 删除 SDK 专属的 `TracingProcessor` 与 `provider_managed_retries_disabled` 子用例，保留并行工具参数 `output_index` 追踪验证。
- **Bucket D（21 个纯业务守卫/事件/超时测试）**：借 PR 1 的 re-export shim 零改动保绿，PR 4 批量更新导入路径至 `agent.runtime.guards.*`。

**PR 1 必须同步补齐的 10 项高风险回归用例**（覆盖现有单测盲区）：
1. **成本守卫非绕过验证**：真实 `AsyncOpenAI` + `install_async_cost_guard` + `MockTransport` 驱动两套原生适配器，验证创建 `AICostReservation`、传输前置 `provider_attempted=True`、402 成本兜底拦截及完成结算（严防误调 `.stream()`）。
2. **`GeneratorExit` / `CancelledError` / 早停一体化收尾**：在真实成本守卫流中分别以 `aclose()`、`task.cancel()` 与 `leaked_tool_call`/`repetition_loop` 中断，同时断言零 `RuntimeError`、2s 内后台关流、`AICostReservation.settled_units` 保守结算、0-token `llm_usage_event` 落账及失效 `wire_prefix_cache` 清理。
3. **端到端 `response.incomplete(reason="max_output_tokens")` + `<file>` 残稿落库与续写**：联动 `loop/engine` + `StreamAdapter`，覆盖新建章节截断补存 + `_BODY_CUT_CONTEXT(op=append)` 以及整章替换保护原文 + `_CHAPTER_REPLACE_CUT_RETRY_CONTEXT`。
4. **非 token 上限 `response.incomplete`（如 `content_filter`）**：验证原生 `ProviderIncompleteResponseError` 不触发 failover、不置 `unrecovered_provider_error` / `error_source="model"`，映射为 `ErrorCode.AGENT_RUN_FAILED`、`retryable=True`，且在 `provider_attempted=True` 时 `refundable=False`（同时在双后端测试中显式标注 ChatCompletions `finish_reason="content_filter"` 相对 `0.21` 的预期收紧差异）。
5. **MiniMax 双 Key 粘性 + 单 Key 429 冷却 + 备源切换**：验证 `key_cooled=True` 阻止 `arecord_success` 将会话 pin 至 DeepSeek，且 `served_key_slot` 正确写入 `provider_cache_key`。
6. **单轮多工具调用（`concurrency=1`）+ 途中触发守卫 + `session_scope()` 隔离**：验证严格串行、每工具独立开关 DB Session（异常回滚关闭）、`tool_call_scope(call_id)` UI 侧通道隔离，以及第 1 个工具熔断时后续调用短路并保持 `completed_items` 成对。
7. **拉取单协程下 `<file>` 与 `offer_reply_prebody` 交错**：全链路验证（a）`<file>第1章</file> + create_file(第2章)` 不误报 `file_body_pending`，与（b）无待写文件时 `<file>正文</file> + create_file` 正确触发 `offer_reply_prebody` 并由 `StreamAdapter` 绑定落库，同时验证 `StreamAdapter` 慢落库不误触发上游 `stream_idle_timeout_s`。
8. **Chat Completions `finish_reason == "length"` + 尾帧/重复 usage + 空 role 过滤**：验证真实截断检测、不因 `finish_reason` 提前终止而丢失末尾 `choices=[]` usage、重复 usage 不双倍累加、空 role chunk 不误置 `ttft_ms`/`answered`。
9. **双后端字节级 KV 前缀等价与 Redis 跨读**：捕获真实 `httpx.Request.content` 原始 UTF-8 字节，覆盖两协议 `tools` JSON（主循环与 `compaction.py` 一致）、多轮 `encrypted_content`/`reasoning_content` 连续性、跨协议双向 failover、Stage 1 `tool_archive` / Stage 2 压缩前缀匹配，以及 `openai_agents` ↔ `native` Redis 双向跨读。
10. **流中早停（`leaked_tool_call` / `repetition_loop` / `reasoning_loop`）状态洁净**：验证 `leaked_tool_call` 仅保留平衡前缀供 `FILE_BODY_RESUME` 复用、绝不写入 `wire_prefix_cache` 且正确结算中止流成本。

#### 5.4 Staging 实网验收清单（PR 3 切默认前必须完成）

- MiniMax `/v1/responses` 连续多轮写作（含工具调用与 `<file>` 正文）：核对 `prompt_cache_key`、`wire_prefix_cache` 命中与上游 `cached_tokens` 命中率维持 >=96%、无副本断崖，且紧接 Stage 2 压缩命中同一 KV 缓存树。
- 人工构造低 `max_output_tokens` 触发真实 `response.incomplete(reason="max_output_tokens")` 与 DeepSeek `finish_reason="length"`：确认残稿保存与断点续写全链路无异常。
- 模拟主源失败/流内 `response.failed`：确认未出正文及仅思考阶段自动无缝切至 DeepSeek 备源（`reasoning_content` 完整回放），已出正文阶段触发 `terminal_model_failure=True` 并准确退还额度。
- 免费账号验证每日 3 条 / 终身 12 条 / 同 IP 共享 9 条与内部 ¥5 成本兜底拦截及中止流保守结算均与旧后端口径一致。

---

## Alternatives considered

### 1. 继续留在 `openai-agents` 0.21（或同步升级 FastAPI + Prefect 以迁至 `openai-agents` 0.25+）

- **最强论点**：留在 `0.21.1` 零迁移工作量，当前生产已稳定运行；若升级 FastAPI 与 Prefect 解除 `starlette` 约束，还能获得官方 `0.25+` 的修复与后续特性，无需自维护 SSE 解析器。
- **放弃原因**：`0.21.1` 已因 `starlette<0.51` 与 `prefect==3.7.2` 的耦合永久锁死，无法获得安全与协议更新，且在 ~3,786 行适配层中混入了约 1,200–1,600 行高维护成本的 SDK 绕过代码（丢失 `finish_reason`、`ContextVar` span 陷阱、异步队列竞态、私有 `Converter` 导入）。即便投入高风险成本同步大升级 FastAPI + Prefect 以采用 `0.25+`，SDK 仍无法解决 ZenStory 的核心问题：`0.23+` 的 `response.steer` 依赖 OpenAI 服务端有状态 Responses API（MiniMax 无状态 `store=False` 不可用）、`response.incomplete` 依然抛致命 `ModelBehaviorError`、`Agent.as_tool` 依然吞掉子 agent 流式 SSE 事件阻塞 `#502`。

### 2. 迁移至 PydanticAI（`pydantic-ai-slim[openai]`）

- **最强论点**：Python 生态中类型设计最优雅的轻量框架，无 Starlette 冲突，原生提供 `agent.iter()` 步进控制、`run.enqueue()` 插话以及内置的 `OpenAIResponsesModel` + `openai_prompt_cache_key` 支持，长期社区维护活跃。
- **放弃原因**：PydanticAI 强制要求所有历史经过自身的 `ModelMessage` / `ThinkingPart` 中间 IR 与基于 `griffe` 的工具 schema 生成器，破坏了 ZenStory `wire_prefix_cache` 与 `compaction.py` 的逐字节前缀等价保证；其内置 `FallbackModel` 无法表达“仅流出思考时的流中切换 + DeepSeek 400 缺失思考预检 + MiniMax 双 Key 粘性”，且仍需自写两级流超时、2s 后台 teardown、非致命 `response.incomplete` 适配与 `AsyncOpenAI` 成本守卫补丁，并重写全部 27+ 个 SDK 测试——实质是用一层新的漏水抽象替换旧的漏水抽象。

### 3. 迁移至 LangGraph（`langgraph` + `langchain-openai` / `langchain-deepseek`）

- **最强论点**：成熟的状态机、检查点持久化与多子图编排能力，对未来 `#502` 多子 agent 协作有现成的图抽象与可观测生态，且核心包不直接锁死 Starlette。
- **放弃原因**：ZenStory 已在 [remove-graph-agent](../../implemented/simplification/2026-11-17-remove-graph-agent.md) 中通过盲测证实单循环架构胜出并主动删除了图编排；重新引入 LangGraph 及其三包 LangChain 栈不仅带回 `BaseMessage`/`additional_kwargs` 在 `reasoning_content` 与 `encrypted_content` 上频繁漂移的历史痛点，而且 Pregel 超步缓冲模型与 ZenStory 要求的单协程同步 `<file>` 捕获、5 层工具守卫及流中早停天然冲突。

### 4. 迁移至 AWS Strands Agents、Google ADK 或 Claude Agent SDK

- **最强论点**：三大厂商官方 SDK 均内置较完整的多 agent/子 agent 委派原语（Google ADK `LlmAgent`、Strands 多 agent 模式、Claude Agent SDK 经过实战验证的 harness）。
- **放弃原因**：存在不可调和的硬阻塞——`google-adk` 声明 `fastapi>=0.133,<1` 与当前 `fastapi==0.123.7` / `prefect==3.7.2` 直接冲突且以 Gemini + LiteLLM 二次转译为中心；`claude-agent-sdk` 强绑定 Anthropic 协议与本地 Claude Code CLI 子进程，无法驱动 MiniMax/DeepSeek 且破坏进程内 `session_scope()` 与 `install_async_cost_guard`；`strands-agents[openai]` 无条件拉入 `boto3`/`botocore` 与 `opentelemetry-sdk` 重型依赖，并以 Bedrock 形态 IR 转译消息、缺乏文本循环同步插话与双协议流中切换能力。

### 5. 引入 LiteLLM 统一模型层 + 自研极简循环

- **最强论点**：若未来快速接入十余家异构大模型供应商，LiteLLM 可免去逐家编写适配器，同时保留自研循环的完整控制权。
- **放弃原因**：ZenStory 当前且可预见的生产供应商仅有 MiniMax 与 DeepSeek 两家 OpenAI 线兼容接口，已由 `openai>=3.0.0,<4` 原生覆盖。引入 LiteLLM 会额外带来庞大的传递依赖树（`aiohttp`、`tokenizers`、`jinja2` 等）与 300–500 MB 内存开销，并在 `AsyncOpenAI` 之上多插一层字典转译，增加 `prompt_cache_key`/`encrypted_content`/工具顺序被静默改写以及干扰 `install_async_cost_guard` 异常分类的风险，当前收益为零。

### 6. 在 Phase 1 同步重写 `loop/engine.py`、`StreamAdapter` 或引入全新的自研消息 IR

- **最强论点**：借本次替换一次性把 `loop/engine.py` 的外层续跑循环、`<file>` 捕获和原生运行时合为一体，结构更紧凑。
- **放弃原因**：改动面过大且难以做双后端字节级对拍验证。`loop/engine.py` 与 `StreamAdapter` 承载了大量经过生产事故打磨的落库并发、残稿补存、整章替换撤销与计费边界逻辑；Phase 1 保持 `StreamEvent` / `WritingState` / Responses item dict IR 稳定，才能用 `AGENT_RUNTIME_BACKEND` 做原子级灰度切换和零风险回滚，也为后续 Phase 2 演进留出清晰分界。

---

## Consequences

### 收益

- **彻底解除依赖锁死**：PR 4 移除 `openai-agents` 后，不再受 `starlette>=1.3.1` 牵制，服务端依赖树更轻且零新增第三方包（直接复用已有 `openai>=3.0.0,<4`）。
- **架构净减与行为显式**：现有 `agent/openai_agents/` 4 个核心适配文件共 ~3,786 行，其中很大一部分（`tools_adapter.py` 中 ~85% 的 5 层业务守卫、`runner.py` 中约 900–1,000 行中英文软着陆模板 / `_landing_write_facts` / 工具参数进度 / 早停与终态矩阵）属于 ZenStory 领域逻辑而非 SDK 样板，将如实迁入 `agent/runtime/`。整体评估 `agent/runtime/`（不含原封不动迁出的 `guards/`）规模约为 **2,000–2,600 行**（净删约 **1,200–1,600 行** 与 SDK 对抗的胶水、伪造事件与竞态补丁，并消除全部 `Converter` / `FAKE_RESPONSES_ID` / `_materialize_responses_tool_params` 私有导入），代码量实事求是而控制流彻底显式。
- **协议能力与健壮性实质提升**：
  - Chat Completions 路径拿到真实 `finish_reason == "length"`，告别 `OUTPUT_CAP_RATIO = 0.98` 猜测；
  - Responses 路径原生非致命处理 `response.incomplete(reason="max_output_tokens")`，不再伪造事件或拦截 `ModelBehaviorError`；
  - 单协程拉取消除异步队列 Producer/Consumer 竞态、消除 `ContextVar` span 跨上下文报错，同步停机检查成为自然的一等控制流；
  - 主循环与 `compaction.py` 共享单一 `ItemWireConverter`，杜绝工具 schema 或历史格式漂移击穿 KV 缓存。
- **解锁 `#502` 后续演进**：原生循环天然支持按子集工具与独立预算调用可组合子循环并直通流式 SSE 事件，同时为 Phase 2 原生 run 内插话预留零成本挂点。

### 代价与风险

- **自维护两套薄协议适配器**：ZenStory 需自行维护 `ResponsesStreamAdapter`、`ChatCompletionsStreamAdapter` 与 `ItemWireConverter`（约 400–500 行），应对上游 MiniMax/DeepSeek 流式分片边界变化；通过 PR 1 落地的 `httpx.MockTransport` 差异测试与 PR 4 冻结的 `wire_parity_golden.json` 黄金契约进行长期防护。
- **未来接入非 OpenAI 线协议供应商需补写适配器**：若未来引入原生 Anthropic Messages 或 Gemini 协议，需新增一个约 150 行的 `StreamModelAdapter` 实现，而非框架内切换字符串；因适配器接口已抽象收敛，扩展成本可控且不污染上层循环。
- **单协程拉取对超时与成本守卫提出显式约束**：必须在 `stream_timeouts.py` 中严格区分“上游等待静默时间”与“下游 `yield` 落库耗时”，并坚持调用 `client.*.create(..., stream=True)` 以防绕过 `install_async_cost_guard`；上述约束均已纳入 PR 1 的 10 项强制回归用例。
- **过渡期维护双后端开关**：PR 1–3 期间需短暂维护 `AGENT_RUNTIME_BACKEND` 与 `agent/openai_agents/` shim，严格限定在 Staging 与生产观察期结束后由 PR 4 清理，不长期并存两套实现。
