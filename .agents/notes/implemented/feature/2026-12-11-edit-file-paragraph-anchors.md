# edit_file 按段落号定位修改

关联：[Issue #584](https://github.com/zenstory-ai/zenstory/issues/584)、[工具调用报错加固](../bug-fix/2026-11-28-tool-call-error-hardening.md)、[段落字数视图](2026-11-26-tools-grep-batch-replace-and-paragraph-markers.md)、[范围读取的重复读取键](../bug-fix/2026-10-25-range-reads-own-repeat-read-key.md)。

## Problem

`edit_file` 只能靠 `old` / `anchor` 的文字定位，`anchor_not_found` 仍是最常见的编辑失败：模型凭记忆复述原文时有几处字词对不上，章节越长越明显。继续放宽模糊匹配会提高改错位置的风险，与「不放宽段落换行、不模糊猜测」的既有边界冲突。

## Decision

段落与 `[Pxx · N字]` 一致：一个非空行算一段，从 1 开始（`content_range.paragraph_line_spans`）。现有写入保护全部保留（`_commit_ai_content`、陈旧检查、`body_guards`、原稿备份、撤销与版本历史）。

1. **`edit_file` 每处修改可带 `paragraph`**（`file_ops/paragraph_targets.py`）：`old` 只在该段内找（段内多处用 `occurrence`）；不给 `old` 时 `replace` 整段改写（保留段首缩进）、`new=""` 删段（连同分隔空行，删到文末时删前面的分隔）；`insert_after` / `insert_before` 另起一段，分隔与缩进跟随原文。服务端按调用前的正文把同一段上的修改合成一条精确 `replace`，按数组顺序交给现有提交路径；执行前按已执行修改平移位置、重算 `occurrence`，前面的修改碰到这一段（包括在段首段尾同一行紧接着写字）就报 `invalid_edit`，不猜位置；`continue_on_error=true` 时合进这一段的每条原始修改都列入 `failed_edits`，不只报第一条。合成修改的执行信息按下标另行传递，不放在修改字段里，模型传来的修改不能冒充。
   - **段内匹配与部分成功**（2026-12-15 线上巡检修复）：上线后 3 天数据（877 次带 `paragraph` 调用、5,802 条修改）显示带 `paragraph` 的失败率达 20.9%（不带时 5.3%），原因有二：(a) `plan_paragraph_edits` 此前忽略 `continue_on_error=true` 一律整批回滚，把多条里错 1 条的情况放大为整批失败并累计打爆熔断器；(b) 已读段落内只做逐字匹配，丢掉了旧路径原有的标点模糊与小幅近似匹配兜底。现调整为：
     - `continue_on_error=false` 时仍整批拒绝；`continue_on_error=true` 时仅跳过解析/定位/冲突失败的对应段落（同一段上的其他修改一并记入 `failed_edits`，绝不半改同一段），其余合法段落与普通修改照常提交并返回 `partial_success`；全部失败时仍不提交并返回 `all_failed`。
     - 该段本请求已看过（`is_seen` 通过或 `exact_only=false`）且调用未显式指定 `match_mode="exact"`、且 `old`/`anchor` 不含换行时，段内逐字/引号等价未命中后，仅在**该单段内**依次尝试 `find_fuzzy_spans`（忽略标点空白）与收紧阈值的 `find_approximate_match`（改写 ≤18%、≥8 字；删除 ≤12%、≥15 字且校验句边界），并沿用 `extend_span_over_edge_punct` 避免双标点，仍绝不跨段猜测。
   - `old` 不在该段报 `old_not_in_paragraph`（附该段原文；`old` 含换行时明示跨段修改请去掉 `paragraph`），越界报 `paragraph_out_of_range`（附总段数）。误带的 `[Pxx · N字]` 前缀先去掉再匹配（文件本身含这种标记时不去）。
   - 本请求没看过这一段（读过全文，或范围读取 / `updated_paragraphs` 展示过）时：不抄原文的整段改写、删段、插段以独立错误类型 `paragraph_not_read` 拒绝（避免混入 `invalid_edit` 误导为「参数不完整」）；带 `old` / `anchor` 的修改要求它们在全文唯一（`anchor_ambiguous`），与不带 `paragraph` 时的唯一性守卫一致，避免凭更早轮次记下的段落号改到错位的段。
   - CRLF 文件里段内修改 `new` 的换行与不带 `paragraph` 时一样改写成 CRLF。
   - `body_guards` 与改动明细（卡片、SSE、版本摘要）都按模型原本的每条修改，而不是合成的整段替换。成功结果附 `updated_paragraphs`：改动处前后各一段的新编号原文。
2. **`read_files(paragraphs="a-b")`**：单文件按段落号读局部，带 `[Pxx · N字]`，记范围快照（覆盖全部段落时按全文记）；`RepeatReadGuard` 单独计键。
   - 也接受逗号分隔的多段（`"35,39"`、`"3-5,12"`，`，` / `、` 同样分隔）：排序并合并重叠或相邻段，合并后最多 10 段；段与段之间写明 `……（P36–P38 未读取）……`，`MAX_RANGE_CHARS` 按各段合计并在截断说明里给出剩余段的 `paragraphs` 写法；越界段丢弃并说明，全部越界仍报 `paragraph_out_of_range`。已读区间按每段各自记，不记两段之间的整块，未读的中间段仍受「没看过这一段」守卫；重复读取键用合并后的段列表；非法写法的报错列出可用格式。
3. **`<turn_context>` 的 `[全文]` 正文带段落号**（默认开启）：快照、`context_fingerprints` 与陈旧检查仍用原文；标注开销计入 `AGENT_LOOP_TURN_CONTEXT_MAX_TOKENS`，截断稿与角色卡（正文混有元数据拼出的行）不标注。
4. **未改动全文不重复返回**：本轮上下文实际发出了带段落号的全文、本请求没写过、读到的正文与上下文逐字相同时，不带范围的普通 `read_files` 由 `RepeatReadGuard` 换成精简行和一句说明。温缓存指针（前文那份可能是没有段落号的 `read_files` 结果）、角色卡与 `show_paragraph_stats=true` 的读取照常返回，模型要段落号时总能拿到。
5. **上线指标**：`anchor_not_found` 占 `edit_file` 调用的比例、每轮工具调用次数，以及新错误类型的比例与 `paragraph` 使用率。

## Alternatives considered

- **bash（内存文件系统 + grep/sed）作写入路径**。最强理由：模型熟悉 shell，离线评测里 token 最省、最快。未采用：成功率没有提升，写入命令约三成实际没改却返回 0，还出现过整份文件被清空；要补写前写后核对，且会绕开版本并发、撤销与计费回执。
- **只读 bash 用于读取和搜索**。最强理由：没有写入风险、省 token。暂不采用：读取类工具很少出错，收益只在成本，等本方案指标出来再评估。
- **继续放宽模糊匹配**。最强理由：不改工具契约。未采用：提高改错位置的概率。
- **用行号代替段落号**。最强理由：与 `grep -n` 习惯一致。未采用：正文里两者几乎等价，段落号能复用现有 `[Pxx]` 标记与 `search_files` 返回格式。
- **上下文先不带段落号**。最强理由：不增加每轮输入。未采用：要先读一次才拿到编号，省下的调用又补回来；前面轮次的前缀不变，成本可控。
- **「全文已给出」做成执行前拦截**。最强理由：不用读数据库。未采用：执行前无法确认作者是否在生成期间改过文件；放在执行后按读到的正文逐字比对更可靠。

## Consequences

- **收益**：模型只需说出改哪一段，`old` 只要段内几个字；失败时直接拿到这一段原文或总段数。离线回放（21 个场景 × 2 轮）里定位正确率高于原生工具、工具调用更少，样本小，尚非定论。
- **成本**：`[全文]` 正文每段多约 10 个字符，短行多的文件接近上限时更早被截断；工具 schema 与系统提示变化让发布后首轮前缀缓存失效一次；温缓存指针指向的前文全文不一定带段落号（例如此前一轮普通 `read_files` 的结果），这类文件再读时照常返回全文，省不下这次读取。
