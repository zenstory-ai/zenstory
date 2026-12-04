"""单循环 agent 的文字在发给作者之前的整理（AgentTextShaper）。

作者写中文时，紧接工具调用的英文过程说明不发；作者写非中文时，紧接工具调用的短中文过程说明不发；
同一个 agent 隔着工具调用的两段文字之间补空行。
"""

from __future__ import annotations

import re

# 整章替换 / 截断补全的改写最终没有落库时给作者的固定说明（StreamAdapter 拒绝截断覆盖、
# loop 引擎放弃整章替换时共用一份）。
REWRITE_NOT_SAVED_NOTICE = "本次改写未保存，原文保持不变。"
REWRITE_NOT_SAVED_NOTICE_EN = "This rewrite was not saved. The original text is unchanged."


def rewrite_not_saved_notice(english: bool) -> str:
    return REWRITE_NOT_SAVED_NOTICE_EN if english else REWRITE_NOT_SAVED_NOTICE


def self_check_saved_fallback_text(
    english: bool,
    titles: list[str],
    *,
    mutated: bool = False,
) -> str:
    """Deterministic fallback reply when self_check emitted an unclaimed <file> block and no other chat text."""
    cleaned = list(dict.fromkeys(t.strip() for t in titles if isinstance(t, str) and t.strip()))
    if english:
        if cleaned:
            named = ", ".join(f'"{t}"' for t in cleaned[:6])
            if len(cleaned) > 6:
                named += f" and {len(cleaned) - 6} more"
            return (
                f"{named} saved."
                if mutated
                else f"{named} saved; no further changes were made during the self-check."
            )
        return (
            "The written body is saved."
            if mutated
            else "The written body is saved; no further changes were made during the self-check."
        )
    if cleaned:
        named = "、".join(f"《{t}》" for t in cleaned[:6])
        if len(cleaned) > 6:
            named += f"等 {len(cleaned)} 份文件"
        return (
            f"{named}正文已保存。"
            if mutated
            else f"{named}正文已保存，本次自查未对正文作修改。"
        )
    return "正文已保存。" if mutated else "正文已保存，本次自查未对正文作修改。"


# 新正文写到单次回复的输出上限、在中途被截断（runner 的 output_capped）时给作者的固定说明：
# 截断处之前的正文已保存，不说这一章写完了。
BODY_CUT_AT_OUTPUT_CAP_NOTICE = "{titles}写到了单次回复的输出上限，正文已保存到中断处。"
BODY_CUT_AT_OUTPUT_CAP_NOTICE_EN = "{titles} reached the single-reply output limit; the text up to that point is saved."


def body_cut_at_output_cap_notice(english: bool, titles: str) -> str:
    return (BODY_CUT_AT_OUTPUT_CAP_NOTICE_EN if english else BODY_CUT_AT_OUTPUT_CAP_NOTICE).format(titles=titles)


_CJK = r"㐀-鿿豈-﫿"


# ------------------------------------------------------------------ 流式正文

# 作者写中文时，调用工具前那句以英文为主的过程说明（「Now create the 分集大纲 file.」）
# 不发给作者。只看「紧接着就调用工具」的那一小段：最后的总结、写进文件的正文都不过滤。
_CJK_CHAR_RE = re.compile(rf"[{_CJK}]")
_KANA_CHAR_RE = re.compile(r"[\u3040-\u30ff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
# 这么长还没定下来就照常发出去（不再等），过程说明通常就一句话。
NARRATION_BUFFER_MAX_CHARS = 120
# 汉字已经占多数、且有这么多个时，这段肯定不是英文过程句，立刻发出去。
_CJK_FLUSH_MIN_CHARS = 4
# 非汉字字母已经占多数、且有这么多个时，这段肯定不是中文过程句，立刻发出去。
_NON_CJK_ALPHA_FLUSH_MIN_CHARS = 4


def _count_non_cjk_alpha(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha() and not _CJK_CHAR_RE.match(ch))


def is_english_process_narration(text: str) -> bool:
    """一小段以英文为主的说明：以英文开头，英文字母至少是汉字的两倍。"""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > NARRATION_BUFFER_MAX_CHARS:
        return False
    if not _ASCII_LETTER_RE.match(stripped):
        return False
    letters = len(_ASCII_LETTER_RE.findall(stripped))
    cjk = len(_CJK_CHAR_RE.findall(stripped))
    return letters >= 4 and letters >= 2 * cjk


def is_cjk_process_narration(text: str) -> bool:
    """一小段以中文汉字为主的过程旁白：≤120 字、不含 `<` 与日语假名、以汉字开头且汉字数不少于非汉字字母数。

    纯展示层有界语法判定（镜像 ``is_english_process_narration``），仅在非中文会话、作者消息不含汉字且
    紧接工具调用前生效，绝不触碰正文、`<file>` 块、日语文本或最终总结回复。
    """
    stripped = (text or "").strip()
    if not stripped or len(stripped) > NARRATION_BUFFER_MAX_CHARS or "<" in stripped:
        return False
    if _KANA_CHAR_RE.search(stripped):
        return False
    if not _CJK_CHAR_RE.match(stripped):
        return False
    cjk = len(_CJK_CHAR_RE.findall(stripped))
    non_cjk_alpha = _count_non_cjk_alpha(stripped)
    return cjk >= 2 and cjk >= non_cjk_alpha


def text_contains_cjk(text: object) -> bool:
    return isinstance(text, str) and bool(_CJK_CHAR_RE.search(text))


_FILE_TAG_PREFIXES: tuple[str, ...] = ("<file", "]<\x5dminimax")


def _is_file_tag_chunk(text: str) -> bool:
    """片段是否以 ``<file>``（或其流式首片段如 ``<`` / ``<fi`` / MiniMax 分隔符）开头。

    用于避免在续跑首段或工具后紧接的 ``<file>`` 正文前补空行；同时不对普通以 ``<`` 开头的
    剧本/正文（如 ``<第一幕>``）误跳分隔。
    """
    stripped = text.lstrip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in _FILE_TAG_PREFIXES):
        return True
    # 流式拆包场景："<file>" 的前 1-4 个字符（"<" / "<f" / "<fi" / "<fil"）
    return any(prefix.startswith(lowered) for prefix in _FILE_TAG_PREFIXES)


