# 正文 `</file>` 落库撞上内层墙钟软着陆收尾与 `source_text` 长粘贴唯一窗口回切

## Problem

生产排查暴露两处低风险边界缺口：

1. **正文刚在 `</file>` 完整落库即撞上内层 `wall_clock` 软着陆，导致空聊天回复与误导性暂停卡（`OBS-05`）**：
   - 生产事故（`2026-12-03 18:09Z`，会话 `59e2d711`，run `758af8d2`，作者指令「写第十章正文」）：第 6 跳在 `<file>…</file>` 中写完 7,850 字完整正文并成功落库（`File content saved successfully`），恰好在进入该跳前跨过 `AGENT_RUN_WRAP_UP_AFTER_S` 触发了内层 `runner.py` 墙钟软着陆（`stop_reason="run_deadline_exceeded"`）。
   - 此前 `loop/engine.py` 仅在 `in_self_check=True`（第 2 次自查 run）传入 `RunExecutionPolicy(defer_wall_clock_soft_landing=True)`；第 1 次写章 run 的 `defer_wall_clock_soft_landing=False`，导致 `runner.py` 直接发出 `ITERATION_EXHAUSTED(layer="tool_call", limit="wall_clock")` 和 `MESSAGE_END(stop_reason="run_deadline_exceeded")`，外层 `engine.py` 在 `if errored or tool_call_exhausted: break` 处直接退出，绕过了既有 `pending_self_check` + `wrap_up_self_check_skipped_text` 的干净收尾逻辑（见 [2026-11-18-loop-prod-review-followups.md](2026-11-18-loop-prod-review-followups.md) 与 [2026-11-21-agent-single-history-and-usage-norm.md](../simplification/2026-11-21-agent-single-history-and-usage-norm.md)）。结果前端存下 `content=""` 的空消息，仅附一张声称「AI 先写下了阶段总结」的 `wall_clock` 暂停卡。
   - 若同一场景发生在资料文件（`outline`/`character`/`lore`）写完 `</file>` 时，同样会因所有文字被 `<file>` 捕获而出现空聊天回复。

2. **`create_file(source_text=...)` 长粘贴回切的两处确定性边界误拒**：
   - 抽样近 7 天生产全部 22 次 `source_text_not_in_author_message` 失败：除 AI 自写/改写、漏行跳段、去前缀等应严格拒绝的样本外，有 5–6 次是作者原文 500–8,771 字长粘贴在 `_match_long_paste_verbatim_snap`（见 [2026-11-25-tool-error-governance-contracts-and-matchers.md](2026-11-25-tool-error-governance-contracts-and-matchers.md)）中触发两类纯机械误拒：
     - **重复边界行误拒**：当首行或尾行（如 `---` 分隔线或重复小标题）在作者消息别处再次出现时，`len(first_hits) != 1 or len(last_hits) != 1` 直接拒判，即便精确行数窗口 `(first_idx, first_idx + len(cand_lines) - 1)` 在作者消息中唯一命中。
     - **少于 50 行的长段落粘贴悬崖**：15–49 个长段落组成 1,200–2,500 字粘贴时，模型 JSON 复制哪怕仅 1 个内部行错/漏 1 个字（例如 45/46 = 97.83% 或 14/15 = 93.33%），就会跌破 `exact_count / len(cand_lines) >= 0.98` 而整份拒判。

## Decision

1. **所有单循环 run 统一经 `RunExecutionPolicy(defer_wall_clock_soft_landing=True)` 将内层墙钟软着陆交由 `loop/engine.py` 按结构化事实收尾**：
   - `RunExecutionPolicy` 新增 `wall_clock_interrupted: bool = False`，由 `runner.py` 在延迟交回时写入 `bool(reasoning_deadline_cut or run_meter.wall_clock_landing_exhausted)`，明确区分模型自然收束与思考截停/收尾拦截耗尽。
   - `loop/engine.py` 在每个 run 均传入 `defer_wall_clock_soft_landing=True`，并在 `MESSAGE_END` 与 `StreamAdapter` 落库结算完成后统一判定：
     - **`in_self_check` 干净收尾**：沿用 `_can_soft_land_self_check`；若上一轮停在 `</file>` 且自查 run 未产出任何聊天文字（`run_ended_on_file and not tail_text.strip()`），补发 `run_support.wrap_up_self_check_skipped_text`，按 `end_turn` 收尾、不发暂停卡。
     - **正文写入 run 干净收尾（`_can_soft_land_after_saved_body`）**：仅当 `not in_self_check`、`not wall_clock_interrupted`、`bool(new_saved_content)`（本轮确认落库未自查的 `draft`/`script` 正文）、`ends_on_file_block(tail_text)`（闭合 `</file>` 且之后无作者可见回复）、`not output_capped`、无待写空文件、无未保存整章替换、无截断补全残稿、无未执行工具协议、无插话时，补发确定性 `wrap_up_self_check_skipped_text` 并以 `end_turn` 正常结束、不发暂停卡。
     - **非正文闭合 `</file>` 软着陆**：例如 `outline`/`character`/`lore` 刚闭合 `</file>` 落库且无未完文件/残稿/中断，但需保留 `wall_clock` 暂停卡时，先补发 `run_support.wrap_up_text` 再发暂停卡（`StreamAdapter` 将 `stop_reason` 置为 `run_deadline_exceeded`），避免空白聊天消息。
     - 其余情况（模型已在 `</file>` 后自写总结、存在待写空文件/残稿/未保存替换/强制中断/插话等）照旧补发 `ITERATION_EXHAUSTED(wall_clock)` 与空文件结算，保持 `wire_prefix_cache`、计费与既有墙钟契约不变。

