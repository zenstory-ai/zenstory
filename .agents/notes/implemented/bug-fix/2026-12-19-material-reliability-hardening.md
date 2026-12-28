# Agent Note: 素材拆解可靠性加固（章节摘要纯文本兜底、内容审查单次切备与断点续跑防退化）

Status: implemented

关联：补充 [2026-11-25 章节摘要切回 MiniMax](../architecture/2026-11-25-reduce-deepseek-failover-and-summary-cost.md)、[2026-10-08 JSON 修复](2026-10-08-material-llm-json-repair.md)、[2026-10-26 主备切换边界](../architecture/2026-10-26-failover-after-reasoning-and-in-stream-errors.md) 与 [2026-10-05 任务错误码与退额](2026-10-05-material-job-failure-codes-and-refunds.md)。

## Problem

对近 30 天生产环境素材拆解（50 个 `ingestion_jobs`：34 `completed`、15 `completed_with_errors`、1 `failed`）的只读审计暴露三类高频可修复故障：

1. **章节摘要 `invalid_llm_output` 占全站格式错误的 25/26**：全部发生在 2026-11-25 章节摘要去掉 `response_format={"type":"json_object"}` 切回 MiniMax（`reasoning_effort="low"`）之后。同步查验 Prefect 失败任务元信息证实，26 次失败全部为 `finish_reason=stop` 且 `content_length` 落在 131–238 字（正好是合法摘要长度），即模型省略了外层 `{"summary": "..."}` 包装（或漏闭合 `}`）而直接输出了完整摘要文本；解析端直接抛 `LLMOutputError` 丢弃已付费生成的摘要。
2. **MiniMax 内容审查（HTTP 422 / 业务码 1026、1027）导致正常网文章节丢失（近 30 天 11 次）**：现行同步 failover 仅对 5xx/429/超时/连接/账号故障切换备源，422 一律直接报错，即使备源 DeepSeek 已配置且可正常拆解，也没有机会挽救该单章。
3. **断点续跑把 `completed_with_errors` 退化为 `failed`（线上 `job 142`）**：一本已成功 108/109 章、处于 `completed_with_errors`（可检索）的素材在用户点击重试时，仅重跑剩余 1 章；该章再次命中 `content_filtered` 后，`_raise_if_all_failed` 见本轮 `1/1` 失败便抛出 `ERR_MATERIAL_EXTRACTION_FAILED`，既不退额度又把整本素材状态覆写为 `failed`，导致已完成的 108 章从素材搜索结果中消失。

## Decision

1. **章节摘要零成本格式加固与纯文本兜底**（`flows/atomic_tasks/summaries/chapter_summary_tasks.py`、`flows/utils/clients/llm.py`）：
   - `generate_chapter_summary_task` 的用户提示词末尾显式要求只输出 `{"summary": "本章摘要"}`，源头降低无包装概率。
   - `MaterialLLMClient.extract_json_from_response` 在非截断（`finish_reason != "length"`）且存在开括号 `{` 但缺失闭括号 `}` 时，剥离尾部围栏后交由 `json_repair` 修复一次；截断输出（`finish_reason == "length"`）与纯非 JSON 仍严格抛 `LLMOutputError`。
   - `generate_chapter_summary_task` 仅在 `extract_json_from_response` 抛 `LLMOutputError` 且 `finish_reason == "stop"` 时，对不含 `{`/`}`/残留围栏的纯文本内容执行既有 `validate_chapter_summary_data`（50–500 字；结构完整的 JSON 摘要自 2026-12-28 起放宽，见[说明](2026-12-28-keep-overlong-chapter-summaries.md)）校验；校验通过则零额外调用接收并记录脱敏 warning（仅含 `chapter_id` 与 `response_length`），否则照常失败。不增加任何自动付费重试，也不引入自然语言关键词启发式。
