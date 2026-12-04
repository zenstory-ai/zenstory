"""Shared fence-aware leaked tool-protocol detection and MiniMax stripping."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

MINIMAX_DELIM = "]<\x5dminimax[>["
_DELIM_RE = r"\]<\]minimax\[>\["
_OPEN_TAG = rf"{_DELIM_RE}\s*<?\s*tool_call\b"
_CLOSE_TAG = rf"(?:{_DELIM_RE}\s*<?|<\s*)/\s*tool_call\s*>"

CODE_SPAN_OR_FENCE_RE = re.compile(
    r"(^[ \t]*(```|~~~)[^\r\n]*\r?\n.*?(?:^[ \t]*\2[ \t]*\r?$|\Z)|(`+)(?:(?!\3)[^\r\n])+\3)",
    re.DOTALL | re.MULTILINE,
)
_LEAKED_TOOL_PROTOCOL_RE = re.compile(
    rf"(?:{_DELIM_RE}|</\s*tool_call\s*>|<\s*<?\s*tool_call\b[^><\r\n]{{0,512}}>\s*(?:<|\Z)|</?\s*(?:invoke|parameter)\b[^><\r\n]{{0,512}}>)",
    re.IGNORECASE,
)
_MM_TOOL_OPEN_RE = re.compile(rf"^{_OPEN_TAG}[^>]*>", re.IGNORECASE)
_MM_TOOL_CLOSE_RE = re.compile(_CLOSE_TAG, re.IGNORECASE)
_INVOKE_CLOSE_RE = re.compile(rf"(?:{_DELIM_RE}\s*<?|<\s*)/\s*(?:invoke|tool_call)\s*>", re.IGNORECASE)
_PARAM_CLOSE_RE = re.compile(
    rf"(?:(?:{_DELIM_RE}\s*<?|<\s*)/\s*parameter\s*>|(?=(?:{_DELIM_RE}\s*<?|<\s*)/\s*(?:invoke|tool_call)\s*>))",
    re.IGNORECASE,
)
_BARE_TOOL_CALL_OPEN_RE = re.compile(r"^<\s*<?\s*tool_call\b[^>\r\n]*>", re.IGNORECASE)
_PROTOCOL_BODY_START_RE = re.compile(
    rf"^\s*(?:<\s*(?:invoke|parameter|/tool_call)\b|\{{\s*\"|\[|{_DELIM_RE})",
    re.IGNORECASE,
)
_BARE_INVOKE_OPEN_RE = re.compile(
    r"""^<\s*invoke\b[^>\r\n]*\bname\s*=\s*(?:"[^"\r\n]+"|'[^'\r\n]+')[^>\r\n]*>""",
    re.IGNORECASE,
)
# Observed production glitch: model mixes `<file>` with `<invoke name="...">` as `<invoke name="file>`.
# Strip only the broken opening tag so the actual prose following it is never swallowed.
_MALFORMED_FILE_INVOKE_OPEN_RE = re.compile(r"""^<\s*invoke\s+name\s*=\s*["']file\s*>""", re.IGNORECASE)
_BARE_PARAMETER_OPEN_RE = re.compile(
    r"""^<\s*parameter\b[^>\r\n]*\bname\s*=\s*(?:"[^"\r\n]+"|'[^'\r\n]+')[^>\r\n]*>""",
    re.IGNORECASE,
)
_ORPHAN_CLOSE_RE = re.compile(
    rf"^(?:{_DELIM_RE}\s*<?|<\s*)/\s*(?:tool_call|invoke|parameter)\s*>",
    re.IGNORECASE,
)
# Bounded right-anchored orphan chain preceding `</invoke>` or `</tool_call>`:
# matches 1..8 single-line closing tags (`</edits>`) or attribute-free atomic param tags (`<id>uuid</id>`).
_ORPHAN_UNIT_RE = re.compile(
    r"^(?:</\s*([a-zA-Z_][a-zA-Z0-9_-]{0,31})\s*>|<([a-zA-Z_][a-zA-Z0-9_-]{0,31})>([^<>\r\n]{0,128})</\2\s*>)"
)
_RIGHT_ANCHOR_CLOSE_RE = re.compile(rf"^(?:{_DELIM_RE}\s*<?|<\s*)/\s*(?:invoke|tool_call)\s*>", re.IGNORECASE)
_NON_PARAM_OPEN_TAGS = frozenset({"br", "hr", "img", "input", "meta", "link", "file"})
_MAX_ORPHAN_UNITS = 8
_MAX_ORPHAN_VAL_LEN = 128
_MAX_LT_LOOKAHEAD = 256
_OPEN_TAG_WAIT_CAP = 64