2. **收紧精准、严格无歧义的 `_match_long_paste_verbatim_snap` 回切条件（不削弱防幻觉保护）**：
   - 将首尾各自唯一检查改为**精确行数连续窗口唯一检查**：`candidate_windows = [(f, f + window - 1) for f in first_hits if (f + window - 1) in last_hit_set]`，仅 `len(candidate_windows) == 1` 时放行（多处同长匹配仍一律拒绝，且严格禁止跳行/漏行/插行）。
   - 在既有 `exact_count / len(cand_lines) >= 0.98` 之外，针对 `>=500` 字符且 `len(cand_lines) >= 3` 的长粘贴，允许「仅 1 个内部行存在极小字符差异（`char_diff <= 4`，`_SOURCE_SNAP_SINGLE_LINE_MAX_CHAR_DIFF`）且首尾行及全部其余行 100% 精确一致」回切作者原始字节；多行差异或单行改写（`char_diff > 4`）仍一律拒绝。落库内容始终为 `author_message[start:end]` 原始字节，不改动工具 schema（`EXPOSED_TOOLS_SHA256` 不变）。

## Alternatives considered

1. **在 `OBS-05` 场景下只补一句确定性总结但仍然发出 `wall_clock` 暂停卡**：
   - 最强理由：如果作者本轮要求连写两章（如「写第 10、11 章」），仅写完第 10 章就到时，保留暂停卡可以让作者直接点「继续」。
   - 未采用：与 [2026-11-18-loop-prod-review-followups.md](2026-11-18-loop-prod-review-followups.md) 已落地的外层 `past_wrap_up` 行为直接矛盾（仅差 2 秒跨过 `wrap_up_after_s` 就会给出截然不同的卡片体验）；生产数据已证明单章落库后弹通用「继续」卡会导致 71% 用户误点续写出多余章节。模型若确实在 `</file>` 后写了分章进度总结，则 `ends_on_file_block` 为假，暂停卡照常保留。

2. **放宽 `source_text` 以允许去掉 Markdown `> ` / 私有区项目符号或跳过空/多行**：
   - 最强理由：可进一步覆盖抽样中用户把指令和原文写在同一行或带 Word 特殊项目符号的几例失败。
   - 未采用：剥离前缀或允许行数不等会引入「静默丢弃或静默补回作者文本」的归属模糊，违背 `source_text` 逐字连续原文的核心防幻觉契约；模型对这类需裁剪/整理的资料本就应省略 `source_text` 走 `<file>` 流式写入。

## Consequences

- **收益**：
  - 消除正文 `</file>` 落库恰逢内层墙钟软着陆时的空白聊天消息与虚假「AI 先写下了阶段总结」暂停卡，使内层与外层 `wall_clock` 收尾行为完全一致。
  - 在保持 100% 作者原始字节落库与零歧义前提下，消除重复边界行与 `<50` 行长段落粘贴单字复制笔误导致的 `source_text` 误拒（抽样可消除约 25% 误拒），不触发任何 `EXPOSED_TOOLS_SHA256` 或 `PROMPT_BUDGETS` 变更。
- **成本与风险**：
  - `loop/engine.py` 的所有 run 现在均延迟 `ITERATION_EXHAUSTED(wall_clock)` 到 `MESSAGE_END` 之后由外层决定是否发出；若未来有消费者不经 `StreamAdapter` 直接读取 `run_loop_agent_streaming` 的 `MESSAGE_END.stop_reason`，需以紧随其后的 `ITERATION_EXHAUSTED(limit="wall_clock")` 为准（与此前 `in_self_check` 及待写空文件延迟路径一致）。
