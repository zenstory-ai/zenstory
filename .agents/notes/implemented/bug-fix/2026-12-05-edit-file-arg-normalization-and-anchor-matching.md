# 根治 `edit_file` 参数错位、≥200 字近似匹配失效与大文件/多段候选盲区

## Problem

对生产环境 `prod-v2026.12.05.1` 近 24 小时 881 次真实 `edit_file` 调用做逐条取证后，非干净率（`hard_errors` 40 次 + `partial_applied` 67 次）达 **12.1%**，其中最集中的两类可根治根因为：

1. **参数结构错位引发的 `invalid_edit`（18 例）**：
   - 模型（尤其在 MiniMax 响应转换后）常提前闭合 `edits` 数组，把唯一缺少写入正文的 `text` 或 `new` 字段写在外层（既出现在 1 条 `edits`，也出现在 4 条 `edits` 中仅最后 1 条缺 `text`）；因 Pydantic `_ToolInputModel` 配置 `extra="ignore"`，外层字段被静默丢弃，导致报错且模型看不到自己错位的原因。
   - 另有一类多条溢出（外层出现 `item` + `new`/`text`）或同级孤立元素 `{"$text": "..."}`（实测线上案例中 `$text` 与前一条 `anchor` 逐字相同，绝不可盲目折叠为插入正文，否则会静默重复插入原段），旧实现仅报 `missing op` 或吞掉外层键。
   - 单处近似/段落兜底命中时 `occurrence > 1` 报错未明确提示去掉 `occurrence` 或改为 `occurrence=1`。
2. **`anchor_not_found`（103 条失败项）中的两处硬缺陷**：
   - **`SequenceMatcher(..., autojunk=True)` 导致 ≥200 字文本匹配崩溃**：`text_matching.py` 在 `_seeded_approximate_scan` 对齐阶段已显式关闭 `autojunk=False`，但打分阶段（`_seeded_approximate_scan`、`_full_approximate_scan`、`_block_similarity`）仍用默认 `autojunk=True`。在 200+ 字符的归一化外文（英/西/印尼/葡/越等拉丁字母表）或高频字文本上，`autojunk` 会把绝大多数高频字母标为垃圾字符，实测把真实相似度 0.938 的 248 字符片段打崩到 **0.2857**，直接跳过 `min_similarity=0.75` 甚至低于候选下限 `0.30`。
   - **`suggest_similar_lines` 在 47.5%（48/101）的 `anchor_not_found` 上返回空列表 `[]`**：旧实现仅拿整个 `pattern` 逐一对比单个段落，遇到多段落 `old`（占全部失败的 50.5%，其中 49% 首行或尾行在原文里逐字存在）、超长大纲段落中的短锚点、或繁简字漂移时全部掉到阈值以下；且在 10k–129k 字超长文件上只返回裸片段，缺少 `[Pxx · start_char=N]` 定位锚点，模型只能盲猜重试。

## Decision

严格保持精确/模糊写入安全边界（不猜测歧义参数、不放宽跨段合并与 BUG-21 短标题守卫、绝不在写入匹配层静默做繁简转换）：

1. **`apps/server/agent/tools/tool_inputs.py`（结构化入参归一与显式报错）**：
   - 在 `normalize_edit_file_args` 中新增 `_fold_misplaced_top_level_payload`：仅当 `edits` 为非空数组、外层不含 `item`、且数组中**恰好只有 1 条**修改缺少必填正文（`insert_after`/`insert_before`/`append`/`prepend` 缺 `text` 或 `replace` 缺 `new`）时，无歧义地把外层 `text` / `new`（含 `new_text` / `newText`）折入该条并弹出已消费的外层键。
   - 在 `EditFileInput._normalize_aliases` 中新增 `_check_misplaced_top_level_edit_keys`：当外层存在 `item` 或折叠后仍有未消费的外层 `text`/`new` 且 `edits` 存在不完整项时，立即返回明确的中文结构错位错误（引导模型把完整字段放进 `edits` 数组元素内）；`edits` 全部完整时的冗余外层键照常放行，避免误伤。