_INLINE_CODE_STOP_RE = re.compile(r"[`\n]")
_PLAIN_STOP_RE = re.compile(r"[`\]<]")
_PLAIN_STOP_NO_BACKTICK_RE = re.compile(r"[\]<]")
_MM_TOOL_OPEN_PREFIXES = (f"{MINIMAX_DELIM}<tool_call>", f"{MINIMAX_DELIM}tool_call>")
_MAX_LOOKAHEAD = 64
_CLOSE_TAIL_KEEP = 32

_PARTIAL_CLOSE_UNIT_RE = re.compile(r"^</\s*[a-zA-Z_]?[a-zA-Z0-9_-]{0,31}\s*$")
_PARTIAL_OPEN_NAME_RE = re.compile(r"^<([a-zA-Z_][a-zA-Z0-9_-]{0,31})?$")
_PARTIAL_OPEN_BODY_RE = re.compile(
    r"^<([a-zA-Z_][a-zA-Z0-9_-]{0,31})>([^<>\r\n]{0,128})(?:<(?:/\s*([a-zA-Z0-9_-]{0,32})\s*)?)?$"
)
_BARE_OPEN_KEYWORDS = ("tool_call", "invoke", "parameter")

SwallowCloseTag = Literal["tool_call", "invoke", "parameter"]


def _iter_code_segments(text: str) -> Iterator[tuple[str, bool]]:
    pos = 0
    for match in CODE_SPAN_OR_FENCE_RE.finditer(text):
        if match.start() > pos:
            yield text[pos : match.start()], False
        yield match.group(0), True
        pos = match.end()
    if pos < len(text):
        yield text[pos:], False


def strip_code_spans(text: str) -> str:
    """Return ``text`` with fenced code blocks and inline backtick spans removed."""
    return "".join(seg for seg, is_code in _iter_code_segments(text) if not is_code)


def contains_leaked_tool_protocol(text: str) -> bool:
    """Check whether ``text`` contains leaked tool-call protocol outside code spans."""
    return bool(text) and any(
        _LEAKED_TOOL_PROTOCOL_RE.search(seg) is not None for seg, is_code in _iter_code_segments(text) if not is_code
    )


def strip_minimax_tool_leaks(text: str, *, on_leak_stripped: Callable[[], None] | None = None) -> str:
    """Strip leaked tool-call blocks, bare delimiters, and orphan protocol fragments outside code spans."""
    if not text or ("]" not in text and "<" not in text):
        return text
    parts: list[str] = []
    for seg, is_code in _iter_code_segments(text):
        if is_code or ("]" not in seg and "<" not in seg):
            parts.append(seg)
            continue
        flt = MiniMaxLeakFilter(on_leak_stripped=on_leak_stripped, _handle_inline_code=False)
        parts.append(flt.feed(seg, at_eof=True))
    return "".join(parts)


def _could_grow_tool_open(buf: str, compact: str) -> bool:
    return len(buf) <= _MAX_LOOKAHEAD and (
        any(p.startswith(compact) for p in _MM_TOOL_OPEN_PREFIXES)
        or (any(compact.startswith(p[:-1]) for p in _MM_TOOL_OPEN_PREFIXES) and ">" not in buf[len(MINIMAX_DELIM) :])
    )


