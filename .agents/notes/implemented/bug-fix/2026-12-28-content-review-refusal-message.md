# 内容被供应商审查拦下时说明原因

## Problem

供应商以 `content_filter` 结束响应时，作者看到的是通用的「生成回复时发生错误，请重试」。提示没有说明原因，作者只会以为是系统故障，在同一个对话里反复重发。

## Decision

- `classify_stream_exception` 把 `ProviderIncompleteResponseError(reason="content_filter")` 映射为新错误码 `ERR_AGENT_CONTENT_BLOCKED`，其他原因仍是 `ERR_AGENT_RUN_FAILED`。
- 文案说明内容被模型供应商的审查拦下，并建议新开对话再试；9 个语系同步，后端保留中英兜底。
- 重试按钮、不切换备用模型、计费都不变：进入供应商调用后照常计入次数。[原生 agent core](../architecture/2026-12-01-native-agent-core-phase1.md) 中的计费约定仍然有效，只有错误码不同。

## Alternatives considered

- **免费账号没有保存内容时退还次数。** 最强理由：作者没有拿到内容却少了一次。未采用：产品决定保持现有计费口径，请求已经产生模型成本。
- **提示换个说法或直接重试。** 最强理由：审查有随机性，原样重发有时能通过。未采用：产品决定引导新开对话，不带入之前的上下文。
- **复用 `ERR_AGENT_REQUEST_DECLINED`。** 最强理由：文案已有各语系翻译。未采用：它说的是模型拒绝了要求，并断言作品没有改动；审查拦截时，本轮可能已经保存过内容。

## Consequences

- 作者知道是审查拦截，也知道下一步可以做什么；日志中的 `error_code` 可以直接区分这类失败。
- 供应商不返回触发的片段，提示无法指出是哪一句。
- Chat Completions 通道在已有正文或工具调用后才以 `content_filter` 结束时，仍按正常结束处理，不会出现这条提示；这次没有改变。
- 发布期间前后端版本不一致时，仍显示通用错误提示，刷新到新页面后恢复。
