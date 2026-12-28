"""
Stream processor for file content streaming.

Handles the state machine for streaming file content from LLM output
to the database. Manages <file> and </file> marker parsing and
buffer size limits.

State transitions:
    IDLE -> WAITING_START (when pending_file_write is set)
    WAITING_START -> WRITING (when <file> marker is found)
    WRITING -> IDLE (when </file> marker is found, buffer limit exceeded, or stream ends)
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from agent.core.protocol_filter import (
    MINIMAX_DELIM,
    MiniMaxLeakFilter,
    strip_minimax_tool_leaks,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


# Upper bound on the length of a (whitespace/case) marker variant, e.g.
# "<  /  file  >". We retain this many trailing chars as "possibly part of an
# end marker" so a variant split across stream chunks is never flushed as file
# content before it can be reassembled and matched.
MAX_MARKER_LEN = 32

# MiniMax M3.1 偶发将内部特殊分隔符 ``]<]minimax[>[`` 原样吐出，且常吞掉紧随其后的 ``<``
# （如 ``]<]minimax[>[file>``、``]<]minimax[>[/file>``、``]<]minimax[>[<tool_call>``）。
_MINIMAX_DELIM = MINIMAX_DELIM
_TAG_OPEN_PREFIX = r"(?:\]<\]minimax\[>\[\s*<?|<\s*)"

# 容错正则表达式 - 匹配各种 <file> 变体（避免误匹配 <filex>/<filename>）
FILE_START_PATTERN = re.compile(
    rf"{_TAG_OPEN_PREFIX}[Ff][Ii][Ll][Ee]\b(?:\s+[^>]*)?>",
    re.IGNORECASE,
)
FILE_END_PATTERN = re.compile(
    rf"{_TAG_OPEN_PREFIX}/\s*[Ff][Ii][Ll][Ee]\b\s*>",
    re.IGNORECASE,
)

# 边界情况：内容中合法包含 <file> 文本的模式
ESCAPED_FILE_PATTERNS = [
    rf"`{_TAG_OPEN_PREFIX}/?\s*[Ff][Ii][Ll][Ee]\b[^>]*>`",  # 行内代码
    rf"```[\s\S]*?{_TAG_OPEN_PREFIX}/?\s*[Ff][Ii][Ll][Ee]\b[^>]*>[\s\S]*?```",  # 代码块
    r"&lt;file&gt;",       # HTML 转义
]

# 代码块围栏定界符（与 ESCAPED_FILE_PATTERNS 中代码块模式的定界一致）
FENCE = "```"
TILDE_FENCE = "~~~"

# 标记判定结果：真实标记 / 代码上下文中的字面量 / 需要更多 chunk 才能判定
_MARKER_REAL = "real"
_MARKER_PROTECTED = "protected"
_MARKER_AMBIGUOUS = "ambiguous"


# 正文末尾的协议残留：整段只由多写的 <file>、或带 MiniMax 分隔符的参数结束标签（后面可再跟别的结束标签）
# 组成，直到真正的 </file> 或流结束。不带分隔符的 </text> 等可能是作者写的，不算。
_DELIM_PATTERN = re.compile(re.escape(_MINIMAX_DELIM), re.IGNORECASE)
_CLOSE_NAME = r"/\s*(?!file\s*>)[a-z_][a-z0-9_-]*\s*>"
_LEAKED_CLOSE_RUN = re.compile(
    rf"{re.escape(_MINIMAX_DELIM)}\s*<?\s*{_CLOSE_NAME}(?:\s*{_TAG_OPEN_PREFIX}{_CLOSE_NAME})*\s*",
    re.IGNORECASE,
)
_EXTRA_START_RUN = re.compile(rf"(?:{FILE_START_PATTERN.pattern}\s*)+", re.IGNORECASE)
# 还没写完的一个结束标签（分隔符本身也可能只到一半）
_PARTIAL_CLOSE = re.compile(
    "|".join(re.escape(_MINIMAX_DELIM[:n]) for n in range(1, len(_MINIMAX_DELIM)))
    + rf"|(?:{re.escape(_MINIMAX_DELIM)}\s*<?|<)\s*(?:/\s*(?:[a-z_][a-z0-9_-]*\s*)?)?",
    re.IGNORECASE,
)
_RESIDUE_PENDING = -1
# 残留的长度上限：等待判定期间扣在缓冲里的文字不会超过它（加一个标记的长度）。
_RESIDUE_MAX_LEN = 256


def _classify_marker(
    buffer: str,
    match: "re.Match[str]",
    prev_char: str,
    fence_open: bool,
    at_eof: bool,
    is_end_marker: bool = False,
) -> str:
    """判定 buffer 中一个 <file>/</file> 命中是真实标记还是代码上下文中的字面量。

    与 ESCAPED_FILE_PATTERNS 共用同一套语义：紧邻反引号的行内代码、闭合 ```
    围栏内的命中都是字面量。流式场景下反引号/围栏可能尚未闭合，此时返回
    ambiguous 表示需等待后续 chunk；at_eof 时不会再有后续内容，按闭合永远
    不会发生处理（即视为真实标记）。

    prev_char / fence_open 提供 buffer 之前已被消费内容的上下文（紧邻的
    前一个字符、``` 围栏的开合奇偶性），使判定不受 flush 边界影响。

    围栏保护必须是**局部**判定：只有"缓冲后面还能看到 ```"是不够的，那个
    ``` 完全可能属于 </file> 之后的聊天叙述（模型举例、给格式模板）。正文里
    ``` 数量为奇数时（写了开围栏忘了闭围栏，或用单个 ``` 作分隔）fence_open
    会恒为真，真实结束标记因此被判成字面量，捕获永不结束，最终把整段叙述当
    正文落库。所以对结束标记额外要求：把当前命中判为字面量之后，围栏闭合处
    之后还必须存在另一个 </file> 候选可以充当真正的结束标记；否则宁可按真实
    标记处理（is_end_marker=True 分支）。开始标记不受此约束——WAITING_START
    在流结束时另有 at_eof 兜底复扫（见 _search_start_marker），保守判定不会
    造成正文丢失。
    """
    start, end = match.start(), match.end()
    if fence_open:
        fence_close = buffer.find(FENCE, end)
        if fence_close < 0:
            # 围栏尚未闭合，后续 chunk 仍可能补上
            return _MARKER_REAL if at_eof else _MARKER_AMBIGUOUS
        if not is_end_marker:
            return _MARKER_PROTECTED
        if FILE_END_PATTERN.search(buffer, fence_close + len(FENCE)) is not None:
            # 围栏闭合之后还有别的结束标记候选：当前命中确实被围栏包住
            return _MARKER_PROTECTED
        # 之后再无候选：判为字面量将导致文件捕获永不结束
        return _MARKER_REAL if at_eof else _MARKER_AMBIGUOUS
    before = buffer[start - 1] if start > 0 else prev_char
    if before == "`":
        if end < len(buffer):
            return _MARKER_PROTECTED if buffer[end] == "`" else _MARKER_REAL
        return _MARKER_REAL if at_eof else _MARKER_AMBIGUOUS
    return _MARKER_REAL

# Buffer size limit (1MB)
BUFFER_MAX_SIZE = 1024 * 1024

# 正文以真实 </file> 收尾后，模型偶尔在同一回复里再补一对空的 <file></file>
# （仅空白隔开）。处理器此时已回到 IDLE，这对标签会原样进对话气泡。只在
# "刚收尾、尚未出现任何非空白文字"的窗口里识别并丢弃这一对；窗口内一旦出现
# 别的文字（叙述、反引号、围栏、非空块）就立即关闭，原样输出。
_EMPTY_FILE_PAIR_COMPACT = "<file></file>"
_EMPTY_FILE_PAIR_PATTERN = re.compile(
    rf"{_TAG_OPEN_PREFIX}file\s*>\s*{_TAG_OPEN_PREFIX}/\s*file\s*>",
    re.IGNORECASE,
)

