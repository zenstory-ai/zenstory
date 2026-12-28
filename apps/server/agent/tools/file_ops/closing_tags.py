"""edit_file 写入值末尾多出来的字段结束标签（``</text>`` / ``</new>`` / ``</file>``）。

模型有时先把字段的结束标签当普通文字写一遍，再给出真正的参数分隔，值的末尾就多出这个标签。这里只按结构
判断：标签名必须是字段自己的名字，且没有任何迹象表明它属于正文；有一处不确定就逐字保留。old / anchor 不处理，
否则作者或模型无法再选中已经留在文件里的标签来删掉它。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from agent.core.protocol_filter import MINIMAX_DELIM

_WRITTEN_KEYS = ("text", "content", "new", "new_text", "newText", "to", "replacement")
_CLOSING_TAG_RE = re.compile(r"</\s*([A-Za-z_][\w-]*)\s*>")
_CODE_FENCE_LINE_RE = re.compile(r"^[ \t\u3000]*(?:```|~~~[ \t]*[A-Za-z])", re.MULTILINE)
_OWN_LINE_RE = re.compile(r"(\r\n|\n|\r)[ \t\u3000]*\Z")


def closing_tag_context(content: str, edits: Any) -> str:
    """判断标签是否属于正文时要看的全部文字：文件正文，加上这次调用各处修改要写入的文字。"""
    items: Iterable[Any] = edits if isinstance(edits, list) else ()
    written = [v for e in items if isinstance(e, dict) for k in _WRITTEN_KEYS if isinstance(v := e.get(k), str)]
    return "\n".join([content, *written])


def _has_opening_tag(context: str, name: str) -> bool:
    return re.search(rf"<\s*{re.escape(name)}\b[^<>]*>", context, re.IGNORECASE) is not None


def strip_stray_closing_tag(
    value: str,
    *,
    edit: dict[str, Any],
    field: str,
    op: str,
    target: str,
    context: str,
) -> tuple[str, str | None]:
    """去掉 ``value`` 末尾多余的结束标签，返回 ``(文字, 标签名)``；不满足条件时原样返回 ``(value, None)``。

    ``field`` 是字段的标准名（``text`` / ``new``），实际传来的别名从 ``edit`` 里取；``target`` 是这处修改的
    old / anchor。结果可能只剩空白，由调用方拒绝，不能当成删除。
    """
    body = value.rstrip()
    names = {field, "file"} | {
        k for k in _WRITTEN_KEYS if isinstance(v := edit.get(k), str) and v.rstrip().endswith(f"</{k}>")
    }
    name = next((n for n in names if body.endswith(f"</{n}>")), None)
    if name is None:
        return value, None
    tag = f"</{name}>"
    before, after = body[: -len(tag)], value[len(body) :]

    # 成对的标签，或原文这里本来就以它结尾：是正文。
    if _has_opening_tag(context, name) or (op == "replace" and target.rstrip().endswith(tag)):
        return value, None
    # 前面还有别的没配对的结束标签或协议分隔符：不是认识的写法，不清一半留一半。
    if before.rstrip().endswith(MINIMAX_DELIM) or any(
        not _has_opening_tag(context, other) for other in set(_CLOSING_TAG_RE.findall(before))
    ):
        return value, None
    # 可能落在代码里：文件或写入文字带代码围栏、行内代码没闭合、插入位置后面紧跟反引号。
    if (
        _CODE_FENCE_LINE_RE.search(context)
        or before.rpartition("\n")[2].count("`") % 2 == 1
        or (target and op in ("replace", "insert_after") and f"{target}`" in context)
    ):
        return value, None

    # 标签独占一行时，它前面的换行也是排版；但写入文字后面还要另起一行时，换行必须保留。
    keep_break = op in ("insert_before", "prepend") or target.rstrip(" \t\u3000").endswith(("\n", "\r"))
    own_line = _OWN_LINE_RE.search(before)
    if own_line is not None:
        return before[: own_line.end(1) if keep_break else own_line.start()], name
    return before + (after if keep_break else ""), name


def closing_tag_only_message(op: str, name: str) -> str:
    hint = '要删除原文请显式传 new=""。' if op == "replace" else "要写入的正文放在 text 字段里。"
    return f"{op} 要写入的文字只有一个结束标签 </{name}>，没有正文内容，没有执行。{hint}"
