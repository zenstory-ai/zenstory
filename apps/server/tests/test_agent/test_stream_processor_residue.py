"""正文里的协议残留：重复的 <file>，以及带 MiniMax 分隔符的参数结束标签尾巴。

每个用例都在每个位置切成两段、并逐字切开各跑一遍：实时文字、保存的正文和切法无关。
"""

import pytest

from agent.core.stream_processor import StreamProcessor

D = "]<\x5dminimax[>["
BODY = "　　雨停了。\n　　她推开门。"


def _run(chunks: list[str]) -> tuple[str, str, bool, str]:
    proc = StreamProcessor()
    proc.start_file_write("file-1")
    live, chat, done = "", "", None
    for result in [*(proc.process_content(c) for c in chunks), None]:
        result = result or proc.finalize_on_stream_end()
        live += result.file_content
        chat += result.conversation_content + result.conversation_content_after_file
        if result.file_complete:
            done = result
    assert done is not None
    assert live == done.final_content
    return done.final_content, live, done.auto_completed, chat


def _run_all_splits(text: str) -> tuple[str, bool, str]:
    whole = _run([text])
    for i in range(1, len(text)):
        assert _run([text[:i], text[i:]]) == whole, i
    assert _run(list(text)) == whole
    return whole[0], whole[2], whole[3]


@pytest.mark.parametrize("ending", ["</file>", ""])
@pytest.mark.parametrize(
    ("raw", "saved"),
    [
        (f"<file>\n<file>\n{BODY}", BODY),
        (f"<file><file>{BODY}", BODY),
        (f"<file>\n\n<file>\n<file>\n{BODY}", BODY),
        (f"{BODY}<file>", BODY),
        (f"{BODY}\n<file>\n", BODY + "\n"),
        (f"{BODY}\n<file>\n<file>\n", BODY + "\n"),
        (f"{BODY}{D}</text>", BODY),
        (f"{BODY}\n{D}</text>\n{D}</invoke>\n{D}</tool_call>\n", BODY + "\n"),
        (f"{BODY}{D}/text>\n</invoke>\n</tool_call>", BODY),
        (f"{BODY}<{D}</text>", BODY + "<"),
        (f"{BODY}{D}</a_rather_long_parameter_name_here>", BODY),
    ],
)
def test_residue_is_neither_streamed_nor_saved(raw, saved, ending):
    text = raw if raw.startswith("<file>") else "<file>" + raw

    content, auto_completed, chat = _run_all_splits(text + ending)

    assert content == saved
    assert auto_completed is (ending == "")
    assert chat == ""


@pytest.mark.parametrize("fragment", ["<", "</fi", "</inv", D, f"{D}</tool"])
def test_residue_cut_off_midway_is_dropped_whole(fragment):
    content, auto_completed, _chat = _run_all_splits(f"<file>{BODY}{D}</text>{fragment}")

    assert content == BODY
    assert auto_completed is True


@pytest.mark.parametrize(
    "body",
    [
        f"{BODY}</text>",
        f"{BODY}\n</content>\n",
        f"{BODY}{D}</text>后面还有正文。",
        f"{BODY}{D}</text>\n</invoke>\n　　后面还有正文。",
        f"{BODY}{D}后面还有正文。",
        f"示例：\n```\n{D}</text>\n```\n",
        f"行内 `{D}</text>` 与 `<file>`",
        f"{BODY}{D}" + "</text>" * 60,
    ],
)
def test_other_text_with_tags_is_kept(body):
    content, _auto_completed, _chat = _run_all_splits(f"<file>{body}</file>")

    assert content == body


def test_prose_after_an_unclosed_tag_at_the_end_of_the_stream_is_kept():
    """标签名只认 ASCII：没写完的 </p 后面直接跟着的中文是正文，不是标签名。"""
    body = f"{BODY}{D}</text>\n</p他没有回头"
    content, _auto_completed, _chat = _run_all_splits(f"<file>{body}")

    assert content == body


def test_file_tag_in_the_middle_keeps_the_existing_escape():
    content, _auto_completed, _chat = _run_all_splits(f"<file>{BODY}\n<file>\n{BODY}</file>")

    assert content == f"{BODY}\n&lt;file&gt;\n{BODY}"


def test_body_with_only_residue_is_blank():
    content, _auto_completed, _chat = _run_all_splits(f"<file><file>\n{D}</text></file>")

    assert content == ""


def test_text_before_a_possible_residue_is_streamed_at_once():
    proc = StreamProcessor()
    proc.start_file_write("file-1")

    assert proc.process_content(f"<file>{BODY}{D}</te").file_content == BODY
