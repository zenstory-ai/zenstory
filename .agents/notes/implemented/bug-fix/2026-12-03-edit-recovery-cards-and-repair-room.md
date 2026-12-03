# 编辑失败后同轮修复：卡片收起、未读文件附候选片段、部分失败留修复余量

## Problem

edit_file 找不到原文（`anchor_not_found`）约占编辑调用的 2%，多发生在模型引用 300 字以上原文时；绝大多数情况下模型会在同一轮里重新定位并改成功。但存在四个连带问题：

1. 聊天里每张失败或部分失败的编辑卡都一直保持红色/琥珀色。即使文件最后改对了，相当一部分编辑轮次仍显示失败卡，作者会误以为修改没做成。
2. 部分失败提示 `partialFailureHint.notFound`（「部分目标片段未在原文中找到，其余修改未生效。」）有歧义：「其余」可以理解成「其他已成功的修改也没生效」。
3. 本请求还没读过文件时，edit_file 以 `match_mode="exact_normalized"` 严格匹配（[batch-tool-calls-and-session-snapshots](../architecture/2026-11-21-batch-tool-calls-and-session-snapshots.md)）。这条路径找不到原文时只报「exact match」失败，不像模糊匹配路径那样附上 `suggest_similar_lines` 候选片段，模型只能再猜一次或整章重读。
4. `RepeatEditGuard`（[repeat-edit-guard-and-thresholds](../feature/2026-11-23-repeat-edit-guard-and-thresholds.md)）把 `status="partial"` 且 `mutation_applied=True` 的调用记为一次干净的写后修改。刚写完的章节只有 2 次修改额度；如果其中一次是部分失败，紧接着修补失败项的那次调用会被 `post_write_limit` 拦下，失败的那几处就一直没改。

## Decision

- **前端收起已修复的失败卡**（`apps/web/src/components/chat/editRecovery.ts`、`RecoveredEditNote.tsx`、`OrderedMessageItems.tsx`）：在同一条 assistant 消息（同一轮）里，按调用顺序与文件 id 做结构比较。若某个 edit_file 调用失败（错误类型归为 notFound / ambiguous / invalidEdit）或部分失败（`failed_edits` 非空或 `partial_success`），而它**之后**同一文件 id 上有一次干净成功（`status=success`、`mutation_applied=true`、无 `failed_edits`）的 edit_file，或有一次已提交（非 `dry_run`）且 `files` 覆盖该文件的 batch_replace_files，就把这张卡收起成一行弱化文字「AI 已重新定位并完成这处修改」，点开后显示原卡。没有后续成功时原卡不变。整次失败为 `stale_content`（作者改动）或保护类拒绝的卡不收起；部分失败卡按调用整体判断，不区分其中失败项的类型（服务端守卫也把部分失败里的 `stale_content` 当作可修补）。文件 id 依次取结果里的 `id` / `file_id`，最后取调用参数里的 `id`。样式沿用 `ReadOnlyToolGroup` 的弱化单行加展开。
- **改写部分失败提示**：zh 改为「部分目标片段未在原文中找到，这几处没有修改；其余修改已保存。」，en 同义改写。只改 notFound 一条。
- **未读文件严格匹配失败也给候选片段**（`apps/server/agent/tools/file_ops/edit.py` `_exact_miss_candidates`）：replace / delete / insert 锚点三条 `exact_normalized` 未命中路径附上与模糊路径相同、有界的 `suggest_similar_lines` 候选（最多 3 段，每段 160 字），提示逐字复制后重试。匹配规则不变：仍然只做逐字与确定性空白/换行/引号等价匹配，未命中时不落任何修改。调用方显式指定 `match_mode="exact"` 的逐字路径不变。
- **部分失败给一次修复余量**（`apps/server/agent/runtime/guards/repeat_edit_guard.py`）：刚写完的章节上，第一次 `status="partial"` 且 `failed_edits` 含 `anchor_not_found` / `stale_content` 的调用不计入 `post_write_clean_calls`（`_FileEditState.post_write_repair_exempted`），这样随后修补失败项的调用可以执行。每个文件只豁免一次，之后的部分失败照常计数，`POST_WRITE_BLOCK_AT`、微调循环、已有文件安全上限与拦截硬上限都不变。

计费、额度与退还规则不变（[model-error-only-refund](2026-11-20-round-billing-model-error-only-refund.md)）；文件版本并发、内容保护与撤销不受影响。

## Alternatives considered

- **失败后直接隐藏失败卡**：界面最干净，作者也不需要知道中间失败过。但会丢掉「这里曾经失败过」的可核查记录；如果后续成功只是改了同一文件的别处，作者也没有入口看到原卡。所以改为收起，可以展开。
- **按失败卡和成功卡的原文预览相似度判断「是不是修了同一处」**：能更精确地只收起真正被修复的那一处。但这需要比较自然语言文本、设定相似度阈值，属于仓库禁止的启发式语义判断，阈值也会误判。所以只比较文件 id 和调用顺序：同一文件上之后有一次完全成功的编辑，就表示模型已经针对这个文件收尾。
- **把后续部分成功也算作修复**：可以覆盖「修好了大部分」的情况。但后续调用本身还有失败项，把前面的失败卡收起会掩盖真实的未完成状态。所以只认干净成功。
- **未读文件严格匹配失败时退回模糊匹配**：能直接减少一次往返。但未读文件不做模糊/近似匹配是有意设计的保护，防止模型凭记忆改到错误位置。候选片段只出现在错误信息里，不放宽任何匹配规则。
- **部分失败的调用完全不计入写后额度**：修复路径最宽松。但模型可以一直发「部分失败」的调用绕过写后上限，形成微调循环。限定每个文件只豁免一次，既给修复留出空间，上限仍然有效。

## Consequences

- 收益：模型在同一轮修复后，作者看到的是一行弱化说明，不再是醒目的失败卡；部分失败提示不再让人误以为已保存的修改也失效；未读文件的严格匹配失败附带候选原文，模型更容易一次改对；刚写完的章节部分失败后，修复调用不会被写后上限挡掉。
- 成本：前端多一次按轮遍历工具调用（线性，按消息 memo）。收起只在 `OrderedMessageItems`（有 `display_events` 的消息与直播流）生效，没有 `displayItems` 的旧消息仍按原样显示。严格匹配失败的错误信息变长（候选最多约 500 字），模型这一步的输入 token 略增。写后额度在最坏情况下多出一次 edit_file 调用。