# IDLE 下（没有进行中的捕获）独占一行的 <file> / </file>：协议标记，不是对话。
# 生产 10-10 U082：rework 前的总结末尾单独一行「</file>」进了作者看到的回复。
# 只认整行就是一个标签（允许首尾空白和标签内空白）；行内提到的标签、反引号
# 包着的、``` 围栏里的都原样保留。
_LONE_FILE_TAG_LINE_PATTERN = re.compile(rf"[ \t]*{_TAG_OPEN_PREFIX}/?\s*file\s*>[ \t]*\r?", re.IGNORECASE)
_LONE_FILE_TAG_PREFIXES: tuple[str, ...] = (
    "<file>",
    "</file>",
    "]<\x5dminimax[>[file>",
    "]<\x5dminimax[>[<file>",
    "]<\x5dminimax[>[/file>",
    "]<\x5dminimax[>[</file>",
)
_LONE_FILE_START_LINE_PATTERN = re.compile(rf"[ \t]*{_TAG_OPEN_PREFIX}file\s*>[ \t]*\r?", re.IGNORECASE)

# 没有待写文件时，模型有时在同一条回复里先写正文、再调用 create_file 建这个文件
# （生产 10-26：备用模型连写十五章，正文全部晚一章落库）。开启 prebody_capture 的
# 处理器把这种独占一行的 <file> 开头的块按这个占位 id 捕获，交给调用方决定：
# 同一回复里的 create_file 确认正文属于它时落进那个文件，否则照旧作为对话放出。
PREBODY_FILE_ID = "reply-prebody"

# 模型陷入循环、把一大段原样一遍遍重写（生产 10-26：一段约五千字的正文连续重复九遍，
# 直到单轮时限才停；生产 11-18：``dl/`` 短词或 18 字短句重复上千遍；生产 11-27：``\n\n　　——``
# 破折号行连续重复 11,559 段写爆 7.6 万字）：
# 1) 末尾连续出现 ≥20 行相同的非空白纯标点/分隔符行即判为循环并回退到循环之前；
# 2) 最近 REPEAT_WINDOW_CHARS 个字符按同一间隔连续出现第三遍，且包含足够多的非空白字符（排除纯空白），
#    同样判为循环。
REPEAT_WINDOW_CHARS = 800
_REPEAT_MIN_ALNUM_CHARS = 64
_REPEAT_SYMBOL_MIN_LINES = 20

# 悬置（ambiguous）标记候选的等待上限：一个 </file> 候选因反引号/围栏未闭合被
# 挂起后，若其后又累积了这么多字符仍无法判定，就按真实结束标记处理。没有这个
# 上限时，一个永远等不到闭合围栏的候选会把其后的全部叙述扣在缓冲里，直到流
# 结束才一次性落库。
AMBIGUOUS_MARKER_MAX_PENDING = 4096

# Turn-control / workflow markers that belong to the model's chat narration and
# must never be persisted as file content. If an unterminated <file> body carries
# one of these, it means chat text (handoff summaries, a trailing [TASK_COMPLETE],
# cross-agent narration) leaked into the file-write state instead of real prose.
CONTROL_MARKERS: tuple[str, ...] = (
    "[task_complete]",
    "[workflow_stopped]",
    "[clarification_needed]",
)


def _contains_control_marker(text: str) -> bool:
    """True when text carries a turn-control marker (i.e. chat narration, not prose)."""
    lowered = text.lower()
    return any(marker in lowered for marker in CONTROL_MARKERS)


def normalize_file_markers(content: str) -> str:
    """
    将各种 <file> 变体标准化为正确格式。

    处理的变体：
    - <File>, <FILE> -> <file>
    - < file >, <  file  > -> <file>
    - <file name="xxx"> -> <file>
    - </File>, </FILE> -> </file>

    边界情况处理：
    - 代码块中的 <file> 不处理
    - 行内代码中的 `<file>` 不处理
    """
    original = content

    # 先在原始字符串上记录受保护区间，再只归一化区间之间的文本。不能把受保护
    # 内容换成可预测的文本哨兵：作者正文里可能本来就含有同名字符串，后续全局
    # replace 会把那段正文错误替换成代码内容。
    spans = sorted(
        (match.start(), match.end())
        for pattern in ESCAPED_FILE_PATTERNS
        for match in re.finditer(pattern, original)
    )
    protected: list[tuple[int, int]] = []
    for start, end in spans:
        if protected and start <= protected[-1][1]:
            protected[-1] = (protected[-1][0], max(protected[-1][1], end))
        else:
            protected.append((start, end))

    def normalize_unprotected(text: str) -> str:
        text = FILE_START_PATTERN.sub("<file>", text)
        return FILE_END_PATTERN.sub("</file>", text)

    parts: list[str] = []
    cursor = 0
    for start, end in protected:
        parts.append(normalize_unprotected(original[cursor:start]))
        parts.append(original[start:end])
        cursor = end
    parts.append(normalize_unprotected(original[cursor:]))
    content = "".join(parts)

    if content != original:
        log_with_context(
            logger,
            30,  # WARNING
            "Normalized non-standard file markers",
            stage="file_marker_normalization",
        )

    return content


class StreamState(StrEnum):
    """State of the stream processor."""

    IDLE = "idle"
    WAITING_START = "waiting_start"
    WRITING = "writing"
    # After a >1MB file body was force-completed we keep consuming (and
    # discarding) the rest of the body until </file>, so the overflow tail is
    # NOT rerouted into the chat transcript.
    DRAINING = "draining"


@dataclass
class StreamResult:
    """Result of processing a content chunk."""

    # Content to yield as normal conversation
    conversation_content: str = ""
    # Content to yield after file streaming is complete (preserves ordering)
    conversation_content_after_file: str = ""
    # Content to yield as file content
    file_content: str = ""
    # File ID for file content events
    file_id: str = ""
    # Whether file writing is complete
    file_complete: bool = False
    # Content length for history summary
    content_length: int = 0
    # Whether buffer limit was exceeded
    buffer_exceeded: bool = False
    # Final accumulated content (only set when file_complete=True)
    final_content: str = ""
    # 该次完成是否来自"流结束时没等到 </file> 的自动补全"。正文很可能只写了
    # 一半（模型漏写结尾标记是本项目公认的高频故障），调用方据此决定要不要
    # 用它整体覆盖一个原本已有正文的文件（见 StreamAdapter._complete_file_write）。
    auto_completed: bool = False
    # WAITING_START 阶段尚未看到 <file>，但开头已完整命中泄漏的工具调用协议头
    # （如 ]<]minimax[>[<tool_call> / <tool_call>）：用于通知上游早停并进入
    # FILE_BODY_RESUME 纠偏，不再静默缓冲整段直到流结束再丢弃。
    leaked_tool_call_detected: bool = False


# WAITING_START 阶段模型开头吐出泄漏 tool_call 协议头被早停时，MESSAGE_END 的 stop_reason。
# 不是致命错误：StreamAdapter 清空 WAITING_START 缓冲并保留待写守卫，loop/engine 经 FILE_BODY_RESUME 立即纠偏。
LEAKED_TOOL_CALL_STOP_REASON = "leaked_tool_call_early_stop"

# 模型把工具调用写成文字时的开头标记（有的模型会多写一个 "<" 或带 MiniMax 分隔符）。只用于识别等正文时悬置的协议残片。
_TOOL_CALL_MARKERS = (
    "<tool_call>",
    "<<tool_call>",
    "]<\x5dminimax[>[<tool_call>",
    "]<\x5dminimax[>[tool_call>",
)
_WAITING_START_TOOL_CALL_PREFIX_RE = re.compile(
    r"^(?:\]<\]minimax\[>\[\s*<?\s*tool_call\b[^>\r\n]*>|<\s*<?\s*tool_call\b[^>\r\n]*>)",
    re.IGNORECASE,
)
_LEAKED_TOOL_CALL_PREFIX_MAX_LEN = 64
_BARE_PROTOCOL_PREFIXES = frozenset({"<", "<<", _MINIMAX_DELIM})