2. **素材调用内容审查单次切备，不计熔断、不钉死会话**（`services/material/job_errors.py`、`agent/core/llm_failover.py`、`flows/utils/clients/llm.py`）：
   - 从 `job_errors` 暴露 `is_content_filter_exception(exc)`，复现既有的结构化协议信号判定（HTTP 400/422 + MiniMax 1026/1027 或显式 content-policy 协议字段，绝不匹配参数错误 2013 或上下文超长 1039）。
   - `llm_failover.create_chat_completion` 新增显式开关 `fail_over_on_content_filter: bool = False`，仅由 `MaterialLLMClient._call_model` 开启。主源命中内容审查且存在备源时，仅对本次请求切到备源，**不调用 `record_failure`（不计熔断、不冷却 Key）且不调用 `record_success`（不把同书后续章节钉死在备源）**。无备源或备源也拒绝时，沿用既有不可重试的 `content_filtered` 脱敏错误分类。
3. **断点续跑保留 `completed_with_errors`**（`flows/pipelines/subflows/chapter_extraction_flow.py`）：
   - `_raise_if_all_failed` 新增 `previously_completed: int = 0` 参数，三项 Stage 1 能力（`summaries`、`plots`、`mentions`）均传入该能力在 checkpoint 中已完成的章节数。
   - 致命停止（账号/预算/试拆上限）和全量平台故障（全部 `is_llm_service_failure`，需触发 `ERR_MATERIAL_LLM_UNAVAILABLE` 退额）继续照常抛错；仅当 `previously_completed > 0` 且本轮失败为内容/解析级错误时，不再抛出 `ERR_MATERIAL_EXTRACTION_FAILED`，保持 `completed_with_errors` 并持久化本轮 `chapter_failures` 详情，确保已完成章节继续可检索。

## Alternatives considered

1. **在 `generate_chapter_summary_task` 遇到 `LLMOutputError` 时自动重试一次 LLM 或切回 DeepSeek JSON mode**：
   - 最强理由：服务端强制 JSON 格式，格式一致性最确定。
   - 拒绝原因：切回 DeepSeek 会恢复此前 96% 的 DeepSeek 素材现金账单（见 2026-11-25 笔记）；自动重试付费调用违背 `AGENTS.md` 与 2026-10-08 约束；而实测 26/26 失败均已返回完整合法长度的摘要，纯文本兜底 + 提示词加固可以零成本解决。
2. **让 `content_filtered` 直接复用 `is_provider_unavailable` 走标准 failover**：
   - 最强理由：代码改动最少，无需单独分支。
   - 拒绝原因：标准 failover 会累加主源熔断计数并把 `material:novel:{id}` 会话钉死在备源 5 分钟，一个用户连续触发 3 章内容审查就会让全站写作与拆书切到 DeepSeek 产生高额现金支出；单次请求切备不计熔断、不钉会话可以把 DeepSeek 支出严格控制在被拦截的单章上（按近 30 天统计仅约 11 次/月）。
3. **断点续跑对任何非致命失败（包括全部 503/超时）都保留 `completed_with_errors`**：
   - 最强理由：用户永远不会在续跑后看到 `failed`。
   - 拒绝原因：续跑 `completed_with_errors` 会预扣一次素材拆解额度；若平台或上游确实 503/超时不可用，必须抛出 `ERR_MATERIAL_LLM_UNAVAILABLE` 以触发自动退额，不能把平台故障算到用户额度头上。

## Consequences

- **收益**：
  - 消除 `stage1.summaries` 因省略 JSON 包装导致的 `invalid_llm_output`（近 30 天 25/26 项格式失败），零额外模型成本。
  - MiniMax 内容误拦（1026/1027）的单章可由 DeepSeek 静默补齐，不污染全局熔断也不把整本书粘到备源。
  - 断点续跑不再把已有完成章节的素材覆写为 `failed` 导致搜索不可见，同时完整保留平台故障的退额契约。
- **代价与边界**：
  - 若模型对章节摘要在 `finish_reason=stop` 下返回非摘要闲聊且恰好在 50–500 字内且不含 `{`/`}`，会被当作摘要接收；由强化后的 JSON 提示词与既有长度/非空校验共同收敛风险。
  - 单章内容审查切备会产生该单章的备源调用费用；免费试拆场景仍受 `material_trial_call` 的单账号终身 1 元预算事前预留约束。