def _match_right_anchored_orphan(buf: str) -> int:
    """Return end index if ``buf`` begins with 1..8 bounded orphan tags immediately ending in ``</invoke>``/``</tool_call>``."""
    pos = 0
    units = 0
    while units < _MAX_ORPHAN_UNITS and pos < len(buf):
        m = _ORPHAN_UNIT_RE.match(buf[pos:])
        if m is None:
            break
        close_tag = m.group(1)
        open_tag = m.group(2)
        if (close_tag is not None and close_tag.lower() in _NON_PARAM_OPEN_TAGS) or (
            open_tag is not None and open_tag.lower() in _NON_PARAM_OPEN_TAGS
        ):
            return 0
        pos += m.end()
        units += 1
        ws_end = pos
        while ws_end < len(buf) and buf[ws_end] in " \t\r\n":
            ws_end += 1
        if "\n\n" in buf[pos:ws_end] or "\r\n\r\n" in buf[pos:ws_end]:
            return 0
        pos = ws_end
        if (close := _RIGHT_ANCHOR_CLOSE_RE.match(buf[pos:])) is not None:
            return pos + close.end()
    return 0


def _could_grow_bare_open_tag(buf: str) -> bool:
    """True when ``buf`` (starting with ``<``) could still grow into a bare tool_call/invoke/parameter open tag."""
    if len(buf) > _MAX_LT_LOOKAHEAD or "\n" in buf or "\r" in buf:
        return False
    if buf == "<":
        return True
    rest = buf[1:]
    if rest.startswith("<"):
        # Allow `<<tool_call...` only; immediately reject `<<书名>>` or `a << 2`.
        after_lt = rest[1:].lstrip(" \t")
        if not after_lt:
            return len(buf) <= _OPEN_TAG_WAIT_CAP
        low = after_lt.lower()
        return "tool_call".startswith(low) or (
            low.startswith("tool_call") and (len(low) == 9 or low[9] in " \t>") and ">" not in after_lt
        )
    after = rest.lstrip(" \t")
    if not after:
        return len(buf) <= 8
    low = after.lower()
    if any(kw.startswith(low) for kw in _BARE_OPEN_KEYWORDS):
        return True
    for kw in _BARE_OPEN_KEYWORDS:
        if low.startswith(kw) and (len(low) == len(kw) or low[len(kw)] in " \t"):
            return ">" not in after
    return False


def _could_grow_orphan_close(buf: str) -> bool:
    if len(buf) > 32 or "\n" in buf or "\r" in buf:
        return False
    compact = re.sub(r"\s+", "", buf).lower()
    return any(close.startswith(compact) for close in ("</tool_call>", "</invoke>", "</parameter>"))


def _could_grow_orphan_chain(buf: str) -> bool:
    """True when ``buf`` (starting with ``<``) could still grow into a right-anchored orphan chain ending in ``</invoke>``/``</tool_call>``."""
    if len(buf) > _MAX_LT_LOOKAHEAD or "\n\n" in buf or "\r\n\r\n" in buf:
        return False
    pos = 0
    units = 0
    while units < _MAX_ORPHAN_UNITS and pos < len(buf):
        m = _ORPHAN_UNIT_RE.match(buf[pos:])
        if m is None:
            break
        close_tag = m.group(1)
        open_tag = m.group(2)
        if (close_tag is not None and close_tag.lower() in _NON_PARAM_OPEN_TAGS) or (
            open_tag is not None and open_tag.lower() in _NON_PARAM_OPEN_TAGS
        ):
            return False
        pos += m.end()
        units += 1
        ws_end = pos
        while ws_end < len(buf) and buf[ws_end] in " \t\r\n":
            ws_end += 1
        if "\n\n" in buf[pos:ws_end] or "\r\n\r\n" in buf[pos:ws_end]:
            return False
        pos = ws_end
        if pos == len(buf):
            return True

    tail = buf[pos:]
    if not tail:
        return units > 0
    if not tail.startswith("<"):
        return False
    if units > 0 and _could_grow_orphan_close(tail):
        return True
    if units >= _MAX_ORPHAN_UNITS:
        return False
    if _PARTIAL_CLOSE_UNIT_RE.match(tail) is not None:
        return True
    if (open_name := _PARTIAL_OPEN_NAME_RE.match(tail)) is not None:
        tag = open_name.group(1)
        return tag is None or tag.lower() not in _NON_PARAM_OPEN_TAGS
    if (open_body := _PARTIAL_OPEN_BODY_RE.match(tail)) is not None:
        tag, _val, closing_prefix = open_body.group(1), open_body.group(2), open_body.group(3)
        if tag.lower() in _NON_PARAM_OPEN_TAGS:
            return False
        if closing_prefix is not None:
            return tag.lower().startswith(closing_prefix.lower())
        return True
    return False