def starts_with_leaked_tool_call_marker(text: str) -> bool:
    """等待 <file> 正文时，text 去掉前导空白后是否以完整的泄漏 tool_call 协议头开头。

    只在尚未打开 <file>、且不在代码围栏/行内代码内时命中：以 ````` 或 ```` ``` ````
    开头的文本不会命中；未闭合前缀（如 ``<tool`` 或裸 ``]<]minimax[>[``）也不会命中，
    避免误伤合法的 ``]<]minimax[>[file>`` 起始标记。
    """
    stripped = text.lstrip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if lowered.startswith(_TOOL_CALL_MARKERS):
        return True
    return _WAITING_START_TOOL_CALL_PREFIX_RE.match(stripped) is not None


def could_be_leaked_tool_call_prefix(text: str) -> bool:
    """text 去掉前导空白后，是否仍可能随着后续 chunk 补全为泄漏 tool_call 协议头。

    供 runner 在流式增量检查时快速剪枝：首字符一旦确定为普通正文、``<file>`` 或反引号，
    本条回复的其余 chunk 不再重复扫描。
    """
    stripped = text.lstrip()
    if not stripped:
        return True
    if len(stripped) > _LEAKED_TOOL_CALL_PREFIX_MAX_LEN:
        return False
    if not stripped.startswith(("<", "]")):
        return False
    return FILE_START_PATTERN.match(stripped) is None


def _starts_with_tool_call_marker(text: str) -> bool:
    return starts_with_leaked_tool_call_marker(text)


def _is_bare_protocol_prefix(text: str) -> bool:
    """Whether a pending file reply ended with only an unfinished protocol prefix."""
    return text.strip() in _BARE_PROTOCOL_PREFIXES


