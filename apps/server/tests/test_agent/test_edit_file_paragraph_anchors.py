"""edit_file 按段落号定位、read_files(paragraphs=…)、上下文段落号与未改动全文的重复读取说明（#584）。"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from agent.runtime.guards.repeat_read_guard import RepeatReadGuard
from agent.tools import mcp_tools
from agent.tools.file_ops.content_range import format_paragraph_stats, paragraph_line_spans
from agent.tools.file_ops.edit import EditBatchError, EditFileError, FileEditor
from agent.tools.tool_context import AgentRequestContext
from models import File, FileVersion, Project, User
from services.features.activation_event_service import activation_event_service
from utils.text_metrics import count_words

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _silence_activation(monkeypatch):
    monkeypatch.setattr(activation_event_service, "record_ai_write_accepted", lambda *_a, **_kw: None)


def _parse_mcp(result: dict[str, Any]) -> dict[str, Any]:
    return json.loads(result["content"][0]["text"])


def _make_user_project(db_session: Session, tag: str) -> tuple[User, Project]:
    suffix = uuid4().hex[:8]
    user = User(
        email=f"para-{tag}-{suffix}@example.com",
        username=f"para_{tag}_{suffix}",
        hashed_password="hashed",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    project = Project(name=f"Para {tag} {suffix}", owner_id=user.id, project_type="novel")
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return user, project


def _add_file(db_session: Session, project_id: str, *, title: str, content: str, file_type: str = "draft") -> File:
    f = File(project_id=project_id, title=title, content=content, file_type=file_type)
    db_session.add(f)
    db_session.commit()
    db_session.refresh(f)
    return f


def _saved(db_session: Session, file_id: str) -> str:
    db_session.expire_all()
    return db_session.get(File, file_id).content


def _req_ctx(
    db_session: Session,
    user: User,
    project: Project,
    *,
    snapshots: dict[str, str] | None = None,
    turn_context_ids: frozenset[str] = frozenset(),
) -> AgentRequestContext:
    engine = db_session.get_bind()
    return AgentRequestContext(
        session=None,
        user_id=user.id,
        project_id=project.id,
        session_id=f"sess-{uuid4().hex[:8]}",
        create_session_func=lambda: Session(engine),
        read_snapshots=dict(snapshots or {}),
        current_agent="loop",
        turn_context_marked_file_ids=turn_context_ids,
    )


BODY = (
    "　　第一段，雨下了一夜，青石板路积满了水。\n"
    "\n"
    "　　第二段，老周推门进来，抖了抖伞上的水。\n"
    "\n"
    "　　第三段，他把信放在桌上，一句话也没说。\n"
    "\n"
    "　　第四段，窗外的铜铃响了三声。"
)


# ---------------------------------------------------------------------------
# edit_file: paragraph targeting
# ---------------------------------------------------------------------------


def test_replace_inside_paragraph_needs_only_a_few_unique_words(db_session):
    user, project = _make_user_project(db_session, "sub")
    # 「信」在第三段之外的段落里也出现，段内唯一即可。
    body = BODY.replace("第一段，雨下了一夜", "第一段，信差走后雨下了一夜")
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    editor = FileEditor(db_session, user.id)

    result = editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 3, "old": "信", "new": "那封信"}],
    )

    assert result["mutation_applied"] is True
    assert result["edits_applied"] == 1
    saved = _saved(db_session, chapter.id)
    assert saved == body.replace("他把信放在桌上", "他把那封信放在桌上")
    assert "信差走后" in saved
    [detail] = result["details"]
    assert detail["paragraphs"] == [3]
    assert detail["edit_indices"] == [0]
    windows = result["updated_paragraphs"]["windows"]
    assert result["updated_paragraphs"]["paragraph_count"] == 4
    assert windows[0]["from"] == 2 and windows[0]["to"] == 4
    assert "[P03 · " in windows[0]["text"] and "那封信" in windows[0]["text"]


def test_whole_paragraph_replace_keeps_original_indent_and_delete_removes_separator(db_session):
    user, project = _make_user_project(db_session, "whole")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 2, "new": "老陈推门进来，没有带伞。"}],
    )
    saved = _saved(db_session, chapter.id)
    assert "\n\n　　老陈推门进来，没有带伞。\n\n" in saved
    assert "老周" not in saved

    editor.edit_file(id=chapter.id, edits=[{"op": "replace", "paragraph": 3, "new": ""}])
    saved = _saved(db_session, chapter.id)
    assert "第三段" not in saved
    assert "没有带伞。\n\n　　第四段" in saved

    # 删最后一段：连同它前面的分隔空行一起删，不在文末留空行。
    editor.edit_file(id=chapter.id, edits=[{"op": "replace", "paragraph": 3, "new": ""}])
    saved = _saved(db_session, chapter.id)
    assert saved.endswith("没有带伞。")
    assert len(paragraph_line_spans(saved)) == 2


def test_insert_after_and_before_follow_file_separator_and_indent(db_session):
    user, project = _make_user_project(db_session, "insert")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "insert_after", "paragraph": 2, "text": "他在门口站了很久。"},
            {"op": "insert_before", "paragraph": 1, "text": "　　夜里起了风。"},
            {"op": "insert_after", "paragraph": 4, "text": "铃声停了。\n屋里只剩下雨声。"},
        ],
    )
    assert result["edits_applied"] == 3
    saved = _saved(db_session, chapter.id)
    assert saved.startswith("　　夜里起了风。\n\n　　第一段")
    assert "抖了抖伞上的水。\n\n　　他在门口站了很久。\n\n　　第三段" in saved
    assert saved.endswith("响了三声。\n\n　　铃声停了。\n\n　　屋里只剩下雨声。")


def test_multiple_edits_on_one_paragraph_merge_into_one_commit(db_session):
    user, project = _make_user_project(db_session, "merge")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)
    versions_before = len(db_session.exec(select(FileVersion).where(FileVersion.file_id == chapter.id)).all())

    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "paragraph": 2, "old": "老周", "new": "老陈"},
            {"op": "replace", "paragraph": 2, "old": "伞上的水", "new": "肩上的雨"},
            {"op": "insert_after", "paragraph": 2, "text": "他没有坐下。"},
            # 段落号都按调用前的正文算：第 3 段仍是原来的第三段。
            {"op": "replace", "paragraph": 3, "old": "一句话也没说", "new": "沉默了很久"},
        ],
    )

    assert result["edits_applied"] == 4
    saved = _saved(db_session, chapter.id)
    assert (
        "　　第二段，老陈推门进来，抖了抖肩上的雨。\n\n　　他没有坐下。\n\n　　第三段，他把信放在桌上，沉默了很久。"
        in saved
    )
    versions_after = len(db_session.exec(select(FileVersion).where(FileVersion.file_id == chapter.id)).all())
    # 原稿备份 + 一次 AI 版本：整批一次提交。
    assert versions_after - versions_before <= 2
    # 改动明细按模型原本的每条修改展开（不是合成的整段替换）。
    merged = [d for d in result["details"] if d.get("paragraphs") == [2]]
    assert [d["edit_indices"] for d in merged] == [[0], [1], [2]]
    assert [(d["op"], d.get("old_preview"), d.get("new_preview")) for d in merged[:2]] == [
        ("replace", "老周", "老陈"),
        ("replace", "伞上的水", "肩上的雨"),
    ]
    assert merged[2]["op"] == "insert_after" and merged[2]["text_preview"] == "　　他没有坐下。"


def test_duplicate_paragraph_text_is_resolved_by_position(db_session):
    user, project = _make_user_project(db_session, "dup")
    body = "　　他点点头。\n　　门开了。\n　　他点点头。\n　　门关了。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    editor = FileEditor(db_session, user.id)

    editor.edit_file(id=chapter.id, edits=[{"op": "replace", "paragraph": 3, "new": "他摇了摇头。"}])
    assert _saved(db_session, chapter.id) == "　　他点点头。\n　　门开了。\n　　他摇了摇头。\n　　门关了。"

    editor.edit_file(id=chapter.id, edits=[{"op": "replace", "paragraph": 1, "old": "点点", "new": "轻轻点了点"}])
    assert _saved(db_session, chapter.id).startswith("　　他轻轻点了点头。\n　　门开了。")


def test_out_of_range_and_old_not_in_paragraph_respect_continue_on_error(db_session):
    user, project = _make_user_project(db_session, "errors")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    # continue_on_error=False：任一段落定位失败时整批拒绝，原稿不动。
    with pytest.raises(EditBatchError) as exc_info:
        editor.edit_file(
            id=chapter.id,
            edits=[
                {"op": "replace", "old": "第一段", "new": "首段"},
                {"op": "replace", "paragraph": 9, "new": "不存在"},
            ],
            continue_on_error=False,
        )
    err = exc_info.value
    assert err.error_type == "paragraph_out_of_range"
    [failure] = err.failed_edits
    assert failure["index"] == 1 and failure["paragraph_count"] == 4
    assert "共 4 段" in str(err)
    assert _saved(db_session, chapter.id) == BODY

    # continue_on_error=True：部分失败只跳过出错段落，其余合法修改正常提交并返回 partial_success。
    partial = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "paragraph": 1, "old": "第一段", "new": "首段"},
            {"op": "replace", "paragraph": 9, "new": "不存在"},
            # 「老周」在第二段，不在第三段：不跨段猜测。
            {"op": "replace", "paragraph": 3, "old": "老周", "new": "老陈"},
        ],
        continue_on_error=True,
    )
    assert partial["mutation_applied"] is True
    assert partial["edits_applied"] == 1
    assert partial["partial_success"] is True
    assert partial["all_failed"] is False
    assert [f["index"] for f in partial["failed_edits"]] == [1, 2]
    assert partial["failed_edits"][0]["error_type"] == "paragraph_out_of_range"
    assert partial["failed_edits"][1]["error_type"] == "old_not_in_paragraph"
    assert partial["failed_edits"][1]["paragraph"] == 3
    assert partial["failed_edits"][1]["paragraph_text"] == "　　第三段，他把信放在桌上，一句话也没说。"
    assert "首段" in _saved(db_session, chapter.id)

    # continue_on_error=True 但整批全失败：不提交，返回 all_failed=True 且文件不变。
    before_all_fail = _saved(db_session, chapter.id)
    all_fail = editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 3, "old": "老周", "new": "老陈"}],
        continue_on_error=True,
    )
    assert all_fail["mutation_applied"] is False
    assert all_fail["edits_applied"] == 0
    assert all_fail["all_failed"] is True
    [failure] = all_fail["failed_edits"]
    assert failure["error_type"] == "old_not_in_paragraph"
    assert failure["paragraph"] == 3
    assert failure["paragraph_text"] == "　　第三段，他把信放在桌上，一句话也没说。"
    assert _saved(db_session, chapter.id) == before_all_fail


def test_ambiguous_old_inside_paragraph_needs_occurrence(db_session):
    user, project = _make_user_project(db_session, "amb")
    body = "　　他说好，又说好。\n　　门开了。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    editor = FileEditor(db_session, user.id)

    with pytest.raises(EditFileError) as exc_info:
        editor.edit_file(id=chapter.id, edits=[{"op": "replace", "paragraph": 1, "old": "好", "new": "行"}])
    assert exc_info.value.error_type == "anchor_ambiguous"

    editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 1, "old": "好", "new": "行", "occurrence": 2}],
    )
    assert _saved(db_session, chapter.id) == "　　他说好，又说行。\n　　门开了。"


def test_leaked_paragraph_markers_are_stripped_from_old_and_new(db_session):
    user, project = _make_user_project(db_session, "marker")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)
    p2 = "　　第二段，老周推门进来，抖了抖伞上的水。"
    marker = f"[P02 · {count_words(p2)}字] "

    editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "paragraph": 2, "old": f"{marker}{p2}", "new": f"{marker}　　第二段，老陈推门进来。"},
            {"op": "insert_after", "paragraph": 4, "text": "[P05 · 4字] 雨停了。"},
        ],
    )
    saved = _saved(db_session, chapter.id)
    assert "[P0" not in saved
    assert "　　第二段，老陈推门进来。" in saved
    assert saved.endswith("　　雨停了。")


def test_paragraph_edits_mix_with_plain_edits_and_crlf_files(db_session):
    user, project = _make_user_project(db_session, "mixed")
    body = "第一段。\r\n\r\n第二段。\r\n\r\n第三段。"
    chapter = _add_file(db_session, project.id, title="笔记", content=body, file_type="document")
    editor = FileEditor(db_session, user.id)

    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "old": "第一段。", "new": "开头。"},
            {"op": "insert_after", "paragraph": 2, "text": "新的一段。"},
            {"op": "replace", "paragraph": 3, "new": ""},
        ],
    )
    assert result["edits_applied"] == 3
    assert _saved(db_session, chapter.id) == "开头。\r\n\r\n第二段。\r\n\r\n新的一段。"


def test_body_guards_still_apply_to_paragraph_edits(db_session):
    user, project = _make_user_project(db_session, "guards")
    long_paragraph = "　　" + "他沿着河岸一直往下游走，" * 10 + "直到看见那座废弃的渡口。"
    body = f"{long_paragraph}\n\n　　天快黑了。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    editor = FileEditor(db_session, user.id)

    with pytest.raises(EditFileError) as exc_info:
        editor.edit_file(
            id=chapter.id,
            edits=[{"op": "insert_after", "paragraph": 2, "text": long_paragraph}],
            body_guards=True,
        )
    assert exc_info.value.error_type == "duplicated_paragraph"
    assert _saved(db_session, chapter.id) == body

    single = _add_file(db_session, project.id, title="第2章", content="　　只有一段正文，写得很短。")
    # 只改段内几个字不是整份替换：body_guards 看的是模型原本的段内 old/new。
    editor.edit_file(
        id=single.id,
        edits=[{"op": "replace", "paragraph": 1, "old": "很短", "new": "不长"}],
        body_guards=True,
    )
    assert _saved(db_session, single.id) == "　　只有一段正文，写得不长。"


@pytest.mark.asyncio
async def test_stale_content_and_unseen_file_rules_through_the_tool(db_session):
    user, project = _make_user_project(db_session, "stale")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)

    # 模型看到的是旧稿，作者之后又改了：段落号定位同样拒绝。
    req_ctx = _req_ctx(db_session, user, project, snapshots={chapter.id: BODY.replace("老周", "老王")})
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 2, "new": "改写。"}]},
            request_context=req_ctx,
        )
    )
    assert res["status"] == "error" and res["error_type"] == "stale_content"
    assert _saved(db_session, chapter.id) == BODY

    # 本请求没看过这个文件：不抄原文的整段改写被拒绝，带 old 的段内修改照常按逐字核对执行。
    fresh = _req_ctx(db_session, user, project)
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 2, "new": "改写。"}]},
            request_context=fresh,
        )
    )
    assert res["status"] == "error" and res["error_type"] == "paragraph_not_read"
    assert "paragraphs=" in res["error"]
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 2, "old": "老周", "new": "老陈"}]},
            request_context=fresh,
        )
    )
    assert res["status"] == "success"
    assert "updated_paragraphs" in res["data"]
    assert "老陈推门" in _saved(db_session, chapter.id)


@pytest.mark.asyncio
async def test_paragraph_range_read_unlocks_whole_paragraph_edit(db_session):
    user, project = _make_user_project(db_session, "range-edit")
    body = f"{BODY}\n\n　　第五段，雨又下了起来。\n\n　　第六段，没有人再说话。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    req_ctx = _req_ctx(db_session, user, project)

    read = _parse_mcp(await mcp_tools.read_files({"ids": [chapter.id], "paragraphs": "3-4"}, request_context=req_ctx))
    assert read["status"] == "success"
    req_ctx.promote_pending_reads()

    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 3, "new": "他把信推了回去。"}]},
            request_context=req_ctx,
        )
    )
    assert res["status"] == "success"
    assert "　　他把信推了回去。" in _saved(db_session, chapter.id)
    assert [(w["from"], w["to"]) for w in res["data"]["updated_paragraphs"]["windows"]] == [(2, 4)]
    # 第 6 段既没读过、也没在 updated_paragraphs 里展示过：仍然拒绝不抄原文的整段改写。
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 6, "new": "铃不响了。"}]},
            request_context=req_ctx,
        )
    )
    assert res["status"] == "error"
    assert res["error_type"] == "paragraph_not_read"
    assert 'paragraphs="6-6"' in res["error"]
    assert "第六段，没有人再说话。" in _saved(db_session, chapter.id)


@pytest.mark.asyncio
async def test_paragraphs_shown_in_updated_paragraphs_count_as_seen(db_session):
    user, project = _make_user_project(db_session, "shown")
    body = "　　甲。\n\n　　乙。\n\n　　丙。\n\n　　丁。\n\n　　戊。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    # 本请求从没读过这个文件：第一次只能带 old 逐字核对。
    req_ctx = _req_ctx(db_session, user, project)

    first = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 2, "old": "乙", "new": "乙乙"}]},
            request_context=req_ctx,
        )
    )
    assert first["status"] == "success"
    assert [(w["from"], w["to"]) for w in first["data"]["updated_paragraphs"]["windows"]] == [(1, 3)]

    # 结果里展示过的相邻段落（以及刚改的这一段）可以直接整段改写，不用先重读。
    for number, text in ((3, "新丙。"), (2, "新乙。")):
        res = _parse_mcp(
            await mcp_tools.edit_file(
                {"id": chapter.id, "edits": [{"op": "replace", "paragraph": number, "new": text}]},
                request_context=req_ctx,
            )
        )
        assert res["status"] == "success", res
    assert _saved(db_session, chapter.id) == "　　甲。\n\n　　新乙。\n\n　　新丙。\n\n　　丁。\n\n　　戊。"

    # 从没展示过的第 5 段仍然拒绝。
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 5, "new": "新戊。"}]},
            request_context=req_ctx,
        )
    )
    assert res["status"] == "error" and res["error_type"] == "paragraph_not_read"
    assert _saved(db_session, chapter.id).endswith("　　戊。")

    # 范围读取后把一段改成两段：结果展示到新的第 4 段，它同样可以直接整段改写。
    other = _add_file(db_session, project.id, title="第2章", content=body)
    range_ctx = _req_ctx(db_session, user, project)
    await mcp_tools.read_files({"ids": [other.id], "paragraphs": "2-2"}, request_context=range_ctx)
    range_ctx.promote_pending_reads()
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": other.id, "edits": [{"op": "replace", "paragraph": 2, "new": "乙一。\n乙二。"}]},
            request_context=range_ctx,
        )
    )
    assert res["status"] == "success"
    assert [(w["from"], w["to"]) for w in res["data"]["updated_paragraphs"]["windows"]] == [(1, 4)]
    res = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": other.id, "edits": [{"op": "replace", "paragraph": 4, "new": "新丙。"}]},
            request_context=range_ctx,
        )
    )
    assert res["status"] == "success", res
    assert _saved(db_session, other.id) == "　　甲。\n\n　　乙一。\n\n　　乙二。\n\n　　新丙。\n\n　　丁。\n\n　　戊。"


def test_mixed_batch_keeps_array_order_for_plain_edits(db_session):
    user, project = _make_user_project(db_session, "order")
    body = "A他说\n\nB他说\n\nC他说"
    chapter = _add_file(db_session, project.id, title="笔记", content=body, file_type="document")
    editor = FileEditor(db_session, user.id)

    # 第一条先执行（按数组顺序）：第 2 处「他说」是 B 段的；之后再删第 1 段。
    editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "old": "他说", "new": "她说", "occurrence": 2},
            {"op": "replace", "paragraph": 1, "new": ""},
        ],
    )
    assert _saved(db_session, chapter.id) == "B她说\n\nC他说"

    # 段落修改排在前面时同样按数组顺序：先删第 1 段，后面的 occurrence 按删完的正文数。
    other = _add_file(db_session, project.id, title="笔记2", content=body, file_type="document")
    editor.edit_file(
        id=other.id,
        edits=[
            {"op": "replace", "paragraph": 1, "new": ""},
            {"op": "replace", "old": "他说", "new": "她说", "occurrence": 2},
        ],
    )
    assert _saved(db_session, other.id) == "B他说\n\nC她说"

    # 前面的普通修改已经改到了段落修改要动的那一段：不猜位置，整批不执行。
    third = _add_file(db_session, project.id, title="笔记3", content=body, file_type="document")
    with pytest.raises(EditBatchError) as exc_info:
        editor.edit_file(
            id=third.id,
            edits=[
                {"op": "replace", "old": "B他", "new": "B她"},
                {"op": "replace", "paragraph": 2, "new": "B走了"},
            ],
        )
    assert exc_info.value.error_type == "invalid_edit"
    assert "第 2 段" in str(exc_info.value)
    assert _saved(db_session, third.id) == body


def test_text_written_on_a_paragraph_edge_earlier_in_the_call_is_not_moved(db_session):
    user, project = _make_user_project(db_session, "edge")
    editor = FileEditor(db_session, user.id)
    tail_insert = {"op": "insert_after", "anchor": "抖了抖伞上的水。", "text": "他叹了口气。"}
    new_paragraph = {"op": "insert_after", "paragraph": 2, "text": "新的一段。"}

    # 段落修改在后：前面那句已经接在第二段段尾，按调用前段落号的整段替换会把它挤到新段落后面。不猜，整批不执行。
    first = _add_file(db_session, project.id, title="第1章", content=BODY)
    with pytest.raises(EditBatchError) as exc_info:
        editor.edit_file(id=first.id, edits=[tail_insert, new_paragraph])
    assert exc_info.value.error_type == "invalid_edit"
    assert "第 2 段" in str(exc_info.value)
    assert _saved(db_session, first.id) == BODY

    # 段落修改在前：照常执行，那句仍接在第二段段尾。
    second = _add_file(db_session, project.id, title="第2章", content=BODY)
    editor.edit_file(id=second.id, edits=[new_paragraph, tail_insert])
    assert "抖了抖伞上的水。他叹了口气。\n\n　　新的一段。\n\n　　第三段" in _saved(db_session, second.id)

    # 删到文末：前面接在最后一段段尾的那句不能被挂到前一段上。
    third = _add_file(db_session, project.id, title="第3章", content=BODY)
    with pytest.raises(EditBatchError):
        editor.edit_file(
            id=third.id,
            edits=[
                {"op": "insert_after", "anchor": "铜铃响了三声。", "text": "他叹了口气。"},
                {"op": "replace", "paragraph": 4, "new": ""},
            ],
        )
    assert _saved(db_session, third.id) == BODY


def test_separate_paragraph_written_next_to_a_target_paragraph_still_composes(db_session):
    user, project = _make_user_project(db_session, "edge-ok")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    # 文末另起一段（自成一行）与改写最后一段互不干扰，顺序在前也照常执行。
    editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "append", "text": "　　尾声。"},
            {"op": "replace", "paragraph": 4, "new": "窗外的铜铃不响了。"},
        ],
    )
    saved = _saved(db_session, chapter.id)
    assert saved.endswith("　　窗外的铜铃不响了。\n\n　　尾声。")
    assert "响了三声" not in saved


def test_adjacent_paragraph_edits_compose_in_either_order(db_session):
    user, project = _make_user_project(db_session, "adjacent")
    editor = FileEditor(db_session, user.id)
    delete_second = {"op": "replace", "paragraph": 2, "new": ""}
    before_third = {"op": "insert_before", "paragraph": 3, "text": "新的一段。"}
    delete_last = {"op": "replace", "paragraph": 4, "new": ""}
    in_third = {"op": "replace", "paragraph": 3, "old": "信", "new": "那封信"}
    spans = paragraph_line_spans(BODY)
    p1, p3, p4 = (BODY[s:e] for s, e in (spans[0], spans[2], spans[3]))

    # 同一次调用里的段落修改按调用前正文一起排好：删段的区间紧挨着下一段，不算碰到它。
    for n, edits in enumerate(([delete_second, before_third], [before_third, delete_second])):
        chapter = _add_file(db_session, project.id, title=f"第{n}章", content=BODY)
        editor.edit_file(id=chapter.id, edits=edits)
        assert _saved(db_session, chapter.id) == f"{p1}\n\n　　新的一段。\n\n{p3}\n\n{p4}"
    for n, edits in enumerate(([delete_last, in_third], [in_third, delete_last])):
        chapter = _add_file(db_session, project.id, title=f"第{n + 2}章", content=BODY)
        editor.edit_file(id=chapter.id, edits=edits)
        assert _saved(db_session, chapter.id) == BODY[: spans[2][1]].replace("把信", "把那封信")


def test_forged_internal_paragraph_fields_are_ignored(db_session):
    user, project = _make_user_project(db_session, "forged")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)
    # 「了」第 1 处在第一段（下了一夜），第 3 处在第二段（抖了抖）。
    third_hit = [i for i, ch in enumerate(BODY) if ch == "了"][2]
    assert BODY[third_hit - 1 : third_hit + 2] == "抖了抖"

    # 模型传来的修改带着内部字段：不能冒充合成修改，改写 occurrence、body_guards 视图或改动明细。
    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "paragraph": 4, "old": "铜铃", "new": "风铃"},
            {
                "op": "replace",
                "old": "了",
                "new": "过",
                "occurrence": 1,
                "_paragraph_target": {
                    "span": [third_hit, third_hit + 1],
                    "core": [third_hit, third_hit + 1],
                    "guard_edits": [],
                    "details": [{"op": "replace", "edit_indices": [1]}],
                    "paragraphs": [2],
                },
            },
        ],
    )
    assert _saved(db_session, chapter.id) == BODY.replace("下了一夜", "下过一夜").replace("铜铃", "风铃")
    assert [(d["old_preview"], d["new_preview"]) for d in result["details"]] == [("铜铃", "风铃"), ("了", "过")]


def test_unseen_paragraph_old_must_be_unique_in_the_whole_file(db_session):
    user, project = _make_user_project(db_session, "unseen")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    # 本请求没看过这个文件：段落号可能来自更早的轮次，「了」在全文多处出现，不能只凭段落号定位。
    with pytest.raises(EditBatchError) as exc_info:
        editor.edit_file(
            id=chapter.id,
            edits=[{"op": "replace", "paragraph": 2, "old": "了", "new": "过"}],
            exact_only=True,
        )
    assert exc_info.value.error_type == "anchor_ambiguous"
    assert 'paragraphs="2-2"' in str(exc_info.value)
    assert _saved(db_session, chapter.id) == BODY

    # anchor 同样要求全文唯一。
    with pytest.raises(EditBatchError) as exc_info:
        editor.edit_file(
            id=chapter.id,
            edits=[{"op": "insert_after", "paragraph": 2, "anchor": "水。", "text": "新段。"}],
            exact_only=True,
        )
    assert exc_info.value.error_type == "anchor_ambiguous"

    # 看过这一段时只要求段内唯一。
    spans = paragraph_line_spans(BODY)
    editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 2, "old": "了", "new": "过"}],
        exact_only=True,
        seen_spans=[spans[1]],
    )
    assert _saved(db_session, chapter.id) == BODY.replace("抖了抖", "抖过抖")


def test_crlf_file_paragraph_sub_edit_new_line_breaks_follow_the_file(db_session):
    user, project = _make_user_project(db_session, "crlf-sub")
    body = BODY.replace("\n", "\r\n")
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    editor = FileEditor(db_session, user.id)

    editor.edit_file(
        id=chapter.id,
        edits=[{"op": "replace", "paragraph": 3, "old": "他把信放在桌上，", "new": "他把信放在桌上。\n\n　　"}],
    )
    saved = _saved(db_session, chapter.id)
    assert "他把信放在桌上。\r\n\r\n　　一句话也没说" in saved
    assert "\n" not in saved.replace("\r\n", "")


def test_paragraph_insert_details_show_only_the_inserted_text(db_session):
    user, project = _make_user_project(db_session, "details")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "insert_after", "paragraph": 1, "text": "新段。"},
            {"op": "replace", "paragraph": 2, "old": "老周", "new": "老陈"},
        ],
    )
    first, second = result["details"]
    assert first["op"] == "insert_after"
    assert first["anchor_preview"] == "　　第一段，雨下了一夜，青石板路积满了水。"
    assert first["text_preview"] == "　　新段。" and first["new_preview"] == "　　新段。"
    assert "old_preview" not in first
    assert (second["op"], second["old_preview"], second["new_preview"]) == ("replace", "老周", "老陈")
    assert result["edits_applied"] == 2


def test_without_paragraph_behaviour_is_unchanged(db_session):
    user, project = _make_user_project(db_session, "plain")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)
    result = editor.edit_file(id=chapter.id, edits=[{"op": "replace", "old": "老周", "new": "老陈"}])
    assert "updated_paragraphs" not in result
    assert "paragraphs" not in result["details"][0]
    assert _saved(db_session, chapter.id) == BODY.replace("老周", "老陈")


# ---------------------------------------------------------------------------
# read_files(paragraphs="a-b")
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_files_paragraph_range_uses_global_numbers_and_records_range_snapshot(db_session):
    user, project = _make_user_project(db_session, "read")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(db_session, user, project)

    res = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "2-3"}, request_context=req_ctx))
    [row] = res["data"]
    assert row["paragraph_range"] == {"from": 2, "to": 3}
    assert row["paragraph_count"] == 4
    assert row["content_partial"] is True
    spans = paragraph_line_spans(BODY)
    expected, _ = format_paragraph_stats(BODY[spans[1][0] : spans[2][1]], start_paragraph=2)
    assert row["content"] == expected
    assert row["content"].startswith("[P02 · ")
    req_ctx.promote_pending_reads()
    assert req_ctx.read_snapshot(chapter.id) == BODY
    assert req_ctx.has_seen_file(chapter.id) is False
    assert req_ctx.seen_file_spans(chapter.id) == [(spans[1][0], spans[2][1])]

    whole = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "1-99"}, request_context=req_ctx))
    [row] = whole["data"]
    assert row["content_partial"] is False and row["paragraph_range"] == {"from": 1, "to": 4}
    req_ctx.promote_pending_reads()
    assert req_ctx.has_seen_file(chapter.id) is True


@pytest.mark.asyncio
async def test_read_files_paragraph_range_errors(db_session):
    user, project = _make_user_project(db_session, "read-err")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    other = _add_file(db_session, project.id, title="第2章", content="正文。")
    req_ctx = _req_ctx(db_session, user, project)

    out = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "7-9"}, request_context=req_ctx))
    assert out["status"] == "error" and out["error_type"] == "paragraph_out_of_range"
    assert out["paragraph_count"] == 4

    multi = _parse_mcp(
        await mcp_tools.read_files({"ids": [chapter.id, other.id], "paragraphs": "1-2"}, request_context=req_ctx)
    )
    assert multi["status"] == "error" and multi["error_type"] == "invalid_read_range"

    mixed = _parse_mcp(
        await mcp_tools.read_files({"id": chapter.id, "paragraphs": "1-2", "tail_chars": 10}, request_context=req_ctx)
    )
    assert mixed["error_type"] == "invalid_read_range"

    bad = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "三到五"}, request_context=req_ctx))
    assert bad["error_type"] == "invalid_read_range"


# ---------------------------------------------------------------------------
# RepeatReadGuard: paragraph keys and unchanged turn-context full text
# ---------------------------------------------------------------------------


def _read_output(row: dict[str, Any]) -> str:
    return json.dumps({"status": "success", "data": [row]}, ensure_ascii=False)


def test_unchanged_turn_context_file_reread_returns_short_note(db_session):
    user, project = _make_user_project(db_session, "guard")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(
        db_session,
        user,
        project,
        snapshots={chapter.id: BODY},
        turn_context_ids=frozenset({chapter.id}),
    )
    guard = RepeatReadGuard(request_context=req_ctx)
    args = json.dumps({"ids": [chapter.id]})
    plan = guard.plan("read_files", args)
    out = json.loads(
        guard.observe("read_files", plan, _read_output({"id": chapter.id, "title": "第1章", "content": BODY}))
    )
    [row] = out["data"]
    assert row["content_omitted"] is True and row["unchanged_since_turn_context"] is True
    assert "content" not in row and row["paragraph_count"] == 4
    assert "paragraphs=" in out["read_hint"]

    # 段落范围读取不受影响，且与全文读取各有各的计数键。
    p_plan = guard.plan("read_files", json.dumps({"ids": [chapter.id], "paragraphs": "2-3"}))
    assert p_plan.read_key == ("query_files", chapter.id, "full:paragraphs:2-3")
    partial_row = {"id": chapter.id, "title": "第1章", "content": "[P02 · 1字] x", "content_partial": True}
    p_out = guard.observe("read_files", p_plan, _read_output(partial_row))
    assert json.loads(p_out)["data"][0]["content"] == "[P02 · 1字] x"

    # 读到的正文与上下文那份不同（作者生成期间改过）：照常返回全文。
    changed = BODY.replace("老周", "老陈")
    plan = guard.plan("read_files", args)
    out = json.loads(
        guard.observe("read_files", plan, _read_output({"id": chapter.id, "title": "第1章", "content": changed}))
    )
    assert out["data"][0]["content"] == changed


def test_paragraph_stats_reread_of_turn_context_file_is_returned_in_full(db_session):
    user, project = _make_user_project(db_session, "guard-ps")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(
        db_session,
        user,
        project,
        snapshots={chapter.id: BODY},
        turn_context_ids=frozenset({chapter.id}),
    )
    guard = RepeatReadGuard(request_context=req_ctx)
    # 明确要带段落号的那一份：照常返回，不回「上下文已给出」的说明。
    plan = guard.plan("read_files", json.dumps({"ids": [chapter.id], "show_paragraph_stats": True}))
    from services.features.file_version_service import content_sha256

    annotated, _ = format_paragraph_stats(BODY)
    row = {
        "id": chapter.id,
        "title": "第1章",
        "content": annotated,
        "paragraph_stats_annotated": True,
        "raw_content_sha256": content_sha256(BODY),
    }
    output = _read_output(row)
    out = json.loads(guard.observe("read_files", plan, output))
    assert out["data"][0]["content"] == annotated
    assert "content_omitted" not in out["data"][0]


def test_turn_context_file_written_this_request_reads_in_full(db_session):
    user, project = _make_user_project(db_session, "guard-w")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(
        db_session,
        user,
        project,
        snapshots={chapter.id: BODY},
        turn_context_ids=frozenset({chapter.id}),
    )
    req_ctx.record_written_snapshot(chapter.id, BODY)
    guard = RepeatReadGuard(request_context=req_ctx)
    plan = guard.plan("read_files", json.dumps({"ids": [chapter.id]}))
    output = _read_output({"id": chapter.id, "title": "第1章", "content": BODY})
    assert json.loads(guard.observe("read_files", plan, output))["data"][0]["content"] == BODY

    # 不在本轮上下文全文里的文件：照常返回。
    other_ctx = _req_ctx(db_session, user, project, snapshots={chapter.id: BODY})
    other_guard = RepeatReadGuard(request_context=other_ctx)
    plan = other_guard.plan("read_files", json.dumps({"ids": [chapter.id]}))
    assert other_guard.observe("read_files", plan, output) == output


# ---------------------------------------------------------------------------
# <turn_context> full bodies carry paragraph markers
# ---------------------------------------------------------------------------


def test_turn_context_full_bodies_carry_paragraph_markers_but_snapshots_stay_raw(db_session):
    from agent.loop.turn_context import build_loop_turn_context

    user, project = _make_user_project(db_session, "ctx")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)

    turn = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={"current_file_id": chapter.id},
        language="zh",
        author_message="改一下第二段",
    )
    annotated, _ = format_paragraph_stats(BODY)
    assert annotated in turn.text
    assert "[P01 · " in turn.text and "paragraph=段落号" in turn.text
    assert turn.read_snapshots[chapter.id] == BODY
    assert turn.marked_full_text_file_ids == {chapter.id}


LONG_BODY = "\n\n".join(f"　　第{n}段，{'雨一直下，街上没有人。' * 3}" for n in range(1, 21))


def test_turn_context_fingerprints_and_warm_dedup_use_the_raw_body(db_session):
    import hashlib

    from agent.loop.turn_context import build_loop_turn_context

    assert len(LONG_BODY) >= 500  # 进入温缓存去重的最小长度
    user, project = _make_user_project(db_session, "ctx-fp")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    kwargs = {
        "project_id": project.id,
        "user_id": user.id,
        "metadata": {"current_file_id": chapter.id},
        "language": "zh",
    }

    first = build_loop_turn_context(db_session, **kwargs)
    raw_hash = hashlib.sha256(LONG_BODY.encode("utf-8")).hexdigest()
    # 指纹按未标注的原文计算：发布前存下的指纹仍然对得上。
    assert first.context_fingerprints["_current_full_file_hashes"] == {chapter.id: raw_hash}
    assert "[P01 · " in first.text

    second = build_loop_turn_context(
        db_session, **kwargs, prior_context_fingerprints={"full_file_hashes": {chapter.id: raw_hash}}
    )
    # 去重成「与前文一致」指针：正文不重发；前文那份不一定带段落号（可能是普通 read_files 的结果），
    # 不算本轮发过带段落号的全文，再读时照常返回。压缩兜底的 full_text 带段落号。
    assert "与本会话近期上下文中已提供的全文一致" in second.text
    assert "[P01 · " not in second.text
    assert second.marked_full_text_file_ids == set()
    assert "[P01 · " in second.full_text and "[P20 · " in second.full_text
    assert second.read_snapshots[chapter.id] == LONG_BODY


def test_turn_context_budget_counts_paragraph_markers(db_session, monkeypatch):
    import config.agent_runtime as agent_runtime
    from agent.context import get_context_assembler
    from agent.context.budget import TokenBudget
    from agent.loop.history import estimate_provider_text_tokens
    from agent.loop.turn_context import build_loop_turn_context

    user, project = _make_user_project(db_session, "ctx-budget")
    # 很多短行（对白 / 大纲条目）：段落号标注的开销占比最大。
    body = "\n".join(f"他说：好。{n}" for n in range(400))
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    assembler = get_context_assembler()
    raw_item = assembler.file_to_context_item(chapter, is_focus=True)
    raw_tokens = TokenBudget(
        max_tokens=10**9,
        item_overhead=assembler.item_render_overhead_tokens,
        token_estimator=estimate_provider_text_tokens,
    ).estimate_item_tokens(raw_item)
    annotated, _ = format_paragraph_stats(body)
    marker_tokens = estimate_provider_text_tokens(annotated) - estimate_provider_text_tokens(body)
    assert marker_tokens > 300
    # 原文刚好放得下，加上段落号就放不下。
    limit = raw_tokens + 150
    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TURN_CONTEXT_MAX_TOKENS", limit)

    turn = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={"current_file_id": chapter.id},
        language="zh",
    )
    [item] = turn.items
    assert item["metadata"].get("truncated") is True
    assert "[P01 · " not in turn.text
    assert turn.marked_full_text_file_ids == set()

    # 放得下标注时照常给带段落号的全文。
    monkeypatch.setattr(agent_runtime, "AGENT_LOOP_TURN_CONTEXT_MAX_TOKENS", raw_tokens + marker_tokens + 200)
    turn = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={"current_file_id": chapter.id},
        language="zh",
    )
    assert "[P01 · " in turn.text and "[P400 · " in turn.text
    assert turn.marked_full_text_file_ids == {chapter.id}


def test_character_card_profile_lines_are_not_numbered(db_session):
    from agent.loop.turn_context import build_loop_turn_context

    user, project = _make_user_project(db_session, "ctx-char")
    card = File(
        project_id=project.id,
        title="林青",
        content="　　沉默寡言。\n\n　　擅长弓箭。",
        file_type="character",
        file_metadata=json.dumps({"role": "主角", "age": "17"}, ensure_ascii=False),
    )
    db_session.add(card)
    db_session.commit()
    db_session.refresh(card)

    turn = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={"current_file_id": card.id},
        language="zh",
    )
    # 角色卡正文混有元数据拼出的「角色 / 年龄」行，编号会和 edit_file 按存储原文数的段落号对不上：不标注。
    assert "角色: 主角" in turn.text
    assert "[P0" not in turn.text


def test_top_level_single_edit_keeps_paragraph(db_session):
    from agent.tools.tool_inputs import EditFileInput

    parsed = EditFileInput.model_validate({"id": "f1", "old": "信", "new": "那封信", "paragraph": 3})
    [item] = parsed.edits
    assert item["paragraph"] == 3 and item["old"] == "信"



def test_continue_on_error_reports_every_merged_paragraph_edit_that_was_skipped(db_session):
    user, project = _make_user_project(db_session, "merged-fail")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    # edits[1] 与 edits[3] 合成第二段的一条修改；edits[0] 先改到了第二段，这条合成修改对不准原位置。
    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "old": "推门进来", "new": "走进来"},
            {"op": "replace", "paragraph": 2, "old": "老周", "new": "老陈"},
            {"op": "insert_after", "paragraph": 3, "text": "他叹了口气。"},
            {"op": "replace", "paragraph": 2, "old": "伞上的水", "new": "肩上的雨"},
        ],
        continue_on_error=True,
    )

    saved = _saved(db_session, chapter.id)
    assert "老周走进来，抖了抖伞上的水" in saved
    assert saved.count("他叹了口气。") == 1
    assert result["partial_success"] is True
    failed = sorted(result["failed_edits"], key=lambda item: item["index"])
    assert [item["index"] for item in failed] == [1, 3]
    assert all(item["error_type"] == "invalid_edit" for item in failed)
    assert all(item["op"] == "replace" for item in failed)
    assert all("整批未执行" not in item["error"] for item in failed)
    assert failed[1]["error"].startswith("Edit 3:")
    applied_indices = sorted(
        idx for detail in result["details"] for idx in (detail.get("edit_indices") or [None]) if idx is not None
    )
    assert 1 not in applied_indices and 3 not in applied_indices
    # 已执行 + 失败 + 原样跳过 = 本次调用的全部修改
    assert result["edits_applied"] + len(failed) + len(result["unchanged_edits"]) == 4


# ---------------------------------------------------------------------------
# read_files(paragraphs="35,39" / "3-5,12")：逗号分隔的多段
# ---------------------------------------------------------------------------

LONG_BODY = "\n\n".join(f"　　第{n}段，雨还在下。" for n in range(1, 41))


def _gap(first: int, last: int) -> str:
    label = f"P{first:02d}" if first == last else f"P{first:02d}–P{last:02d}"
    return f"……（{label} 未读取）……"


@pytest.mark.asyncio
async def test_read_files_paragraph_list_reads_each_segment_with_gap_marker(db_session):
    user, project = _make_user_project(db_session, "list")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    req_ctx = _req_ctx(db_session, user, project)
    spans = paragraph_line_spans(LONG_BODY)

    res = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "35,39"}, request_context=req_ctx))
    assert res["status"] == "success", res
    [row] = res["data"]
    assert row["paragraph_ranges"] == [{"from": 35, "to": 35}, {"from": 39, "to": 39}]
    assert "paragraph_range" not in row and "content_range" not in row
    assert row["paragraph_count"] == 40 and row["content_partial"] is True
    p35, _ = format_paragraph_stats(LONG_BODY[slice(*spans[34])], start_paragraph=35)
    p39, _ = format_paragraph_stats(LONG_BODY[slice(*spans[38])], start_paragraph=39)
    assert row["content"] == f"{p35}\n\n{_gap(36, 38)}\n\n{p39}"
    assert "第36段" not in row["content"]
    req_ctx.promote_pending_reads()
    assert req_ctx.has_seen_file(chapter.id) is False
    # 各段的字符区间分开记，绝不记两段之间的整块区间。
    assert req_ctx.seen_file_spans(chapter.id) == [spans[34], spans[38]]

    mixed = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "3-5,12"}, request_context=req_ctx))
    [row] = mixed["data"]
    assert row["paragraph_ranges"] == [{"from": 3, "to": 5}, {"from": 12, "to": 12}]
    assert f"\n\n{_gap(6, 11)}\n\n" in row["content"]
    assert row["content"].startswith("[P03 · ") and "[P05 · " in row["content"] and "[P12 · " in row["content"]


@pytest.mark.asyncio
async def test_read_files_paragraph_list_normalizes_order_overlap_and_chinese_comma(db_session):
    user, project = _make_user_project(db_session, "list-norm")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    req_ctx = _req_ctx(db_session, user, project)

    res = _parse_mcp(
        await mcp_tools.read_files({"id": chapter.id, "paragraphs": "12， 3-5,P4-6 , 7,10"}, request_context=req_ctx)
    )
    [row] = res["data"]
    assert row["paragraph_ranges"] == [{"from": 3, "to": 7}, {"from": 10, "to": 10}, {"from": 12, "to": 12}]
    assert _gap(8, 9) in row["content"] and _gap(11, 11) in row["content"]

    # 合并后只剩一段：结果与 "a-b" 相同。
    single = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "4-6,2-3"}, request_context=req_ctx))
    [row] = single["data"]
    assert row["paragraph_range"] == {"from": 2, "to": 6} and "paragraph_ranges" not in row


@pytest.mark.asyncio
async def test_read_files_paragraph_list_covering_every_paragraph_is_a_full_read(db_session):
    user, project = _make_user_project(db_session, "list-full")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(db_session, user, project)

    res = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "3-4,1-2"}, request_context=req_ctx))
    [row] = res["data"]
    assert row["content_partial"] is False and row["paragraph_range"] == {"from": 1, "to": 4}
    req_ctx.promote_pending_reads()
    assert req_ctx.has_seen_file(chapter.id) is True


@pytest.mark.asyncio
async def test_read_files_paragraph_list_errors_state_the_accepted_formats(db_session):
    user, project = _make_user_project(db_session, "list-err")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    req_ctx = _req_ctx(db_session, user, project)

    for value in ("三到五", "3-,5", "5-3,8", "3,²"):
        bad = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": value}, request_context=req_ctx))
        assert bad["error_type"] == "invalid_read_range", value
        for example in ('"12"', '"12-18"', '"35,39"', '"3-5,12"'):
            assert example in bad["error"], (value, bad["error"])

    many = ",".join(str(n) for n in range(1, 23, 2))  # 11 段，互不相邻
    too_many = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": many}, request_context=req_ctx))
    assert too_many["error_type"] == "invalid_read_range"
    assert "10" in too_many["error"]
    # 合并后不超过上限的写法照常读取。
    ok = _parse_mcp(
        await mcp_tools.read_files({"id": chapter.id, "paragraphs": ",".join(map(str, range(1, 13)))}, request_context=req_ctx)
    )
    assert ok["data"][0]["paragraph_range"] == {"from": 1, "to": 12}


@pytest.mark.asyncio
async def test_read_files_paragraph_list_out_of_range_segments(db_session):
    user, project = _make_user_project(db_session, "list-oor")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    req_ctx = _req_ctx(db_session, user, project)

    partly = _parse_mcp(
        await mcp_tools.read_files({"id": chapter.id, "paragraphs": "38,39-42,45-50"}, request_context=req_ctx)
    )
    [row] = partly["data"]
    assert row["paragraph_range"] == {"from": 38, "to": 40}
    assert "40 段" in row["note"] and "P40" in row["note"]

    dropped = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "2,45-50"}, request_context=req_ctx))
    [row] = dropped["data"]
    assert row["paragraph_range"] == {"from": 2, "to": 2}
    assert "40 段" in row["note"]

    none_left = _parse_mcp(await mcp_tools.read_files({"id": chapter.id, "paragraphs": "45,50"}, request_context=req_ctx))
    assert none_left["status"] == "error" and none_left["error_type"] == "paragraph_out_of_range"
    assert none_left["paragraph_count"] == 40


@pytest.mark.asyncio
async def test_read_files_paragraph_list_char_cap_applies_across_segments(db_session, monkeypatch):
    from agent.tools.file_ops import content_range

    user, project = _make_user_project(db_session, "list-cap")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    req_ctx = _req_ctx(db_session, user, project)
    spans = paragraph_line_spans(LONG_BODY)
    para_len = spans[0][1] - spans[0][0]
    # 上限够读 3 段多一点：第一组 2 段读完，第二组只读到第 1 段，第三组整组没读。
    monkeypatch.setattr(content_range, "MAX_RANGE_CHARS", para_len * 3 + 5)

    res = _parse_mcp(
        await mcp_tools.read_files({"id": chapter.id, "paragraphs": "1-2,5-7,20"}, request_context=req_ctx)
    )
    [row] = res["data"]
    assert row["paragraph_ranges"] == [{"from": 1, "to": 2}, {"from": 5, "to": 5}]
    assert 'paragraphs="6-7,20-20"' in row["note"]
    assert "[P06 · " not in row["content"] and "第20段" not in row["content"]
    req_ctx.promote_pending_reads()
    assert req_ctx.seen_file_spans(chapter.id) == [(spans[0][0], spans[1][1]), spans[4]]


@pytest.mark.asyncio
async def test_paragraph_list_read_unlocks_only_the_paragraphs_it_returned(db_session):
    user, project = _make_user_project(db_session, "list-edit")
    body = "　　甲。\n\n　　乙。\n\n　　丙。\n\n　　丁。\n\n　　戊。"
    chapter = _add_file(db_session, project.id, title="第1章", content=body)
    req_ctx = _req_ctx(db_session, user, project)

    read = _parse_mcp(await mcp_tools.read_files({"ids": [chapter.id], "paragraphs": "2,4"}, request_context=req_ctx))
    assert read["status"] == "success"
    req_ctx.promote_pending_reads()

    # 第 3 段夹在两段之间但没读过：仍然拒绝不抄原文的整段改写。
    middle = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 3, "new": "新丙。"}]},
            request_context=req_ctx,
        )
    )
    assert middle["status"] == "error" and middle["error_type"] == "paragraph_not_read"
    assert _saved(db_session, chapter.id) == body

    read_one = _parse_mcp(
        await mcp_tools.edit_file(
            {"id": chapter.id, "edits": [{"op": "replace", "paragraph": 4, "new": "新丁。"}]},
            request_context=req_ctx,
        )
    )
    assert read_one["status"] == "success", read_one
    assert _saved(db_session, chapter.id) == "　　甲。\n\n　　乙。\n\n　　丙。\n\n　　新丁。\n\n　　戊。"


def test_repeat_read_key_uses_the_normalized_segment_list(db_session):
    user, project = _make_user_project(db_session, "list-key")
    chapter = _add_file(db_session, project.id, title="第1章", content=LONG_BODY)
    guard = RepeatReadGuard(request_context=_req_ctx(db_session, user, project))

    def key(value: str) -> tuple[str, str, str]:
        return guard.plan("read_files", json.dumps({"ids": [chapter.id], "paragraphs": value})).read_key

    assert key("35,39") == ("query_files", chapter.id, "full:paragraphs:35-35,39-39")
    assert key("39， 35") == key("35,39") == key("P35,35-35,39")
    assert key("35-39") == ("query_files", chapter.id, "full:paragraphs:35-39")
    assert key("35-37,38-39") == key("35-39")
    assert key("2-3") == ("query_files", chapter.id, "full:paragraphs:2-3")


def test_paragraph_intra_fuzzy_and_approximate_match_on_seen_paragraph(db_session):
    """已读单段内允许标点模糊与小幅近似匹配（线上 12-11~14 高频 1~2 字抄错回归），绝不跨段或误伤未读段。"""
    user, project = _make_user_project(db_session, "para-fuzzy")
    body = (
        "　　她很清楚这种死信的规矩。大宗门为了防止机密泄露，往往会用极其恶毒的禁制封存密报，一旦落入敌手，玉石俱焚。\n\n"
        "　　几滴暗红的血珠子顺着他刚硬的腮帮子滑下来，挂在粗糙的胡茬上，凝成粘稠半固体。\n\n"
        "　　前面那艘轻舟但在密集的陨石带里撞得跌跌撞撞，左舷尾翼已经折断。"
    )
    chapter = _add_file(db_session, project.id, title="第216章", content=body)
    editor = FileEditor(db_session, user.id)

    # 1) 小幅字词差异（多 1 字「使」、换 1 字「着」+ 多 1 字「的」、漏 1 字「在」）在已读单段内精准命中且不产生双标点。
    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {
                "op": "replace",
                "paragraph": 1,
                "old": "往往会使用极其恶毒的禁制封存密报",
                "new": "常以阴毒禁制封存密报",
            },
            {
                "op": "replace",
                "paragraph": 2,
                "old": "挂着粗糙的胡茬上，凝成粘稠的半固体。",
                "new": "挂在胡茬上，凝成暗红血块。",
            },
            {
                "op": "replace",
                "paragraph": 3,
                "old": "但密集的陨石带里撞得跌跌撞撞",
                "new": "在陨石带里跌跌撞撞",
            },
        ],
        continue_on_error=True,
    )
    assert result["mutation_applied"] is True
    assert result["edits_applied"] == 3
    assert result["failed_edits"] == []
    saved = _saved(db_session, chapter.id)
    assert "常以阴毒禁制封存密报" in saved
    assert "挂在胡茬上，凝成暗红血块。" in saved
    assert "。。" not in saved
    assert "在陨石带里跌跌撞撞" in saved
    assert all(d["match_mode"] == "approximate" for d in result["details"])

    # 2) 未读段落（exact_only=True 且不在 seen_spans）严禁模糊/近似匹配，避免旧段号错位改坏正文。
    unread = _add_file(db_session, project.id, title="第217章", content=body)
    res_unread = editor.edit_file(
        id=unread.id,
        edits=[
            {
                "op": "replace",
                "paragraph": 1,
                "old": "往往会使用极其恶毒的禁制封存密报",
                "new": "常以阴毒禁制封存密报",
            }
        ],
        exact_only=True,
        continue_on_error=True,
    )
    assert res_unread["all_failed"] is True
    assert res_unread["failed_edits"][0]["error_type"] == "old_not_in_paragraph"
    assert _saved(db_session, unread.id) == body

    # 3) 显式 match_mode="exact" 禁用段内近似兜底。
    res_exact = editor.edit_file(
        id=unread.id,
        edits=[
            {
                "op": "replace",
                "paragraph": 1,
                "old": "往往会使用极其恶毒的禁制封存密报",
                "new": "常以阴毒禁制封存密报",
                "match_mode": "exact",
            }
        ],
        continue_on_error=True,
    )
    assert res_exact["all_failed"] is True
    assert res_exact["failed_edits"][0]["error_type"] == "old_not_in_paragraph"


def test_paragraph_continue_on_error_skips_same_paragraph_siblings_and_hints_multiline_old(db_session):
    """同段有失败修改时跳过该段全部修改但不波及其他合法段；跨段含换行 old 明确提示去掉 paragraph。"""
    user, project = _make_user_project(db_session, "para-sibling-multiline")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    editor = FileEditor(db_session, user.id)

    result = editor.edit_file(
        id=chapter.id,
        edits=[
            {"op": "replace", "paragraph": 2, "old": "老周", "new": "老陈"},
            {"op": "replace", "paragraph": 2, "old": "完全不存在的词", "new": "x"},
            {"op": "replace", "paragraph": 1, "old": "第一段，雨下了一夜，青石板路积满了水。\n\n　　第二段", "new": "首段"},
            {"op": "replace", "paragraph": 4, "old": "三声", "new": "四声"},
        ],
        continue_on_error=True,
    )

    assert result["mutation_applied"] is True
    assert result["partial_success"] is True
    assert result["edits_applied"] == 1
    saved = _saved(db_session, chapter.id)
    assert "老周" in saved and "老陈" not in saved, "第 2 段的兄弟修改应随失败项一并跳过"
    assert "响了四声。" in saved, "第 4 段独立合法修改应照常提交"
    failed_by_idx = {item["index"]: item for item in result["failed_edits"]}
    assert sorted(failed_by_idx) == [0, 1, 2]
    assert "同一段（第 2 段）" in failed_by_idx[0]["error"]
    assert failed_by_idx[1]["error_type"] == "old_not_in_paragraph"
    assert failed_by_idx[2]["error_type"] == "old_not_in_paragraph"
    assert "去掉 paragraph" in failed_by_idx[2]["error"]


@pytest.mark.asyncio
async def test_paragraph_partial_success_does_not_trip_tool_failure_breaker(db_session):
    """多条 paragraph 编辑中 1 条未命中走 partial_success，不计入熔断器，避免长批改轮次被误杀。"""
    from agent.runtime.guards.tool_failure_breaker import ToolFailureBreaker

    user, project = _make_user_project(db_session, "para-breaker")
    chapter = _add_file(db_session, project.id, title="第1章", content=BODY)
    req_ctx = _req_ctx(db_session, user, project)
    await mcp_tools.read_files({"ids": [chapter.id]}, request_context=req_ctx)
    req_ctx.promote_pending_reads()
    breaker = ToolFailureBreaker(max_failures_per_request=2, max_lifetime_failures=2)

    raw_args = json.dumps(
        {
            "id": chapter.id,
            "edits": [
                {"op": "replace", "paragraph": 1, "old": "雨下了一夜", "new": "雪落了一夜"},
                {"op": "replace", "paragraph": 3, "old": "老周", "new": "老陈"},
            ],
        },
        ensure_ascii=False,
    )
    mcp_res = await mcp_tools.edit_file(json.loads(raw_args), request_context=req_ctx)
    payload_text = mcp_res["content"][0]["text"]
    payload = json.loads(payload_text)
    assert payload["status"] == "partial_success"
    assert payload["mutation_applied"] is True
    breaker.observe("edit_file", raw_args, payload_text, parsed_output=payload)
    assert breaker.total_failures == 0
    assert breaker.is_open is False