def _consume_post_leak_newlines(rest: str, *, at_start: bool) -> str:
    limit = 2 if at_start else 1
    for _ in range(limit):
        if rest.startswith("\r\n"):
            rest = rest[2:]
        elif rest.startswith("\n"):
            rest = rest[1:]
        else:
            break
    return rest


@dataclass
class MiniMaxLeakFilter:
    """Streaming leaked tool-protocol filter relying on the caller's ``fence_open`` state."""

    swallow_close_tag: SwallowCloseTag | None = None
    in_inline_code: bool = False
    buf: str = ""
    on_leak_stripped: Callable[[], None] | None = field(default=None, repr=False)
    _handle_inline_code: bool = field(default=True, repr=False)

    @property
    def swallowing(self) -> bool:
        return self.swallow_close_tag is not None

    @swallowing.setter
    def swallowing(self, value: bool) -> None:
        self.swallow_close_tag = "tool_call" if value else None

    @property
    def has_pending(self) -> bool:
        return bool(self.buf) or self.swallow_close_tag is not None

    def reset(self) -> None:
        self.swallow_close_tag = None
        self.in_inline_code = False
        self.buf = ""

    def _notify_leak(self) -> None:
        if self.on_leak_stripped is not None:
            self.on_leak_stripped()

    def _close_re(self) -> re.Pattern[str]:
        if self.swallow_close_tag == "invoke":
            return _INVOKE_CLOSE_RE
        if self.swallow_close_tag == "parameter":
            return _PARAM_CLOSE_RE
        return _MM_TOOL_CLOSE_RE

    def feed(
        self, text: str, *, fence_open: bool = False, at_eof: bool = False, project_id: str = "", user_id: str | None = None
    ) -> str:
        buf, self.buf = self.buf + text, ""
        if not buf and not (at_eof and self.swallow_close_tag is not None):
            return ""
        if fence_open and self.swallow_close_tag is None:
            self.in_inline_code = False
            if at_eof:
                self.reset()
            return buf

        plain_stop_re = _PLAIN_STOP_RE if self._handle_inline_code else _PLAIN_STOP_NO_BACKTICK_RE
        out: list[str] = []
        while buf or (at_eof and self.swallow_close_tag is not None):
            if self.swallow_close_tag is not None:
                if (close := self._close_re().search(buf)) is not None:
                    self.swallow_close_tag = None
                    rest = buf[close.end() :]
                    buf = _consume_post_leak_newlines(rest, at_start=not out) if close.end() > close.start() else rest
                    continue
                if at_eof:
                    log_with_context(
                        logger,
                        30,
                        "Dropping an unclosed leaked MiniMax tool_call fragment from conversation",
                        project_id=project_id,
                        user_id=user_id,
                    )
                    self.swallow_close_tag, buf = None, ""
                else:
                    self.buf = buf[-_CLOSE_TAIL_KEEP:]
                break

            stop = (_INLINE_CODE_STOP_RE if self.in_inline_code else plain_stop_re).search(buf)
            if stop is None:
                out.append(buf)
                break
            if stop.start() > 0:
                out.append(buf[: stop.start()])
                buf = buf[stop.start() :]
            if self.in_inline_code:
                self.in_inline_code = False
                out.append(buf[0])
                buf = buf[1:]
                continue
            if self._handle_inline_code and buf[0] == "`":
                run_len = len(buf) - len(buf.lstrip("`"))
                self.in_inline_code = run_len == 1
                out.append(buf[:run_len])
                buf = buf[run_len:]
                continue

            if buf[0] == "]":
                if (open_match := _MM_TOOL_OPEN_RE.match(buf)) is not None:
                    log_with_context(
                        logger,
                        30,
                        "Stripping leaked MiniMax tool_call protocol from conversation",
                        project_id=project_id,
                        user_id=user_id,
                    )
                    self._notify_leak()
                    self.swallow_close_tag, buf = "tool_call", buf[open_match.end() :]
                    continue
                if (orphan_close := _ORPHAN_CLOSE_RE.match(buf)) is not None:
                    log_with_context(
                        logger,
                        30,
                        "Stripping orphan leaked tool_call closing tag from conversation",
                        project_id=project_id,
                        user_id=user_id,
                    )
                    self._notify_leak()
                    buf = _consume_post_leak_newlines(buf[orphan_close.end() :], at_start=not out)
                    continue
                compact = re.sub(r"\s+", "", buf).lower()
                if _could_grow_tool_open(buf, compact):
                    if not at_eof:
                        self.buf = buf
                    elif not compact.startswith(MINIMAX_DELIM):
                        out.append(buf)
                    else:
                        self._notify_leak()
                    break
                if buf.lower().startswith(MINIMAX_DELIM):
                    self._notify_leak()
                    buf = buf[len(MINIMAX_DELIM) :]
                    continue
                out.append("]")
                buf = buf[1:]
                continue

            # buf[0] == "<"
            if (bare_tc := _BARE_TOOL_CALL_OPEN_RE.match(buf)) is not None:
                rest = buf[bare_tc.end() :]
                if not rest.strip() and not at_eof and len(buf) <= _OPEN_TAG_WAIT_CAP:
                    self.buf = buf
                    break
                log_with_context(
                    logger,
                    30,
                    "Stripping bare leaked tool_call protocol from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                if _PROTOCOL_BODY_START_RE.match(rest) is not None:
                    self.swallow_close_tag, buf = "tool_call", rest
                else:
                    # Bare orphan opening tag followed by ordinary prose (e.g. `<<tool_call>\n\n第105章...`):
                    # strip only the tag and preserve the reply.
                    buf = _consume_post_leak_newlines(rest, at_start=not out)
                continue

            if (malformed_file := _MALFORMED_FILE_INVOKE_OPEN_RE.match(buf)) is not None:
                log_with_context(
                    logger,
                    30,
                    "Stripping malformed <invoke name=\"file> tag from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                buf = _consume_post_leak_newlines(buf[malformed_file.end() :], at_start=not out)
                continue

            if (bare_invoke := _BARE_INVOKE_OPEN_RE.match(buf)) is not None:
                log_with_context(
                    logger,
                    30,
                    "Stripping bare leaked <invoke> protocol block from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                self.swallow_close_tag, buf = "invoke", buf[bare_invoke.end() :]
                continue

            if (bare_param := _BARE_PARAMETER_OPEN_RE.match(buf)) is not None:
                log_with_context(
                    logger,
                    30,
                    "Stripping bare leaked <parameter> protocol block from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                self.swallow_close_tag, buf = "parameter", buf[bare_param.end() :]
                continue

            if (orphan_close := _ORPHAN_CLOSE_RE.match(buf)) is not None:
                log_with_context(
                    logger,
                    30,
                    "Stripping orphan leaked tool closing tag from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                buf = _consume_post_leak_newlines(buf[orphan_close.end() :], at_start=not out)
                continue

            if (orphan_end := _match_right_anchored_orphan(buf)) > 0:
                log_with_context(
                    logger,
                    30,
                    "Stripping right-anchored leaked tool protocol tail from conversation",
                    project_id=project_id,
                    user_id=user_id,
                )
                self._notify_leak()
                buf = _consume_post_leak_newlines(buf[orphan_end:], at_start=not out)
                continue

            if not at_eof and (
                _could_grow_bare_open_tag(buf)
                or _could_grow_orphan_close(buf)
                or _could_grow_orphan_chain(buf)
            ):
                self.buf = buf
                break

            # 1-char rollback: never flush the whole buffer so a later `<` or `]` in `buf` is still inspected.
            out.append("<")
            buf = buf[1:]

        if at_eof:
            self.reset()
        return "".join(out)