@dataclass
class StreamProcessor:
    """
    State machine for streaming file content.

    Manages the parsing of <file> and </file> markers in LLM output
    and routes content appropriately.
    """

    project_id: str = ""
    user_id: str | None = None

    # Current state
    state: StreamState = StreamState.IDLE

    # File being written
    file_id: str = ""

    # Buffers
    content_buffer: str = ""  # Confirmed file content
    temp_buffer: str = ""  # Buffer for potential partial markers

    # 跨 flush 的标记判定上下文：temp_buffer 之前最后一个已消费字符（判断
    # 行内代码的前置反引号）、已消费内容中 ``` 围栏的开合奇偶性
    prev_char: str = ""
    fence_open: bool = False

    # 刚进入 WRITING、正文还一个字都没收下：<file> 独占一行，紧跟着的那一个换行是标记行的
    # 行尾，不是正文（live run 2 场景 A：每个流式写入的文件都以空行开头）。只去掉这一个。
    at_body_start: bool = False

    # 流结束时去掉过一段协议残留：残留前面的文字可能已经发给编辑器，不能再当成没写完的 </file> 往回截。
    residue_at_end: bool = False

    # 刚以真实 </file> 收尾的窗口（见 _EMPTY_FILE_PAIR_PATTERN）及其中暂扣的
    # "可能是空标签对"的前缀
    after_close: bool = False
    idle_hold: str = ""

    # IDLE 下独占一行的 <file> 开始一段待认领的正文（PREBODY_FILE_ID），而不是丢掉标记、
    # 把正文放进对话。只由 StreamAdapter 和 extract_reply_prebody 开启；reset() 不改它。
    prebody_capture: bool = False

    # IDLE 对话里逐行识别独占一行的 <file> / </file>（见 _LONE_FILE_TAG_LINE_PATTERN）：
    # 当前行到目前为止的文字还可能是这样一个标签时先扣在 idle_line_hold；
    # idle_at_line_start 表示下一个字符位于行首；idle_line_head 记当前行开头的
    # 几个非空白字符（判断这一行是不是 ``` 围栏行）；idle_fence_open 是对话里
    # ``` 围栏的开合状态。
    idle_line_hold: str = ""
    idle_at_line_start: bool = True
    idle_line_head: str = ""
    idle_fence_open: bool = False
    idle_fence_char: str = ""
    on_leak_stripped: Callable[[], None] | None = field(default=None, repr=False)
    _minimax_filter: MiniMaxLeakFilter = field(default_factory=MiniMaxLeakFilter, repr=False)

    def __post_init__(self) -> None:
        if self.on_leak_stripped is not None:
            self._minimax_filter.on_leak_stripped = self.on_leak_stripped

    def reset(self) -> None:
        """Reset processor to idle state."""
        self.state = StreamState.IDLE
        self.file_id = ""
        self.content_buffer = ""
        self.temp_buffer = ""
        self.prev_char = ""
        self.fence_open = False
        self.at_body_start = False
        self.residue_at_end = False
        self.after_close = False
        self.idle_hold = ""
        self._reset_idle_lines()
        self._minimax_filter.reset()

    def _reset_idle_lines(self) -> None:
        self.idle_line_hold = ""
        self.idle_at_line_start = True
        self.idle_line_head = ""
        self.idle_fence_open = False
        self.idle_fence_char = ""

    def _strip_leaks(self, text: str) -> str:
        return strip_minimax_tool_leaks(text, on_leak_stripped=self.on_leak_stripped)

    def start_file_write(self, file_id: str) -> None:
        """
        Start a new file write operation.

        Called when an empty file is created and we expect
        the LLM to output content with <file>...</file> markers.
        """
        self.state = StreamState.WAITING_START
        self.file_id = file_id
        self.content_buffer = ""
        self.temp_buffer = ""
        self.prev_char = ""
        self.fence_open = False
        self.at_body_start = False
        self.residue_at_end = False
        self.after_close = False
        self.idle_hold = ""
        self._reset_idle_lines()
        self._minimax_filter.reset()

        log_with_context(
            logger,
            20,  # INFO
            "Stream processor started file write mode",
            project_id=self.project_id,
            user_id=self.user_id,
            file_id=file_id,
        )

    @property
    def is_active(self) -> bool:
        """Check if processor is actively handling file content.

        真实 </file> 收尾后的窗口也算活跃：适配器在 MESSAGE_END / 出错 / 下一次
        create_file 前 / 流结束时都会据此调用 finalize_on_stream_end，把窗口里
        暂扣的文字交还对话，保证不丢字。
        """
        return (
            self.state != StreamState.IDLE
            or self.after_close
            or bool(self.idle_hold)
            or bool(self.idle_line_hold)
            or self._minimax_filter.has_pending
        )

    def _filter_idle_minimax(
        self,
        text: str,
        *,
        at_eof: bool = False,
        fence_open: bool | None = None,
    ) -> str:
        return self._minimax_filter.feed(
            text,
            fence_open=self.idle_fence_open if fence_open is None else fence_open,
            at_eof=at_eof,
            project_id=self.project_id,
            user_id=self.user_id,
        )

    def process_content(self, content: str) -> StreamResult:
        """
        Process a content chunk from LLM output.

        Returns a StreamResult indicating what to do with the content.
        """
        # 首先标准化 file 标记
        content = normalize_file_markers(content)

        if self.state == StreamState.IDLE:
            # Not in file writing mode - return as conversation
            if self.after_close:
                content = self._filter_after_close(content)
            conversation = self._filter_lone_tag_lines(content)
            if self.state == StreamState.WRITING:
                # 这一段里出现了待认领正文的 <file> 行，之后的文字已放进 temp_buffer
                result = self._scan_writing_buffer(at_eof=False)
                result.conversation_content = conversation + result.conversation_content
                return result
            return StreamResult(conversation_content=conversation)

        if self.state == StreamState.WAITING_START:
            return self._process_waiting_start(content)

        if self.state == StreamState.WRITING:
            return self._process_writing(content)

        if self.state == StreamState.DRAINING:
            return self._process_draining(content)

        return StreamResult(conversation_content=content)

    def _filter_after_close(self, text: str) -> str:
        """收尾窗口内：丢弃仅由空白隔开的空 <file></file>，其余原样返回。

        标签对可能被切成 "<"、"file"、">\n" 这样的碎 chunk（逐 chunk 的
        normalize_file_markers 看不到跨 chunk 的整体），所以仍可能拼成空标签对
        的前缀先暂扣在 idle_hold，凑齐两个 ">" 后再判定：精确匹配才丢弃，否则
        关窗原样输出。暂扣长度有上限，窗口关闭/流结束时由 _release_after_close
        交还。
        """
        buf = self.idle_hold + text
        self.idle_hold = ""
        out = ""
        while buf and self.after_close:
            stripped = buf.lstrip()
            out += buf[: len(buf) - len(stripped)]
            buf = stripped
            if not buf:
                break
            first_close = buf.find(">")
            second_close = buf.find(">", first_close + 1) if first_close >= 0 else -1
            if second_close < 0:
                compact = re.sub(r"\s+", "", buf).lower()
                if _EMPTY_FILE_PAIR_COMPACT.startswith(compact) and len(buf) <= MAX_MARKER_LEN * 2:
                    self.idle_hold = buf  # 还可能是空标签对，等后续 chunk
                    return out
                self.after_close = False
                break
            if _EMPTY_FILE_PAIR_PATTERN.fullmatch(buf[: second_close + 1]):
                log_with_context(
                    logger,
                    30,  # WARNING
                    "Dropping empty <file></file> pair emitted after a completed file",
                    project_id=self.project_id,
                    user_id=self.user_id,
                )
                buf = buf[second_close + 1:]
                continue
            self.after_close = False
        return out + buf

    def _release_after_close(self) -> str:
        """关闭收尾窗口，交还暂扣的文字（流/agent 结束、新捕获开始前）。"""
        held = self.idle_hold
        self.idle_hold = ""
        self.after_close = False
        return held

    @staticmethod
    def _could_be_lone_tag(text: str) -> bool:
        """这一行到目前为止的文字是否还可能是独占一行的 <file> / </file>。"""
        if len(text) > MAX_MARKER_LEN:
            return False
        compact = re.sub(r"\s+", "", text).lower()
        return any(prefix.startswith(compact) for prefix in _LONE_FILE_TAG_PREFIXES)

    def _is_lone_tag_line(self, line: str) -> bool:
        return (
            not self.idle_fence_open
            and bool(line.strip())
            and _LONE_FILE_TAG_LINE_PATTERN.fullmatch(line) is not None
        )

    def _note_line_head(self, text: str) -> None:
        if len(self.idle_line_head) < len(FENCE):
            self.idle_line_head = (self.idle_line_head + text).lstrip()[: len(FENCE)]

    def _filter_lone_tag_lines(self, text: str) -> str:
        """IDLE 对话：丢掉独占一行的 <file> / </file>（不在 ``` 围栏里时），其余原样返回。

        逐行判断，跨 chunk 时行首可能是标签的前缀（如 "</fi"）先扣在 idle_line_hold，
        这一行一旦不可能是单独的标签就立即放行，所以普通文字不会被延后；扣着的前缀
        在换行、流/agent 结束或新捕获开始前（_release_line_hold）判定。
        """
        if not text:
            return ""
        out: list[str] = []
        pieces = re.split(r"(\n)", text)
        for index, piece in enumerate(pieces):
            if piece == "\n":
                held = self.idle_line_hold
                self.idle_line_hold = ""
                if (
                    self.prebody_capture
                    and self.idle_at_line_start
                    and self._is_lone_tag_line(held)
                    and _LONE_FILE_START_LINE_PATTERN.fullmatch(held) is not None
                ):
                    out.append(self._filter_idle_minimax("", at_eof=True))
                    self._begin_prebody("".join(pieces[index + 1:]))
                    return "".join(out)
                if self.idle_at_line_start and self._is_lone_tag_line(held):
                    log_with_context(
                        logger,
                        30,  # WARNING
                        "Dropping a lone <file>/</file> line outside any file capture",
                        project_id=self.project_id,
                        user_id=self.user_id,
                    )
                else:
                    out.append(self._filter_idle_minimax(held + "\n"))
                if self.idle_line_head.startswith(FENCE):
                    if not self.idle_fence_open:
                        self.idle_fence_open = True
                        self.idle_fence_char = FENCE
                    elif self.idle_fence_char == FENCE:
                        self.idle_fence_open = False
                        self.idle_fence_char = ""
                elif self.idle_line_head.startswith(TILDE_FENCE):
                    if not self.idle_fence_open:
                        self.idle_fence_open = True
                        self.idle_fence_char = TILDE_FENCE
                    elif self.idle_fence_char == TILDE_FENCE:
                        self.idle_fence_open = False
                        self.idle_fence_char = ""
                self.idle_at_line_start = True
                self.idle_line_head = ""
                continue
            if not piece:
                continue
            self._note_line_head(piece)
            if self.idle_at_line_start and not self.idle_fence_open:
                candidate = self.idle_line_hold + piece
                if self._could_be_lone_tag(candidate):
                    self.idle_line_hold = candidate
                    continue
                self.idle_line_hold = ""
                self.idle_at_line_start = False
                out.append(self._filter_idle_minimax(candidate))
                continue
            self.idle_at_line_start = False
            out.append(self._filter_idle_minimax(self.idle_line_hold + piece))
            self.idle_line_hold = ""
        return "".join(out)

    def begin_reply_text(self) -> str:
        """下一次模型回复的文字从行首开始（工具结果之后）。返回因此判定完、要交还对话的文字。

        与 extract_reply_prebody 对单条回复的判定保持一致：上一条回复末尾没有换行时，
        这一条开头独占一行的 <file> 仍算独占一行。
        """
        if self.state != StreamState.IDLE:
            return ""
        fence_open = self.idle_fence_open
        return self._filter_idle_minimax(self._release_line_hold(), at_eof=True, fence_open=fence_open)

    def trim_repeated_tail(self) -> bool:
        """正在写的正文末尾在前文里原样出现过（模型在循环）：截到重复开始之前。返回是否截了。"""
        if self.state != StreamState.WRITING:
            return False
        body = self.content_buffer + self.temp_buffer
        cut = find_repetition_start(body)
        if cut is None:
            return False
        log_with_context(
            logger,
            30,  # WARNING
            "Trimming a repeated passage from the end of a streamed file body",
            project_id=self.project_id,
            user_id=self.user_id,
            file_id=self.file_id,
            content_length=len(body),
            kept_length=cut,
        )
        self.content_buffer = body[:cut]
        self.temp_buffer = ""
        return True

    def _begin_prebody(self, rest: str) -> None:
        """独占一行的 <file> 开始一段待认领的正文：之后的文字进 WRITING 缓冲。

        不在这里记日志：on_llm_end 用同一个处理器预检每条回复（extract_reply_prebody），
        正常两次回复协议的正文也会经过这里；真正扣住正文时由 StreamAdapter 记。
        """
        self.reset()
        self.state = StreamState.WRITING
        self.file_id = PREBODY_FILE_ID
        self.temp_buffer = rest

    def _release_line_hold(self) -> str:
        """流/agent 结束、新捕获开始前：扣着的行首判定完交还，并清掉逐行状态。"""
        held = self.idle_line_hold
        drop = self.idle_at_line_start and self._is_lone_tag_line(held)
        self._reset_idle_lines()
        if drop:
            log_with_context(
                logger,
                30,  # WARNING
                "Dropping a lone <file>/</file> line outside any file capture",
                project_id=self.project_id,
                user_id=self.user_id,
            )
            return ""
        return held

    def _release_idle_holds(self) -> str:
        """交还 IDLE 下所有暂扣的文字（空标签对前缀、行首标签前缀、MiniMax 过滤前瞻）。"""
        # 流/agent 收尾时不再开始新的待认领正文：扣着的文字按原样判定后交还
        prebody_capture, self.prebody_capture = self.prebody_capture, False
        try:
            prefix = self._filter_lone_tag_lines(self._release_after_close())
            fence_open = self.idle_fence_open
            return prefix + self._filter_idle_minimax(self._release_line_hold(), at_eof=True, fence_open=fence_open)
        finally:
            self.prebody_capture = prebody_capture

    def _process_waiting_start(self, content: str) -> StreamResult:
        """Process content while waiting for <file> marker."""
        self.temp_buffer += content

        # Match against the accumulated buffer with the fault-tolerant regex (not
        # the exact literal), so a case/whitespace variant marker split across
        # chunks (e.g. "<FI" + "LE>") is still detected once reassembled.
        # 叙述中处于行内代码/``` 围栏内的 <file> 是字面量，跳过继续向后找；
        # 尚无法判定（反引号/围栏未闭合）时继续缓冲等待后续 chunk。
        start_match = self._find_real_start_marker()
        if start_match:
            # Found start marker - split content around the matched span
            before_marker = self.temp_buffer[: start_match.start()]
            after_marker = self.temp_buffer[start_match.end():]

            # Transition to writing state
            self.state = StreamState.WRITING
            self.temp_buffer = after_marker
            self.prev_char = ""
            self.fence_open = False
            self.at_body_start = True

            log_with_context(
                logger,
                20,  # INFO
                "Found <file> marker, starting file content",
                project_id=self.project_id,
                user_id=self.user_id,
                file_id=self.file_id,
            )

            # Continue processing the remainder in the same chunk.
            # This is required for "<file>...</file>" arriving in one delta.
            result = self._process_writing("")
            if before_marker:
                cleaned_before = self._strip_leaks(before_marker)
                result.conversation_content = cleaned_before + result.conversation_content
            return result

        # WAITING_START 尚未出现 <file>，但开头已经完整命中泄漏的 tool_call 协议头：
        # 立即通知上游早停并走 FILE_BODY_RESUME 纠偏，避免静默缓冲几千到上万字符到 EOF 再整段丢弃。
        if starts_with_leaked_tool_call_marker(self.temp_buffer):
            log_with_context(
                logger,
                30,  # WARNING
                "Detected leaked tool_call protocol while waiting for <file> marker",
                project_id=self.project_id,
                user_id=self.user_id,
                file_id=self.file_id,
                buffered_length=len(self.temp_buffer),
            )
            return StreamResult(leaked_tool_call_detected=True)

        # Check buffer size limit
        if len(self.temp_buffer) > BUFFER_MAX_SIZE:
            log_with_context(
                logger,
                40,  # ERROR
                "temp_buffer exceeded max size while waiting for <file> marker",
                project_id=self.project_id,
                user_id=self.user_id,
                buffer_size=len(self.temp_buffer),
                max_size=BUFFER_MAX_SIZE,
            )
            # Output buffered content as normal text and reset
            buffered = self.temp_buffer
            self.reset()
            return StreamResult(
                conversation_content=self._strip_leaks(buffered),
                buffer_exceeded=True,
            )

        # Keep buffering
        return StreamResult()

    def _find_real_start_marker(self, at_eof: bool = False) -> "re.Match[str] | None":
        """在 WAITING_START 缓冲中找第一个真实的 <file> 开始标记。

        WAITING_START 不 flush，缓冲从头累积，围栏/反引号上下文直接在
        缓冲内计算。命中为字面量则跳过；命中歧义（需等待后续 chunk）则
        返回 None 继续缓冲。

        at_eof 时不会再有后续 chunk：歧义按「闭合永不发生」判为真实标记；
        若首轮仍无命中，再放宽 ``` 围栏保护兜底扫一遍（见
        _search_start_marker）。
        """
        match = self._search_start_marker(at_eof=at_eof, ignore_fence=False)
        if match is None and at_eof:
            return self._search_start_marker(at_eof=True, ignore_fence=True)
        return match

    def _search_start_marker(
        self, at_eof: bool, ignore_fence: bool
    ) -> "re.Match[str] | None":
        """扫描 WAITING_START 缓冲中的 <file> 候选。

        ignore_fence 是流结束时的兜底：模型常照抄提示词范例，把整块
        <file>…</file> 包在 ``` 围栏里输出，此时围栏保护会让开始标记永远
        判为字面量。create_file 已产出空文件、缓冲本就应当是文件正文，把带
        标记的整章正文倒进聊天严格劣于当作正文写入。为避免把纯格式说明写进
        文件，兜底只认围栏内成对出现的 <file>…</file>；行内代码保护不放宽。
        """
        buffer = self.temp_buffer
        pos = 0
        fence_open = False
        counted = 0
        while True:
            match = FILE_START_PATTERN.search(buffer, pos)
            if match is None:
                return None
            if ignore_fence:
                if FILE_END_PATTERN.search(buffer, match.end()) is None:
                    return None
            else:
                if buffer.count(FENCE, counted, match.start()) % 2 == 1:
                    fence_open = not fence_open
                counted = match.start()
            verdict = _classify_marker(
                buffer, match, "", fence_open, at_eof=at_eof, is_end_marker=False
            )
            if verdict == _MARKER_REAL:
                return match
            if verdict == _MARKER_AMBIGUOUS:
                return None
            pos = match.end()

    def _process_writing(self, content: str) -> StreamResult:
        """Process content while writing file."""
        self.temp_buffer += content
        return self._scan_writing_buffer(at_eof=False)

    def _drop_marker_line_break(self, at_eof: bool) -> None:
        """正文开头紧跟 <file> 的那一个换行（\\n 或 \\r\\n）不算正文；其余原样保留。"""
        if not self.at_body_start:
            return
        buffer = self.temp_buffer
        if buffer.startswith("\r\n"):
            self.temp_buffer = buffer[2:]
        elif buffer.startswith("\n"):
            self.temp_buffer = buffer[1:]
        elif not buffer or (buffer == "\r" and not at_eof):
            # 换行可能在下一个 chunk 里。
            return
        self.at_body_start = False

    def _log_dropped_residue(self) -> None:
        log_with_context(
            logger,
            30,  # WARNING
            "Dropping leftover protocol tags from a streamed file body",
            project_id=self.project_id,
            user_id=self.user_id,
            file_id=self.file_id,
        )

    def _residue_end(
        self, buffer: str, start: int, run: "re.Pattern[str]", fence_open: bool, at_eof: bool
    ) -> int | None:
        """buffer[start:] 开头是不是一直延伸到 </file> 或流结束的协议残留（见 _LEAKED_CLOSE_RUN）。

        返回残留的结束位置；还要等后续 chunk 才能判定时返回 _RESIDUE_PENDING；后面有别的文字、
        在代码里或超过长度上限时返回 None，按原样处理。
        """
        if fence_open or (buffer[start - 1] if start > 0 else self.prev_char) == "`":
            return None
        within_wait = len(buffer) - start <= _RESIDUE_MAX_LEN + MAX_MARKER_LEN
        match = run.match(buffer, start)
        if match is None:
            waiting = not at_eof and within_wait and _PARTIAL_CLOSE.fullmatch(buffer, start)
            return _RESIDUE_PENDING if waiting else None
        end = match.end()
        if FILE_END_PATTERN.match(buffer, end):
            if end - start > _RESIDUE_MAX_LEN:
                return None
        else:
            rest = buffer[end:]
            unfinished = self._could_be_lone_tag(rest) or (
                run is _LEAKED_CLOSE_RUN and _PARTIAL_CLOSE.fullmatch(rest) is not None
            )
            if not unfinished or not within_wait:
                return None
            if not at_eof:
                return _RESIDUE_PENDING
            end = len(buffer)
            self.residue_at_end = True
        self._log_dropped_residue()
        return end

    def _scan_writing_buffer(self, at_eof: bool) -> StreamResult:
        """扫描 WRITING 缓冲：跳过代码上下文中的字面量标记，转义真实的
        嵌套 <file>，在真实 </file> 处完成文件。"""
        self._drop_marker_line_break(at_eof)
        buffer = self.temp_buffer
        pos = 0
        fence_open = self.fence_open
        counted = 0
        while True:
            start_match = FILE_START_PATTERN.search(buffer, pos)
            end_match = FILE_END_PATTERN.search(buffer, pos)
            first_file = min((m.start() for m in (start_match, end_match) if m is not None), default=len(buffer))
            delim_match = _DELIM_PATTERN.search(buffer, pos, first_file)
            if delim_match is not None:
                start = delim_match.start()
                if buffer.count(FENCE, counted, start) % 2 == 1:
                    fence_open = not fence_open
                counted = start
                residue_end = self._residue_end(buffer, start, _LEAKED_CLOSE_RUN, fence_open, at_eof)
                if residue_end == _RESIDUE_PENDING:
                    self.temp_buffer = buffer
                    return self._flush_file_content(start)
                if residue_end is None:
                    pos = delim_match.end()
                else:
                    buffer = buffer[:start] + buffer[residue_end:]
                    pos = start
                continue
            if start_match is None and end_match is None:
                break
            if end_match is None or (
                start_match is not None and start_match.start() < end_match.start()
            ):
                kind, match = "start", start_match
            else:
                kind, match = "end", end_match
            if buffer.count(FENCE, counted, match.start()) % 2 == 1:
                fence_open = not fence_open
            counted = match.start()
            verdict = _classify_marker(
                buffer, match, self.prev_char, fence_open, at_eof,
                is_end_marker=(kind == "end"),
            )
            if verdict == _MARKER_AMBIGUOUS and (
                len(buffer) - match.start() > AMBIGUOUS_MARKER_MAX_PENDING
            ):
                # 悬置太久：候选之后已累积超过上限仍等不到闭合的反引号/围栏，
                # 按流结束语义降级为真实标记，避免捕获无限期挂起。
                log_with_context(
                    logger,
                    30,  # WARNING
                    "Marker candidate suspended too long, treating it as a real marker",
                    project_id=self.project_id,
                    user_id=self.user_id,
                    file_id=self.file_id,
                    marker_kind=kind,
                    pending_length=len(buffer) - match.start(),
                )
                verdict = _classify_marker(
                    buffer, match, self.prev_char, fence_open, at_eof=True,
                    is_end_marker=(kind == "end"),
                )
            if verdict == _MARKER_PROTECTED:
                pos = match.end()
                continue
            if verdict == _MARKER_AMBIGUOUS:
                # 反引号/围栏是否闭合尚无法判定：flush 命中点之前的内容，
                # 其余留在缓冲等待后续 chunk。挂起的尾部同样受总量上限
                # 约束，超限时整体走溢出强制完成，防止缓冲无界增长。
                self.temp_buffer = buffer
                if len(self.content_buffer) + len(buffer) > BUFFER_MAX_SIZE:
                    return self._flush_file_content(len(buffer))
                return self._flush_file_content(match.start())
            if kind == "end":
                self.temp_buffer = buffer
                return self._handle_end_marker(match)
            if not (self.content_buffer + buffer[: match.start()]).strip():
                # 正文还没开始就又写了一遍 <file>：重复的开始标记，连同它的行尾一起丢弃。
                self._log_dropped_residue()
                self.temp_buffer = buffer[match.end():]
                self.at_body_start = True
                self._drop_marker_line_break(at_eof)
                buffer = self.temp_buffer
                pos = counted = 0
                fence_open = self.fence_open
                continue
            residue_end = self._residue_end(buffer, match.start(), _EXTRA_START_RUN, fence_open, at_eof)
            if residue_end == _RESIDUE_PENDING:
                self.temp_buffer = buffer
                return self._flush_file_content(match.start())
            if residue_end is not None:
                buffer = buffer[: match.start()] + buffer[residue_end:]
                pos = match.start()
                continue
            # 真实的嵌套 <file> 标记（异常情况），容忍大小写/空白变体
            # 这可能是 LLM 幻觉或用户在内容中讨论 XML 标签
            log_with_context(
                logger,
                30,  # WARNING
                "Detected nested <file> marker in content, escaping it",
                project_id=self.project_id,
                user_id=self.user_id,
                file_id=self.file_id,
            )
            buffer = buffer[: match.start()] + '&lt;file&gt;' + buffer[match.end():]
            pos = match.start() + len('&lt;file&gt;')
            counted = pos

        self.temp_buffer = buffer
        if at_eof:
            return StreamResult()

        # No end marker yet - check if we have safe content to send. Reserve a
        # full marker-variant's worth of trailing chars (not just len('</file>'))
        # so a split whitespace variant like "< /file >" is never flushed before
        # it can be reassembled and matched.
        if len(buffer) > MAX_MARKER_LEN:
            return self._flush_file_content(len(buffer) - MAX_MARKER_LEN)

        # Buffer too small, just accumulate
        return StreamResult()

    def _handle_end_marker(self, end_match: "re.Match[str]") -> StreamResult:
        """Handle finding the </file> end marker."""
        before_marker = self.temp_buffer[: end_match.start()]
        after_marker = self.temp_buffer[end_match.end():]

        # Add remaining content to buffers
        if before_marker:
            self.content_buffer += before_marker

        # Calculate final content length and save final content
        final_content = self.content_buffer
        content_length = len(final_content)
        file_id = self.file_id
        file_content = before_marker

        log_with_context(
            logger,
            20,  # INFO
            "Found </file> marker, completing file write",
            project_id=self.project_id,
            user_id=self.user_id,
            file_id=file_id,
            content_length=content_length,
        )

        # Reset state
        self.reset()
        # 只有真实 </file> 收尾才打开窗口；自动补全 / DRAINING / WAITING_START
        # 的收尾路径都不经过这里
        self.after_close = True
        after_marker = self._filter_lone_tag_lines(self._filter_after_close(after_marker))

        return StreamResult(
            file_content=file_content,
            file_id=file_id,
            file_complete=True,
            content_length=content_length,
            final_content=final_content,
            conversation_content_after_file=after_marker if after_marker else "",
        )

    def _adjust_cut_for_backtick_run(self, cut: int) -> int:
        """把切分点左移出反引号连续段，避免 ``` 围栏被 flush 边界拆散后
        无法再按整体统计开合奇偶性。"""
        while (
            0 < cut < len(self.temp_buffer)
            and self.temp_buffer[cut] == "`"
            and self.temp_buffer[cut - 1] == "`"
        ):
            cut -= 1
        return cut

    def _flush_file_content(self, cut: int) -> StreamResult:
        """Send content that's safe (not potentially part of end marker)."""
        cut = self._adjust_cut_for_backtick_run(cut)
        safe_content = self.temp_buffer[:cut]
        if not safe_content:
            return StreamResult()

        # Check content_buffer size limit
        new_content_size = len(self.content_buffer) + len(safe_content)
        if new_content_size > BUFFER_MAX_SIZE:
            log_with_context(
                logger,
                40,  # ERROR
                "content_buffer exceeded max size while waiting for </file> marker",
                project_id=self.project_id,
                user_id=self.user_id,
                buffer_size=new_content_size,
                max_size=BUFFER_MAX_SIZE,
            )
            # Force-complete the file at the size cap, then DRAIN the rest of the
            # body until </file> instead of resetting to IDLE — a reset would
            # reroute the (still-streaming) overflow tail into the chat transcript.
            final_content = self.content_buffer + safe_content
            content_length = len(final_content)
            file_id = self.file_id

            if safe_content.count(FENCE) % 2 == 1:
                self.fence_open = not self.fence_open
            self.prev_char = safe_content[-1]
            self._begin_draining()

            return StreamResult(
                file_content=safe_content,
                file_id=file_id,
                file_complete=True,
                content_length=content_length,
                buffer_exceeded=True,
                final_content=final_content,
            )

        # Add to buffers and keep remaining in temp
        self.content_buffer += safe_content
        self.temp_buffer = self.temp_buffer[cut:]
        if safe_content.count(FENCE) % 2 == 1:
            self.fence_open = not self.fence_open
        self.prev_char = safe_content[-1]

        return StreamResult(
            file_content=safe_content,
            file_id=self.file_id,
        )

    def _begin_draining(self) -> None:
        """Enter DRAINING after a force-completed (oversized) file.

        The file content is already persisted up to the cap; from here we only
        need enough tail buffer to detect the closing </file>.
        """
        self.state = StreamState.DRAINING
        self.content_buffer = ""
        self.temp_buffer = ""

    def _discard_drained(self, cut: int) -> None:
        """丢弃 drain 缓冲的前段，并维护标记判定所需的跨段上下文。"""
        cut = self._adjust_cut_for_backtick_run(cut)
        dropped = self.temp_buffer[:cut]
        if not dropped:
            return
        if dropped.count(FENCE) % 2 == 1:
            self.fence_open = not self.fence_open
        self.prev_char = dropped[-1]
        self.temp_buffer = self.temp_buffer[cut:]

    def _process_draining(self, content: str) -> StreamResult:
        """Swallow the overflow tail of a force-completed file until </file>.

        Content here is the discarded remainder of an oversized body; only text
        AFTER the closing </file> is surfaced as normal conversation, so nothing
        leaks into the chat transcript.
        """
        self.temp_buffer += content
        buffer = self.temp_buffer
        pos = 0
        fence_open = self.fence_open
        counted = 0
        while True:
            end_match = FILE_END_PATTERN.search(buffer, pos)
            if end_match is None:
                break
            if buffer.count(FENCE, counted, end_match.start()) % 2 == 1:
                fence_open = not fence_open
            counted = end_match.start()
            verdict = _classify_marker(
                buffer, end_match, self.prev_char, fence_open, at_eof=False,
                is_end_marker=True,
            )
            if verdict == _MARKER_PROTECTED:
                pos = end_match.end()
                continue
            if verdict == _MARKER_AMBIGUOUS:
                # 保留待判定的尾部，前段照常丢弃；歧义迟迟不消除时按未闭合
                # 围栏内容处理（连同候选一起丢弃），保证 drain 缓冲有界
                if len(buffer) > BUFFER_MAX_SIZE:
                    self._discard_drained(len(buffer) - MAX_MARKER_LEN)
                else:
                    self._discard_drained(end_match.start())
                return StreamResult()
            after_marker = buffer[end_match.end():]
            self.reset()
            filtered_after = self._filter_lone_tag_lines(after_marker) if after_marker else ""
            return StreamResult(conversation_content=filtered_after)

        # Bound the drain buffer — only the tail is needed to spot a split </file>.
        if len(self.temp_buffer) > MAX_MARKER_LEN:
            self._discard_drained(len(self.temp_buffer) - MAX_MARKER_LEN)
        return StreamResult()

    def finalize_on_stream_end(self) -> StreamResult:
        """
        Finalize buffered content when upstream stream ends.

        Behavior:
        - WAITING_START: flush buffered text back to conversation
        - WRITING: auto-complete file content even without </file>
        """
        if self.state == StreamState.IDLE:
            return StreamResult(conversation_content=self._release_idle_holds())

        if self.state == StreamState.DRAINING:
            # File was already force-completed at the size cap; discard the
            # remaining (unterminated) overflow tail rather than leaking it.
            self.reset()
            return StreamResult()

        if self.state == StreamState.WAITING_START:
            # 流结束后悬置的反引号/围栏不会再闭合：先按 at_eof 语义复扫开始
            # 标记，否则叙述里一个未闭合的 ``` 就会让整章正文（连同 <file>
            # 原始标记）当作对话倒进聊天、文件留空。命中后转入 WRITING 并复用
            # 下方 WRITING 分支（含 control-marker 污染守卫）完成文件。
            start_match = self._find_real_start_marker(at_eof=True)
            if start_match is not None:
                before_marker = self.temp_buffer[: start_match.start()]
                self.state = StreamState.WRITING
                self.temp_buffer = self.temp_buffer[start_match.end():]
                self.prev_char = ""
                self.fence_open = False
                self.at_body_start = True
                result = self.finalize_on_stream_end()
                if before_marker:
                    cleaned_before = self._strip_leaks(before_marker)
                    result.conversation_content = (
                        cleaned_before + result.conversation_content
                    )
                return result

            buffered = self.temp_buffer
            if _starts_with_tool_call_marker(buffered) or _is_bare_protocol_prefix(buffered):
                # 等正文时模型写出的是没执行的文字版工具调用，或只来得及输出协议
                # 起始尖括号（机器协议残片，不是给作者的话）：不倒进聊天。这个分支
                # 只在结构化的待写文件状态中生效，普通聊天里的 “<”、比较式和 HTML
                # 片段仍由 IDLE 分支原样输出。
                log_with_context(
                    logger,
                    30,  # WARNING
                    "Stream ended before <file> marker, dropping a protocol fragment",
                    project_id=self.project_id,
                    user_id=self.user_id,
                    file_id=self.file_id,
                    buffered_length=len(buffered),
                )
                if _starts_with_tool_call_marker(buffered) and self.on_leak_stripped is not None:
                    self.on_leak_stripped()
                self.reset()
                return StreamResult()
            log_with_context(
                logger,
                30,  # WARNING
                "Stream ended before <file> marker, flushing buffered text",
                project_id=self.project_id,
                user_id=self.user_id,
                file_id=self.file_id,
                buffered_length=len(buffered),
            )
            self.reset()
            return StreamResult(conversation_content=self._strip_leaks(buffered))

        if self.state == StreamState.WRITING:
            # 流结束后悬置的反引号/围栏不会再闭合：先按 at_eof 语义重扫缓冲，
            # 此前因歧义挂起的 </file> 到这里可确认为真实结束标记
            scanned = self._scan_writing_buffer(at_eof=True)
            if scanned.file_complete:
                scanned.conversation_content_after_file += self._release_idle_holds()
                return scanned

            trailing = self.temp_buffer
            if trailing:
                self.content_buffer += trailing
            # fence_open 只算到已移进 content_buffer 的部分；补上尾缓冲里的围栏。
            fence_open_at_end = self.fence_open != (trailing.count(FENCE) % 2 == 1)
            if not fence_open_at_end and not self.residue_at_end:
                cut = _trailing_end_tag_fragment_length(self.content_buffer)
                if cut:
                    # 断在 </file> 中间：这几个字符是协议残片，不是正文。
                    self.content_buffer = self.content_buffer[:-cut]
                    trailing = trailing[: max(len(trailing) - cut, 0)]

            final_content = self.content_buffer
            file_id = self.file_id
            content_length = len(final_content)

            # Contamination guard: an unterminated <file> whose buffered body
            # carries turn-control markers is chat narration / cross-agent
            # handoff text that leaked into the file-write state — NOT chapter
            # prose. Surface it as conversation and leave the (empty) file
            # untouched rather than persisting the narration as the file's
            # content. Legitimately truncated prose (no control marker) is still
            # auto-completed below.
            if _contains_control_marker(final_content):
                log_with_context(
                    logger,
                    30,  # WARNING
                    "Stream ended with an unterminated <file> containing control "
                    "markers; discarding buffered narration instead of writing it "
                    "to the file",
                    project_id=self.project_id,
                    user_id=self.user_id,
                    file_id=file_id,
                    content_length=content_length,
                )
                self.reset()
                return StreamResult(conversation_content=final_content)

            # 同族守卫：正文里还留着 </file> 字面量，说明某个结束标记被判成了
            # 代码块字面量（围栏奇偶性异常），其后的聊天叙述被一路吞进了正文。
            # 这种缓冲不是干净的章节正文，不能当成截断正文补全落库。
            if FILE_END_PATTERN.search(final_content) is not None:
                log_with_context(
                    logger,
                    30,  # WARNING
                    "Stream ended with an unterminated <file> whose body still "
                    "contains a </file> literal; refusing to persist it",
                    project_id=self.project_id,
                    user_id=self.user_id,
                    file_id=file_id,
                    content_length=content_length,
                )
                self.reset()
                return StreamResult(conversation_content=final_content)

            log_with_context(
                logger,
                30,  # WARNING
                "Stream ended without </file>, auto-completing file write",
                project_id=self.project_id,
                user_id=self.user_id,
                file_id=file_id,
                content_length=content_length,
            )

            self.reset()
            return StreamResult(
                file_content=trailing,
                file_id=file_id,
                file_complete=True,
                content_length=content_length,
                final_content=final_content,
                auto_completed=True,
            )

        return StreamResult()


