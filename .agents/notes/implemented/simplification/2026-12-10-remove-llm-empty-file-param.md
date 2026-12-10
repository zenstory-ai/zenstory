# Agent Note: 从模型工具 Schema 中移除 create_file / write_chapter 的 empty 参数

Status: implemented

反转：[作者只要建文件时，空文件不等正文](../bug-fix/2026-10-22-author-requested-empty-files.md)。
关联：[单循环 agent](../architecture/2026-11-16-single-loop-agent.md)、[正文待写守卫](../bug-fix/2026-10-21-fast-mode-summary-and-file-body-turn.md)、[两次回复写正文](../bug-fix/2026-10-10-file-streaming-protocol-two-replies.md)。

## Problem

[2026-10-22 决策](../bug-fix/2026-10-22-author-requested-empty-files.md) 在引入 `create_file(empty=true)` 时曾明确否决「只靠模型传 `empty`、不看路由兜底」的方案，原因是模型可能用它绕过本该写入的正文。2026-11-16 迁移至单循环 agent 移除路由层后，`AgentRequestContext.author_wants_no_body()` 退化为无条件放行，且 `runtime/tool_executor.py` 在待写正文逾期期间把 `create_file(empty=true)` 列入非冲突白名单。

2026-11-10 至 2026-12-10 线上 30 天全量生产数据表明，该参数已演变为严重的稳定性与体验漏洞：

- `create_file(empty=true)` 合计 206 次（57 轮），**0 次**为真实作者要求的空文档（误用率 100%）：
  - 102 次（49.5%）用于 `create_file(empty=true) + edit_file(append)` 绕开 `<file>` 流式写入协议，且模型在长会话上下文中自我强化该模式；
  - 40 次（19.4%）在待写文件逾期后反复触发 `create_file(empty=true)` 与 `delete_file` 的空转死循环，直至撞上 540s 墙钟；
  - 38 次（18.4%）一次性批量创建数十个空壳角色/设定文件并把设定正文直接倾倒在聊天气泡中，浪费多轮额度；
  - 19 次（9.2%）留空未补；7 次（3.4%）对本来就无需 `<file>` 的 `folder` 冗余传参。
- `write_chapter(empty=true)` 合计 32 次（16 轮），其中 31 次（96.9%）误用（如作者要求写后续章节时被模型批量建成空章），仅 1 次（3.1%）为真实新建空白章节。
- 合计 237/238（99.6%）为误用。与此同时，作者在左侧文件树手动新建空文件的操作路径更短且无需消耗 AI 额度。

## Decision

1. 从 `CreateFileInput` 与 `WriteChapterInput` 的 Pydantic 模型及暴露给模型的 JSON Schema 中彻底移除 `empty` 参数；`create_file` 与 `write_chapter` 实现不再分支处理 `empty` 或发出 `empty_by_request: true`，同步删除 `AgentRequestContext.author_wants_no_body()`。
2. `runtime/tool_executor.py` 的 `_is_non_slotted_create_file` 仅对 `file_type="folder"` 与非空 `source_text` 放行，不再放行 `empty=true`；`_match_same_target_pending_writer_repeat` 不再检查 `validated.empty`。
3. 同步移除 `prompts/base.py` 中英双静态桶中关于 `empty=true` 的协议条款。
4. 因 `_ToolInputModel` 保持 `extra="ignore"`，存量会话历史中若模型仍偶发传入 `empty=true`，服务端会安全忽略该键并按正常 `<file>` 槽位走 `awaiting_body` / `pending_empty_file_unwritten` / `file_body_pending` 守卫，绝不产生失控空壳。
5. `stream_adapter.py`、`stream_billing.py` 与 `round_outcome.py` 保留只读侧对历史 `empty_by_request` 字段的容错检查，不破坏既有单测与边界兼容。

## Alternatives considered

- **保留 `empty` 参数，但限制单轮最多 1 次且在存在待写文件时拒绝**。最强理由：仍可覆盖极少数（30 天内 1 次）作者让 AI 建单个空白章节的需求，改动看似更保守。被否：无法阻止占比最高（49.5%）的 `empty=true + edit_file` 绕流模式，且继续把 `empty` 留在模型 Schema 和系统提示中会持续消耗前缀 token 并诱发模型在每轮尝试走捷径；作者在 UI 新建空文件本来就更快且零额度消耗。
- **在服务端通过关键词/正则判断作者是否要求建空文件，仅命中时放行 `empty=true`**。最强理由：试图复刻原路由层 `write_content=false` 护栏。被否：违反仓库「禁止基于自然语言关键词/正则推断意图」原则，且在 2026-10-22 原决策中已被明确否决。
- **保留 `empty` 参数但改为显式报错拒绝**。最强理由：向模型明确反馈该参数已下线。被否：在存量会话迁移期若模型从上文模仿传入 `empty=true`，直接报错会白白浪费 1 轮 LLM 调用；静默忽略并直接进入标准 `awaiting_body` + `<file>` 流程既能当场完成首份文件，又能通过既有的 `pending_empty_file_unwritten` / `file_body_pending` 守卫立刻拦住批量空壳与逾期空转。

## Consequences

- 收益：从根源消除 99.6% 误用引发的批量空壳、空转撞墙钟与绕开 `<file>` 流式写入三类线上故障；精简两个高频工具 Schema 与中英系统提示 token 占用；简化 `mcp_tools.py`、`tool_executor.py` 与 `tool_context.py` 的状态分支。
- 代价：工具清单前缀变化一次（发布切换期有一次正常前缀缓存冷启动）；极少数希望 AI 一次性建多个空白占位章节的作者需在左侧文件树手动新建，或在对话中按常规写作流程推进。