class AgentTextShaper:
    """一个 agent run 的 TEXT 流在发给作者之前的整理。

    - 和前一个角色的文字隔开：之前的文字没有以空行结束时，本 agent 的第一段文字前补空行
      （审计 P3-16：规划师的「…外形标签定死」和内容创作者的「我先确认三个剧本文件的当前
      内容。」粘成了一句）。
    - 同一个 agent 隔着工具调用的两段文字也隔开（I03：U094 一连五句「正在…」在保存的回复里
      首尾相连）。直播时工具卡片把它们分开，但存进历史、复制出去的是拼起来的一整段。以 ``<file``
      开头的一段（``<file>`` 正文）不补。
    - drop_english_narration（作者写中文时开启）：每段文字先攒着，看出是中文就立刻发；
      以英文为主、并且紧接着就调用工具的一小段（过程说明）丢掉；超过
      NARRATION_BUFFER_MAX_CHARS、或出现 ``<``（``<file>`` 正文）时照常发出。
    """

    def __init__(
        self,
        *,
        previous_text: str,
        drop_english_narration: bool,
        drop_cjk_narration: bool = False,
    ) -> None:
        self._previous_text = previous_text or ""
        self._drop_english_narration = drop_english_narration
        self._drop_cjk_narration = drop_cjk_narration and not drop_english_narration
        self._started = False
        self._buffer = ""
        self._passthrough = not (self._drop_english_narration or self._drop_cjk_narration)
        # 已发出文字的结尾（判断要不要补空行）与「上一段之后调用过工具」。
        self._tail = self._previous_text[-2:]
        self._after_tool_call = False

    @staticmethod
    def _separated(previous_tail: str, text: str) -> str:
        if previous_tail.strip() and not previous_tail.endswith("\n\n") and not text.startswith("\n\n"):
            separator = "\n" if previous_tail.endswith("\n") or text.startswith("\n") else "\n\n"
            return separator + text
        return text

    def _emit(self, text: str) -> str:
        if not text:
            return ""
        if not self._started:
            self._started = True
            if self._previous_text.strip() and not _is_file_tag_chunk(text):
                text = self._separated(self._tail, text)
        elif self._after_tool_call and not _is_file_tag_chunk(text):
            text = self._separated(self._tail, text)
        self._after_tool_call = False
        self._tail = (self._tail + text)[-2:]
        return text

    def feed(self, text: str) -> str:
        """收到一段 TEXT，返回现在该发出去的文字（可能为空）。"""
        if not text:
            return ""
        if self._passthrough:
            return self._emit(text)
        self._buffer += text
        stripped = self._buffer.lstrip()
        if not stripped:
            return ""
        cjk = len(_CJK_CHAR_RE.findall(self._buffer))
        if self._drop_english_narration:
            letters = len(_ASCII_LETTER_RE.findall(self._buffer))
            should_flush = (
                not _ASCII_LETTER_RE.match(stripped)
                or (cjk >= _CJK_FLUSH_MIN_CHARS and cjk * 2 > letters)
                or "<" in self._buffer
                or len(self._buffer) > NARRATION_BUFFER_MAX_CHARS
            )
        else:
            non_cjk_alpha = _count_non_cjk_alpha(self._buffer)
            should_flush = (
                not _CJK_CHAR_RE.match(stripped)
                or bool(_KANA_CHAR_RE.search(self._buffer))
                or (non_cjk_alpha >= _NON_CJK_ALPHA_FLUSH_MIN_CHARS and non_cjk_alpha > cjk)
                or "<" in self._buffer
                or len(self._buffer) > NARRATION_BUFFER_MAX_CHARS
            )
        if should_flush:
            self._passthrough = True
            buffered, self._buffer = self._buffer, ""
            return self._emit(buffered)
        return ""

    def end_segment(self, *, before_tool_call: bool) -> str:
        """一段文字结束（遇到非文字事件，或 run 结束），返回还没发出去的文字。

        before_tool_call=True 且攒着的是对应异语过程句时丢掉。之后的下一段重新判断。
        """
        buffered, self._buffer = self._buffer, ""
        self._passthrough = not (self._drop_english_narration or self._drop_cjk_narration)
        drop_buffered = bool(
            before_tool_call
            and buffered
            and (
                (self._drop_english_narration and is_english_process_narration(buffered))
                or (self._drop_cjk_narration and is_cjk_process_narration(buffered))
            )
        )
        emitted = "" if not buffered or drop_buffered else self._emit(buffered)
        if before_tool_call:
            self._after_tool_call = True
        return emitted