def _trailing_end_tag_fragment_length(text: str) -> int:
    """正文末尾、未写完的 </file>（或 ``]<]minimax[>[/file>``）前缀的长度（例如 ``</fi``），没有为 0。

    只看最后一个 ``<``（或 ``]<]`` 分隔符）起到末尾的这段：去掉空白、转小写后是结束标记的严格前缀才算。
    ``<file>`` 的前缀（如 ``<f``）、比较式、其他标签都不算。
    """
    mm_start = text.rfind("]<]m")
    if mm_start < 0:
        mm_start = text.rfind("]<]M")
    if mm_start >= 0 and len(text) - mm_start <= MAX_MARKER_LEN:
        mm_compact = re.sub(r"\s+", "", text[mm_start:]).lower()
        for mm_end in ("]<\x5dminimax[>[/file>", "]<\x5dminimax[>[</file>"):
            if mm_compact != mm_end and mm_end.startswith(mm_compact):
                return len(text) - mm_start
    start = text.rfind("<")
    if start < 0 or len(text) - start > MAX_MARKER_LEN:
        return 0
    compact = re.sub(r"\s+", "", text[start:]).lower()
    end_tag = "</file>"
    if compact == end_tag or not end_tag.startswith(compact):
        return 0
    return len(text) - start


def extract_reply_prebody(text: str) -> str | None:
    """一条完整回复里、没有待写文件时先写出的那段 <file> 正文（闭合且非空），没有为 None。

    与 StreamAdapter 同一套判定（开启 prebody_capture 的 StreamProcessor）；只认真实的
    </file> 收尾，未闭合的块不算。
    """
    if not text:
        return None
    processor = StreamProcessor(prebody_capture=True)
    result = processor.process_content(text)
    if (
        result.file_complete
        and result.file_id == PREBODY_FILE_ID
        and not result.auto_completed
        and result.final_content.strip()
    ):
        return result.final_content
    return None