2. **`apps/server/agent/tools/file_ops/edit.py`（孤立 `$text` 防重复与定位增强）**：
   - 识别同级孤立 `{"$text": "..."}` 元素（`_is_orphan_dollar_text_edit`），绝不静默折入前一条 `text`（防止把重复的 `anchor` 写入正文），直接返回带 `$text` 诊断的 `EDIT_ERROR_INVALID_EDIT`。
   - 全部 4 处 `suggest_similar_lines` 调用在 `len(content) > 10_000` 时启用 `include_locations=True`，为超长文件候选附带 `[P{idx} · start_char={offset}]`；默认 `include_locations=False` 保持常规文件输出向后兼容。
   - 为单处近似/段落兜底的 `occurrence out of range (1..1)` 补全「请去掉 occurrence 或改为 occurrence=1」的恢复提示。
3. **`apps/server/agent/tools/file_ops/text_matching.py`（禁用 `autojunk` 与多策略候选检索）**：
   - 在 `_block_similarity`、`_full_approximate_scan`、`_seeded_approximate_scan` 全部显式传入 `autojunk=False`，保持 `real_quick_ratio()` / `quick_ratio()` 剪枝与 1.0s 截止时间。
   - 升级 `suggest_similar_lines`（纯只读提示，永不自动套用）：
     - 保留单段相似度匹配（加 `quick_ratio` 剪枝提速）；
     - 仅在「模式串（≥6 归一化字）被更长段落包含」的单方向上提取以命中处为中心的 160 字窗口（绝不反向抬高「短标题被长锚点包含」，守住 BUG-21）；
     - 对多行 `pattern` 额外比对首尾非空行及相邻 2–4 段窗口；
     - 在常规候选不足时，用轻量零依赖 1-to-1 繁→简对照表（仅用于只读候选打分）兜底繁简字漂移。

## Alternatives considered

1. **将同级孤立 `{"$text": "..."}` 自动折叠为前一条 `insert_after` 的 `text`**：最强理由是可直接吞掉这类 XML 桥接异常。被否：线上真实样本（2026-12-05 06:21Z）核验显示 `edits[4]["$text"] == edits[3]["anchor"]`，自动折叠会直接把原段重复插进作者正文造成静默损坏；明确报错要求重发是唯一安全选择。
2. **在 `find_approximate_match` 写入匹配层直接引入繁简折叠**：最强理由是可以直接免去繁简漂移的重试轮次。被否：作者可能有意要求把繁体字改成简体字或保留繁体原稿，写入层做繁简折叠存在误匹配与语义边界风险；放在只读 `suggest_similar_lines` 中既能让模型一眼复制原文单次重试成功，又零误写风险。
3. **仅靠系统提示词约束模型不要写错 `edit_file` 参数结构**：最强理由是零代码改动。被否：外层 `text`/`new` 错位多源于模型长输出截断/桥接编码习惯，且系统提示词改动会影响跨轮前缀缓存；无歧义单目标折叠 + 歧义显式诊断直接消除失败且不破坏缓存。

## Consequences

- **收益**：消除单目标外层 `text`/`new` 错位报错，给多目标外层 `item` 与孤立 `$text` 错位提供直接可修正的中文反馈；修复 ≥200 字符外文/高频字文本近似匹配被打崩的隐蔽缺陷；显著降低多段落、超长大纲短锚点与繁简漂移场景下的空候选 `[]` 盲区，并在 >10k 字文件中直接给出 `[Pxx · start_char=N]` 跳转坐标。
- **成本与注意**：为防止 `autojunk=False` 在超长拉丁字母文本上引发二次方耗时退化，`suggest_similar_lines` 增设 250ms 墙钟上限与 320 字符归一化比较上限并复用 `SequenceMatcher`，`find_unique_line_span` 增设 `min_score - min_gap` 上界剪枝与 350ms 墙钟上限；`_PARAGRAPH_MARKER_PREFIX_RE` / `_PARAGRAPH_STATS_MARKER_LINE_RE` 同步兼容 `[Pxx · start_char=N] ` 视图前缀剥离以防模型复制定位标记进正文；`_TRAD_TO_SIMP_TOKENS` 覆盖高频繁简字，仅作只读候选打分兜底，不承诺覆盖生僻异体字。
