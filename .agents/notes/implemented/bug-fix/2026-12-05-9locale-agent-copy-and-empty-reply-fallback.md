# 9 语后端确定性提示词与保存后空白回复气泡兜底

## Problem

线上巡检发现两类面向作者的交互缺陷：

1. **后端直出确定性文案仍按中/英二分（如 2026-12-05 15:22Z 越南语会话 `s=0559c79f`）**：`zh` 走中文，其余 8 语（包括 `zh-TW`、`id`、`pt`、`es`、`ja`、`ko`、`vi`）在软着陆收尾、协作上限、输出截断提示、整章替换未保存提示、项目记忆超长软停、历史压缩与流内状态标签（准备上下文/思考中/准备工具参数）、持久化思考截断标记、未命名文件占位及默认会话标题处一律退回英文。
2. **写文件成功后空白助手回复气泡（如 2026-12-05 14:25Z `s=e6e31230`）**：正文已落库保存，但模型最后总结文字因泄漏 `<tool_call>` 被协议过滤器剥空，或本轮未输出任何对话正文时，流以空 `assistant_response` 结束，作者只看到工具卡下方出现空白气泡。

## Decision

1. **统一收口 9 语后端确定性文案**：在 `apps/server/agent/core/author_facing_text.py` 引入 `resolve_copy_language()`（兼容既有 `bool` 入参并按 `core.i18n.canonical_language` 归一化到全部 9 语：`zh`/`zh-TW`/`en`/`id`/`pt`/`es`/`ja`/`ko`/`vi`）与 `format_localized_titles()`，集中维护全部面向作者的确定性模板与流内状态标签；并在 `run_support.py`、`engine.py`、`stream_adapter.py`、`runner.py`、`empty_files.py`、`message_manager.py`、`service.py` 透传完整 `language`（同时保留所有旧导出常量与 `bool` 调用兼容性）。
2. **仅基于结构化写入回执的空气泡兜底**：在 `AgentService.process_stream` 收尾处，当本轮正常结束（无错误、无取消/停止、无状态卡、无待写空文件、无未保存整章替换）且 `assistant_response.strip()` 为空时，通过 `_collect_saved_write_summary()` 严格核验结构化落库证据（已确认的整型字数保存回执、`mutation_applied != False`、`body_saved != False`、`all_failed != True`、`update_project` 实际改了字段、`batch_replace_files` 非 `dry_run` 且有改动文件，且不把 `delete_file` 标题拼进「已保存」书名），确认存在有效写入后才按用户语言发出 `content_start` → `content` → `content_end` 确定性回执并写入聊天历史；同时以 `wire_prefix_skip_reason="empty_reply_fallback"` 跳过并失效本轮 `wire_prefix_cache`，避免下一轮复用不含该回执的旧线缆前缀。

## Alternatives considered

1. **把所有后端确定性句全部改为前端 i18n 事件码**：前端可复用既有字典、减少后端字符串表；但需要同步改动 SSE 协议、聊天历史落库结构与旧会话回放，涉及前后端联合发版，且历史回放里的 `assistant.content` 仍需完整自然语言正文。因此对本轮纯文本气泡与状态标签采用后端 9 语查表，范围小、零协议破坏。
2. **对任意空白回复都兜底一条固定文案（不区分是否写入）**：实现最简单；但会在只读工具异常静默、无改动 `update_project` 或失败流式保存时向作者伪造「已保存」结论，违背以真实落库证据为准的原则，故拒绝。没有确认写入的空回复后来另有一句不提保存的说明，见 [2026-12-28 一轮怎样结束](2026-12-28-agent-round-endings.md)。

## Consequences

- **收益**：全部 9 种支持语言的用户在软着陆、截断、超限、压缩与工具准备阶段均看到母语提示；写稿/改稿成功后即使模型尾部总结被剥离，作者也会收到准确的母语保存回执而非空白气泡。
- **代价**：新增或调整用户可见的确定性后端文案时，需在 `author_facing_text.py` / `run_support.py` 同步维护 9 语条目（已由参数化单测锁定 9 语全覆盖与非 CJK 零汉字泄漏）。
