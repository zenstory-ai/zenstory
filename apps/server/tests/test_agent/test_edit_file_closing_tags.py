"""edit_file 写入值末尾多出来的字段结束标签：只在结构上确定是残留时去掉，其余逐字保留。"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sqlmodel import Session

from agent.tools.file_ops.edit import EditBatchError, FileEditor
from agent.tools.tool_inputs import EditFileInput
from models import File, Project, User
from services.features.activation_event_service import activation_event_service

pytestmark = pytest.mark.unit

BODY = "　　甲推开门。\n　　乙站起来。\n　　丙没有动。"
PLAIN = "甲推开门。\n乙站起来。"
D = "]<\x5dminimax[>["


@pytest.fixture(autouse=True)
def _silence_activation(monkeypatch):
    monkeypatch.setattr(activation_event_service, "record_ai_write_accepted", lambda *_a, **_kw: None)


@pytest.fixture
def edit(db_session: Session):
    """对一个新文件执行一次或多次 edit_file，返回 (最后一次结果, 保存的正文)。"""
    suffix = uuid4().hex[:8]
    user = User(email=f"tag-{suffix}@example.com", username=f"tag_{suffix}", hashed_password="x", email_verified=True)
    db_session.add(user)
    db_session.commit()
    project = Project(name="Tags", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    editor = FileEditor(db_session, user.id)

    def _edit(content: str, *calls: list[dict[str, Any]], **kwargs: Any) -> tuple[dict[str, Any], str]:
        file = File(project_id=project.id, title="第1章", content=content, file_type="draft")
        db_session.add(file)
        db_session.commit()
        _edit.file_id = file.id
        for edits in calls:
            result = editor.edit_file(id=file.id, edits=edits, **kwargs)
        return result, saved()

    def saved() -> str:
        db_session.expire_all()
        return db_session.get(File, _edit.file_id).content

    _edit.saved = saved
    return _edit


# 每种写入方式：修改本身，以及写入值所在的字段。
OPS = [
    ({"op": "append", "text": "\n　　新段。"}, "text"),
    ({"op": "prepend", "text": "　　新段。\n"}, "text"),
    ({"op": "insert_after", "anchor": "　　甲推开门。", "text": "\n　　新段。"}, "text"),
    ({"op": "insert_before", "anchor": "　　乙站起来。", "text": "　　新段。\n"}, "text"),
    ({"op": "replace", "old": "乙站起来。", "new": "乙笑了。"}, "new"),
    ({"op": "replace", "old": "　　乙站起来。\n", "new": "　　乙笑了。\n"}, "new"),
    ({"op": "append", "content": "\n　　新段。"}, "content"),
    ({"op": "append", "new_text": "\n　　新段。"}, "new_text"),
    ({"op": "replace", "old_text": "乙站起来。", "newText": "乙笑了。"}, "newText"),
    ({"op": "replace", "from": "乙站起来。", "to": "乙笑了。"}, "to"),
    ({"op": "replace", "old": "乙站起来。", "replacement": "乙笑了。"}, "replacement"),
    ({"op": "replace", "paragraph": 2, "old": "站起来", "new": "笑了"}, "new"),
    ({"op": "replace", "paragraph": 2, "new": "　　乙笑了。"}, "new"),
    ({"op": "insert_after", "paragraph": 1, "text": "　　新段。"}, "text"),
    ({"op": "insert_before", "paragraph": 2, "new_text": "　　新段。"}, "new_text"),
]


@pytest.mark.parametrize("tag", ["own", "file"])
@pytest.mark.parametrize("own_line", [False, True])
@pytest.mark.parametrize(("clean", "field"), OPS)
def test_stray_tag_saves_the_same_text_as_a_clean_call(edit, clean, field, own_line, tag):
    _result, expected = edit(BODY, [clean])
    value = clean[field]
    closing = f"</{field if tag == 'own' else 'file'}>"
    dirty_value = value + ("\n" if own_line and not value.endswith("\n") else "") + closing + ("\n" if own_line else "")

    result, saved = edit(BODY, [{**clean, field: dirty_value}])

    assert saved == expected
    assert result["details"][0]["protocol_tag_stripped"] is True


def test_clean_call_has_no_flag(edit):
    result, _saved = edit(BODY, [{"op": "append", "text": "\n　　新段。"}])

    assert "protocol_tag_stripped" not in result["details"][0]


def test_line_break_after_the_tag_still_separates_an_inserted_paragraph(edit):
    _result, saved = edit(
        BODY, [{"op": "insert_before", "anchor": "　　乙站起来。", "text": "　　新段。</text>\n"}]
    )

    assert saved == BODY.replace("　　乙", "　　新段。\n　　乙")


def test_replacing_whole_lines_does_not_join_the_next_line(edit):
    _result, saved = edit(BODY, [{"op": "replace", "old": "　　乙站起来。\n", "new": "　　乙笑了。</new>\n"}])

    assert saved == BODY.replace("乙站起来", "乙笑了")


def test_crlf_file(edit):
    body = BODY.replace("\n", "\r\n")
    _result, saved = edit(body, [{"op": "append", "text": "\r\n　　新段。\r\n</text>"}])

    assert saved == body + "\r\n　　新段。"


def test_wrapped_text_form(edit):
    parsed = EditFileInput.model_validate(
        {"id": str(uuid4()), "edits": [{"op": "replace", "new": {"$text": "乙笑了。\n</new>", "old": "乙站起来。"}}]}
    )
    _result, saved = edit(BODY, parsed.edits)

    assert saved == BODY.replace("乙站起来", "乙笑了")


def test_repeated_appends_do_not_accumulate_even_after_an_older_leftover(edit):
    body = BODY + "\n</text>"
    _result, saved = edit(body, *([{"op": "append", "text": f"\n　　第{n}段。\n</text>"}] for n in "一二三"))

    assert saved == body + "\n　　第一段。\n　　第二段。\n　　第三段。"


@pytest.mark.parametrize("value", ["</new>", "\n</new>", " </file>\n"])
def test_value_with_only_a_tag_is_rejected_not_a_deletion(edit, value):
    bad = {"op": "replace", "old": "乙站起来。", "new": value}
    good = {"op": "replace", "old": "丙没有动。", "new": "丙走了。"}

    with pytest.raises(EditBatchError) as exc:
        edit(BODY, [bad, good])
    assert exc.value.failed_edits[0]["error_type"] == "invalid_edit"
    assert edit.saved() == BODY

    result, saved = edit(BODY, [bad, good], continue_on_error=True)
    assert [f["index"] for f in result["failed_edits"]] == [0]
    assert saved == BODY.replace("丙没有动", "丙走了")


@pytest.mark.parametrize("op", [{"op": "append"}, {"op": "insert_after", "paragraph": 1}])
def test_insert_with_only_a_tag_is_rejected(edit, op):
    with pytest.raises(EditBatchError) as exc:
        edit(BODY, [{**op, "text": "\n</text>"}])

    assert exc.value.failed_edits[0]["error_type"] == "invalid_edit"
    assert edit.saved() == BODY


@pytest.mark.parametrize(
    ("content", "edits", "expected"),
    [
        # 成对的标签：在值里、在文件里、在同一次调用的另一处修改里
        (PLAIN, [{"op": "append", "text": "\n<text>原样</text>"}], PLAIN + "\n<text>原样</text>"),
        (PLAIN, [{"op": "append", "text": '\n<text x="1">原样</text>'}], PLAIN + '\n<text x="1">原样</text>'),
        ("<file>\n一行", [{"op": "append", "text": "\n二行\n</file>"}], "<file>\n一行\n二行\n</file>"),
        (
            "正文",
            [{"op": "append", "text": "\n<text>"}, {"op": "append", "text": "\n</text>"}],
            "正文\n<text>\n</text>",
        ),
        # 原文这里本来就以它结尾
        ("甲</new>\n乙", [{"op": "replace", "old": "甲</new>", "new": "丙</new>"}], "丙</new>\n乙"),
        ("甲</new>\n乙", [{"op": "replace", "paragraph": 1, "new": "丙</new>"}], "丙</new>\n乙"),
        # 不是自己的字段名、不在末尾、或前面还有没配对的标签
        (PLAIN, [{"op": "append", "text": "\n尾</content>"}], PLAIN + "\n尾</content>"),
        (PLAIN, [{"op": "append", "text": "\n标签 </text> 的说明"}], PLAIN + "\n标签 </text> 的说明"),
        (PLAIN, [{"op": "append", "text": "\n尾</old></text>"}], PLAIN + "\n尾</old></text>"),
        (PLAIN, [{"op": "append", "text": "\n尾</text></text>"}], PLAIN + "\n尾</text></text>"),
        (PLAIN, [{"op": "append", "text": f"\n尾{D}</text>"}], PLAIN + f"\n尾{D}</text>"),
        # 代码
        (PLAIN, [{"op": "append", "text": "\n写作 `</text>`"}], PLAIN + "\n写作 `</text>`"),
        ("标签 `</b>` 说明", [{"op": "replace", "old": "</b>", "new": "</new>"}], "标签 `</new>` 说明"),
        ("```xml\n甲\n```", [{"op": "insert_after", "anchor": "甲", "text": "\n</text>"}], "```xml\n甲\n</text>\n```"),
    ],
)
def test_text_that_may_belong_to_the_author_is_kept(edit, content, edits, expected):
    result, saved = edit(content, edits)

    assert saved == expected
    assert all("protocol_tag_stripped" not in d for d in result["details"])


@pytest.mark.parametrize("tag", ["</new>", "</text>"])
def test_a_leftover_can_still_be_selected_and_removed(edit, tag):
    _result, saved = edit(BODY + f"\n{tag}", [{"op": "replace", "old": f"丙没有动。\n{tag}", "new": "丙没有动。"}])

    assert saved == BODY


def test_paragraph_edit_leaves_an_existing_leftover_alone(edit):
    body = BODY.replace("乙站起来。", "乙站起来。</new>")
    _result, saved = edit(body, [{"op": "replace", "paragraph": 2, "old": "乙", "new": "丁</new>"}])

    assert saved == body.replace("乙", "丁")
