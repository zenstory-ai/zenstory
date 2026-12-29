"""Small replay hints derived from persisted assistant stop metadata.

These hints state facts the server knows about a finished round. They are replayed as system
notes (``system_note_item``), never as assistant messages: a model that sees them as its own
earlier words repeats them to the author in rounds where they are not true.
"""

from typing import Any

# 单轮续跑说明与历史里的系统记录共用的协议前缀（compaction 按它把这些项排除在作者轮次之外）。
SYSTEM_NOTE_PREFIX = "[系统提醒]"
SYSTEM_NOTE_PREFIX_EN = "[System note]"
_RECORD_SUFFIX = "这是系统对上一轮的记录，不是作者的新消息，也不用在回复里复述。"
_RECORD_SUFFIX_EN = (
    "This is a system record of the previous round, not a new author message; do not repeat it in a reply."
)

# 写到一半停下时，历史正好结束在写文件工具的结果上，后面没有模型自己的话。没有这一句，模型会接着直接写正文
# （写入目标早已关闭，正文只会出现在对话里），或把写到一半的一章从头重写。不说「已保存」，也不说「往后补」：
# 整章替换写到一半停下时，文件里还是完整的原文。
_RESUME_HINT = "上一轮的写入已经结束。如果有写到一半的文件，要接着写就先读这个文件，以实际保存的内容为准，再决定从哪里接着写。"
_RESUME_HINT_EN = (
    "Writing from that round is closed. If a file was left half-written, read it first, go by what was actually "
    "saved, and then decide where to pick up. "
)

OUTPUT_TRUNCATED_REASON = "output_truncated"
OUTPUT_TRUNCATED_HISTORY = (
    f"{SYSTEM_NOTE_PREFIX} [output_truncated] 上一步在思考阶段达到输出上限，未交付该步骤的正文或工具操作。{_RECORD_SUFFIX}"
)
OUTPUT_TRUNCATED_HISTORY_EN = (
    f"{SYSTEM_NOTE_PREFIX_EN} [output_truncated] The previous step hit the output limit during thinking without "
    f"delivering body text or tool actions. {_RECORD_SUFFIX_EN}"
)
# 中途停下的一轮（落库的 stop_reason）：回放时补一条，模型知道「继续」要接着什么做。
INTERRUPTED_ROUND_NOTES = {
    reason: f"{SYSTEM_NOTE_PREFIX} 上一轮没有做完：{cause}。{_RESUME_HINT}{_RECORD_SUFFIX}"
    for reason, cause in {
        "user_stopped": "作者停止了生成",
        "client_disconnected": "连接中断了",
        "cancelled": "连接中断了",
        "max_turns_exceeded": "工具调用轮数到了上限",
        "model_call_budget_exhausted": "模型调用次数到了上限",
    }.items()
} | {
    # 到时间停下的一轮可能已经做完，也可能没有，服务端分不清：只说停在哪里、以什么为准。
    "run_deadline_exceeded": (
        f"{SYSTEM_NOTE_PREFIX} 上一轮到时间后停下。有没有剩下的，以上一轮的回复和文件实际内容为准。"
        f"{_RESUME_HINT}{_RECORD_SUFFIX}"
    )
}
INTERRUPTED_ROUND_NOTES_EN = {
    reason: f"{SYSTEM_NOTE_PREFIX_EN} The previous round ended early: {cause}. {_RESUME_HINT_EN}{_RECORD_SUFFIX_EN}"
    for reason, cause in {
        "user_stopped": "the author stopped generation",
        "client_disconnected": "the connection dropped",
        "cancelled": "the connection dropped",
        "max_turns_exceeded": "the tool-call turn limit was reached",
        "model_call_budget_exhausted": "the model-call limit was reached",
    }.items()
} | {
    "run_deadline_exceeded": (
        f"{SYSTEM_NOTE_PREFIX_EN} The previous round stopped when its time was up. Whether anything is left is shown "
        f"by that round's reply and the actual file contents. {_RESUME_HINT_EN}{_RECORD_SUFFIX_EN}"
    )
}
# 写后自查在工具调用之后被截停、这一轮仍按正常完成收尾：实时历史用它收口，不说这一轮没做完。
SELF_CHECK_STOPPED_NOTE = f"{SYSTEM_NOTE_PREFIX} 上一轮的写后自查提前结束，已经保存的正文照常有效。{_RECORD_SUFFIX}"
SELF_CHECK_STOPPED_NOTE_EN = (
    f"{SYSTEM_NOTE_PREFIX_EN} The post-save self-check of the previous round stopped early; the text already saved "
    f"still stands. {_RECORD_SUFFIX_EN}"
)
_INTERRUPTED_ROUND_NOTE_TEXTS = frozenset(
    {*INTERRUPTED_ROUND_NOTES.values(), *INTERRUPTED_ROUND_NOTES_EN.values()}
)
_CLOSING_NOTE_TEXTS = _INTERRUPTED_ROUND_NOTE_TEXTS | {SELF_CHECK_STOPPED_NOTE, SELF_CHECK_STOPPED_NOTE_EN}
OUTPUT_TRUNCATED_RESUME = (
    "上一步在思考阶段达到输出上限，作者没有收到该步骤的交付。"
    "这次请简短思考，直接调用工具或开始写；任务较大时先完成授权范围内的第一部分，"
    "说明已经交付和剩余的部分，不承诺本轮一定全部完成。"
)
OUTPUT_TRUNCATED_RESUME_EN = (
    "The previous step hit the output limit during thinking, so the author received no delivery for that step. "
    "Keep thinking brief this time and immediately call tools or begin writing; if the task is large, "
    "complete the first authorized part cleanly, report what was delivered and what remains, and do not promise to finish everything in one turn."
)


def system_note_item(text: str) -> dict[str, Any]:
    """A server-stated fact as a wire item; the prefix in ``text`` keeps it apart from author messages."""
    return {"role": "user", "content": text}


def status_record_item(summary: str, *, english: bool = False) -> dict[str, Any]:
    """The replayed summary of a round's status cards."""
    header = (
        f"{SYSTEM_NOTE_PREFIX_EN} {_RECORD_SUFFIX_EN}" if english else f"{SYSTEM_NOTE_PREFIX} {_RECORD_SUFFIX}"
    )
    return system_note_item(f"{header}\n{summary}")


def is_interrupted_round_note(item: Any) -> bool:
    """Whether ``item`` is exactly one of the interrupted-round notes above."""
    return _is_exact_note(item, _INTERRUPTED_ROUND_NOTE_TEXTS)


def is_closing_note(item: Any) -> bool:
    """Whether ``item`` is exactly a system note that may close a round's live transcript."""
    return _is_exact_note(item, _CLOSING_NOTE_TEXTS)


def _is_exact_note(item: Any, texts: frozenset[str]) -> bool:
    return (
        isinstance(item, dict)
        and item.get("role") == "user"
        and item.get("type") in (None, "message")
        and isinstance(content := item.get("content"), str)
        and content in texts
    )