def _prev_line_bounds(text: str, end: int) -> tuple[int, int, bool]:
    """返回以 ``end`` 结尾的上一行 ``(line_start, content_end, has_eol)``。

    仅按 ``\\r\\n`` / ``\\n`` / ``\\r`` 倒序查找，不对整段正文调用 ``splitlines()``，
    常态（末尾为正常文字）仅扫描最后一行、零列表分配。
    """
    has_eol = False
    content_end = end
    if content_end > 0 and text[content_end - 1] == "\n":
        has_eol = True
        content_end -= 1
        if content_end > 0 and text[content_end - 1] == "\r":
            content_end -= 1
    elif content_end > 0 and text[content_end - 1] == "\r":
        has_eol = True
        content_end -= 1
    prev_nl = text.rfind("\n", 0, content_end)
    prev_cr = text.rfind("\r", 0, content_end)
    line_start = max(prev_nl, prev_cr) + 1
    return line_start, content_end, has_eol


def _find_symbol_line_repetition_start(
    text: str,
    *,
    min_lines: int = _REPEAT_SYMBOL_MIN_LINES,
) -> int | None:
    """检测末尾连续重复的纯标点/分隔符行死循环（例如 ``\\n\\n　　——`` 连续重复 20+ 次）。

    正常正文里的少量场景分隔线或表格分隔行不会连续出现 20 行；纯空白行不计入。
    从末尾倒序扫描，常态 O(末行长度) 直接返回 None；命中时返回循环起点（含紧贴其前的空行分隔），
    截断后保留前文干净结尾；整段都是符号循环时返回 0。
    """
    if not text or min_lines < 2:
        return None

    end = len(text)
    last_start = 0
    last_stripped = ""
    last_has_eol = False
    while end > 0:
        line_start, content_end, has_eol = _prev_line_bounds(text, end)
        stripped = text[line_start:content_end].strip()
        if stripped:
            last_start = line_start
            last_stripped = stripped
            last_has_eol = has_eol
            break
        end = line_start
    else:
        return None

    if any(ch.isalnum() for ch in last_stripped):
        return None

    ref_stripped = last_stripped
    scan_end = end
    run_first_start = last_start
    # 流式检查恰好落在最后一行写到一半时（如 ``　　—``），允许它是前一行符号的严格前缀。
    if not last_has_eol and last_start > 0:
        peek_end = last_start
        while peek_end > 0:
            p_start, p_content_end, _p_eol = _prev_line_bounds(text, peek_end)
            p_stripped = text[p_start:p_content_end].strip()
            if p_stripped:
                if (
                    not any(ch.isalnum() for ch in p_stripped)
                    and p_stripped != last_stripped
                    and p_stripped.startswith(last_stripped)
                ):
                    ref_stripped = p_stripped
                    scan_end = peek_end
                    run_first_start = p_start
                break
            peek_end = p_start

    count = 0
    cur_end = scan_end
    while cur_end > 0:
        line_start, content_end, _has_eol = _prev_line_bounds(text, cur_end)
        stripped = text[line_start:content_end].strip()
        if not stripped:
            cur_end = line_start
            continue
        if stripped == ref_stripped:
            count += 1
            run_first_start = line_start
            cur_end = line_start
            continue
        break

    if count < min_lines:
        return None

    cut_offset = run_first_start
    while cut_offset > 0:
        line_start, content_end, _has_eol = _prev_line_bounds(text, cut_offset)
        if text[line_start:content_end].strip():
            break
        cut_offset = line_start
    if cut_offset == 0:
        return 0
    while cut_offset > 0 and text[cut_offset - 1] in "\r\n":
        cut_offset -= 1
    return cut_offset


