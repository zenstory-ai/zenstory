# Responses 适配器读完响应体，让 HTTP 连接回到连接池

## Problem

[原生 Agent Core](../architecture/2026-12-01-native-agent-core-phase1.md) 上线后，同一轮里第 2 次及以后的 MiniMax 模型调用，首字延迟（`llm_usage_event.ttft_ms`）比旧运行时多了约 1.1 秒（p50 约 3.4 秒 → 约 4.5 秒）；每轮第一次调用不变，DeepSeek（Chat Completions）也不变。请求体与旧 SDK 逐字节相同，计时窗口里的 CPU 开销只有毫秒级。

原因在连接生命周期：`agent/runtime/adapters/responses.py` 收到 `response.completed`（或按输出上限截断的 `response.incomplete`）后立刻 `return`，`finally` 里关闭流，这时分块编码的结束标记还没读到。httpcore 只把两端都处于 DONE 的 HTTP/1.1 连接放回连接池，没读到结尾就关闭的响应会直接断开连接，所以下一次调用总要重新做 TCP + TLS 握手。从生产实例到 MiniMax 实测一次握手约 0.57 秒（TCP 约 175 ms、TLS 1.2 约 390 ms），新连接的 TCP 慢启动还会拖慢几十 KB 到几 MB 的请求体上传。旧的 `openai-agents` 0.21 会把流读到结尾，连接能复用；Chat Completions 适配器本来就读到 `[DONE]` 之后，不受影响。每轮第一次调用距上一轮通常超过 keep-alive 的 5 秒，新旧都要握手，所以没有变化。

## Decision

- `ResponsesStreamAdapter.stream_turn` 发出 `ResponseDone` 之后，先用 `adapters.drain_after_terminal` 把响应体读到结尾，再按原路径关闭。终态之后到达的内容一律丢弃，不改变任何事件或语义。
- 读结尾有上限 `TERMINAL_DRAIN_TIMEOUT_S`（1 秒，按每次调用计）。超时或出错时只记一条 INFO 日志（`Responses stream body not drained after terminal event`，仅错误类型，不记内容），回到原来的直接关闭；取消路径（`GeneratorExit` / `CancelledError`）照旧走后台 teardown，不读结尾。正常情况下结束标记紧跟在终态事件后面，读结尾只要几毫秒。
- 回归测试 `tests/test_agent/test_responses_connection_reuse.py` 用本机真实 HTTP/1.1 服务器数连接（`httpx.MockTransport` 不经过连接池）：三次顺序调用只开一条连接；服务器迟迟不发结束标记时调用仍在上限内结束。
- 生产上验证：同一轮第 2 次及以后调用的 `ttft_ms` p50 应回到约 3.4 秒，每轮第一次调用保持约 4.5 秒。回落不到 0.7 秒以上就说明还有别的原因，需要把首字计时拆段。

## Alternatives considered

- **给 AsyncOpenAI 传一个 `keepalive_expiry` 更长的 http_client**：最有力的理由是它还能让每轮第一次调用复用连接，再省约 0.5 秒以上。但它不修本身的缺陷：连接没读完就关，池子里永远没有可复用的连接，延长保留时间没有意义。它还要和 MiniMax 边缘的空闲超时对齐，否则会拿到已被对端关闭的连接。先修缺陷，延长保留时间另作一批。
- **在发出 `ResponseDone` 之前读结尾**：好处是不依赖调用方把生成器迭代到底。代价是最坏情况下 `ResponseDone` 要晚 1 秒交给 runner。runner 与 `FailoverStreamClient` 本来就迭代到 `StopAsyncIteration`，所以放在之后。
- **不读结尾、改用 HTTP/2**：多路复用可以绕开这个问题，但要引入新的传输配置和依赖，还要确认 MiniMax 边缘支持，改动面远大于这个缺陷本身。

## Consequences

- 同一轮里后续调用省掉一次 TCP + TLS 握手和新连接的慢启动。按上线后约 365 轮估算，每轮累计首字等待 p50 约少 4–5 秒、p90 约少 26–35 秒；服务端也少了每次调用一条新连接的开销。
- 正常结束的调用在 `ResponseDone` 之后多读几毫秒；服务器不发结束标记时每次调用最多多等 1 秒（工具执行随之推后），然后退回原来的行为。首字计时在 `ResponseDone` 时已经记下，不受影响。
- 计费、额度、成本兜底与取消语义不变：`drain_after_terminal` 只在终态之后运行，只吞掉普通异常，取消照常向上抛。终态之后读到的帧仍经过成本守卫的流包装，若带用量会再调一次 `settle_model_call`，它按 `settled_units` 加锁判重、幂等返回，不会重复结算。