def find_repetition_start(text: str, window: int = REPEAT_WINDOW_CHARS) -> int | None:
    """text 末尾 window 个字符按同一间隔在前文里又原样出现了两遍（连续第三遍）时，返回重复开始的位置；否则 None。

    末尾这段上一次出现的位置与它现在的位置之差就是一遍的长度；从末尾这段往前，逐字
    与前一遍对照，一直相同的部分也属于重复，第一处不同（或文本开头）之后就是重复的起点。
    另补充纯标点/分隔符行连续重复（≥20 行）与长单行纯符号洪泛检测，防止 ``isalnum()==0`` 穿透防线。
    """
    symbol_cut = _find_symbol_line_repetition_start(text)
    if symbol_cut is not None:
        return symbol_cut
    if len(text) < window * 2:
        return None
    tail = text[-window:]
    min_chars = min(_REPEAT_MIN_ALNUM_CHARS, max(2, window // 12))
    # 纯空白不算循环；超长连续非空白字符（含正文以及无换行的纯符号/标点洪泛如 1600+ 字符 ``——``）进入 3 遍周期检测。
    if sum(1 for ch in tail if not ch.isspace()) < min_chars:
        return None
    start = len(text) - window
    previous = text.rfind(tail, 0, start - 1 + window)
    if previous < 0:
        return None
    period = start - previous
    # 只出现两遍可能是正常写法（「修改前 / 修改后」对照、引用原文）：同一段再往前一遍也一样才算循环
    if previous < period or text[previous - period:previous - period + window] != tail:
        return None
    while start > period and text[start - 1] == text[start - 1 - period]:
        start -= 1
    return start
