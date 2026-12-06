"""Integration tests for chat cursor pagination (before_id / after_id) and lazy thinking_content."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import Session

from config.datetime_utils import utcnow
from models import ChatMessage, ChatMessageArchive, User
from models.chat_message_archive import has_chat_message_archive_table
from tests._factories import make_chat_session, make_project, make_user


async def _create_and_login(
    client: AsyncClient,
    db_session: Session,
    *,
    username: str,
) -> tuple[User, dict[str, str]]:
    user = make_user(db_session, username, email=f"{username}@example.com")
    resp = await client.post(
        "/api/auth/login",
        data={"username": username, "password": "password123"},
    )
    assert resp.status_code == 200
    return user, {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.integration
async def test_recent_messages_before_id_and_after_id_cursor_pagination(
    client: AsyncClient,
    db_session: Session,
):
    owner, headers = await _create_and_login(client, db_session, username="cursor_owner")
    other, _other_headers = await _create_and_login(client, db_session, username="cursor_other")

    project = make_project(db_session, owner.id, name="Cursor Novel", project_type="novel")
    chat_session = make_chat_session(db_session, owner.id, project.id)

    other_project = make_project(db_session, other.id, name="Other Novel", project_type="novel")
    other_session = make_chat_session(db_session, other.id, other_project.id)

    base_ts = utcnow() - timedelta(minutes=30)
    # Seed 10 messages; m04 and m05 share the exact same created_at to verify tie-breaking on id.
    seeded: list[ChatMessage] = []
    for i in range(1, 11):
        ts = base_ts + timedelta(seconds=4 if i == 5 else i)
        msg = ChatMessage(
            id=f"msg-{i:02d}",
            session_id=chat_session.id,
            role="user" if i % 2 == 1 else "assistant",
            content=f"message-{i:02d}",
            created_at=ts,
        )
        seeded.append(msg)
    foreign_msg = ChatMessage(
        id="foreign-msg-01",
        session_id=other_session.id,
        role="user",
        content="foreign",
        created_at=base_ts + timedelta(seconds=5),
    )
    db_session.add_all([*seeded, foreign_msg])
    db_session.commit()

    # Initial page: latest 4 messages -> [07, 08, 09, 10], X-Has-More: true
    p1 = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 4},
        headers=headers,
    )
    assert p1.status_code == 200
    assert [m["id"] for m in p1.json()] == ["msg-07", "msg-08", "msg-09", "msg-10"]
    assert p1.headers.get("x-has-more") == "true"

    # Load earlier with before_id=msg-07 -> [03, 04, 05, 06], ZERO overlap, exact tie-break order
    p2 = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 4, "before_id": "msg-07"},
        headers=headers,
    )
    assert p2.status_code == 200
    assert [m["id"] for m in p2.json()] == ["msg-03", "msg-04", "msg-05", "msg-06"]
    assert p2.headers.get("x-has-more") == "true"

    # Tie-breaking boundary: before_id=msg-05 must return [01, 02, 03, 04] (including msg-04 with same ts!)
    p_tie = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 4, "before_id": "msg-05"},
        headers=headers,
    )
    assert p_tie.status_code == 200
    assert [m["id"] for m in p_tie.json()] == ["msg-01", "msg-02", "msg-03", "msg-04"]
    assert p_tie.headers.get("x-has-more") == "false"

    # Final page before_id=msg-03 -> [01, 02], X-Has-More: false
    p3 = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 4, "before_id": "msg-03"},
        headers=headers,
    )
    assert p3.status_code == 200
    assert [m["id"] for m in p3.json()] == ["msg-01", "msg-02"]
    assert p3.headers.get("x-has-more") == "false"

    # Past oldest message -> empty list
    p_empty = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 4, "before_id": "msg-01"},
        headers=headers,
    )
    assert p_empty.status_code == 200
    assert p_empty.json() == []
    assert p_empty.headers.get("x-has-more") == "false"

    # Disconnect reconcile with after_id=msg-08 -> ONLY [09, 10]
    after_recent = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 50, "after_id": "msg-08"},
        headers=headers,
    )
    assert after_recent.status_code == 200
    assert [m["id"] for m in after_recent.json()] == ["msg-09", "msg-10"]
    assert after_recent.headers.get("x-has-more") == "false"

    # after_id on tied timestamp msg-04 -> includes msg-05 first
    after_tie = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 2, "after_id": "msg-04"},
        headers=headers,
    )
    assert after_tie.status_code == 200
    assert [m["id"] for m in after_tie.json()] == ["msg-05", "msg-06"]
    assert after_tie.headers.get("x-has-more") == "true"

    # after_id on latest message -> empty list
    after_none = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 50, "after_id": "msg-10"},
        headers=headers,
    )
    assert after_none.status_code == 200
    assert after_none.json() == []
    assert after_none.headers.get("x-has-more") == "false"

    # Non-existent or foreign cursor falls back gracefully to latest `limit` messages (never 500)
    for params in (
        {"limit": 3, "before_id": "does-not-exist"},
        {"limit": 3, "after_id": "does-not-exist"},
        {"limit": 3, "before_id": "foreign-msg-01"},
        {"limit": 3, "after_id": "foreign-msg-01"},
    ):
        fb = await client.get(
            f"/api/v1/chat/session/{project.id}/recent",
            params=params,
            headers=headers,
        )
        assert fb.status_code == 200
        assert [m["id"] for m in fb.json()] == ["msg-08", "msg-09", "msg-10"]


@pytest.mark.integration
async def test_include_thinking_false_projects_wire_only_and_lazy_endpoint_enforces_ownership(
    client: AsyncClient,
    db_session: Session,
):
    owner, owner_headers = await _create_and_login(client, db_session, username="think_owner")
    _other, other_headers = await _create_and_login(client, db_session, username="think_other")

    project = make_project(db_session, owner.id, name="Thinking Novel", project_type="novel")
    chat_session = make_chat_session(db_session, owner.id, project.id)

    thinking_1 = "先通读前两章大纲，核对人物关系与伏笔线索。" * 400
    thinking_2 = "构思第三章转折与结尾悬念，确保情绪张力递进。" * 400
    raw_metadata = json.dumps(
        {
            "engine": "loop",
            "compaction": {
                "summary": "前情摘要",
                "covers_through_message_id": "m0",
                "kept_author_messages": ["这是一段只给模型回放的作者原话"],
            },
            "display_events": [
                {
                    "type": "thinking_content",
                    "id": "th-1",
                    "content": thinking_1,
                    "collapsed": True,
                    "truncated": False,
                },
                {"type": "tool_call", "tool_call_index": 0},
                {"type": "thinking_content", "content": ""},
                {
                    "type": "thinking_content",
                    "content": thinking_2,
                    "truncated": True,
                },
                {"type": "content", "content": "已为你完成第三章大纲推演。"},
            ],
        },
        ensure_ascii=False,
    )
    msg = ChatMessage(
        id="think-msg-1",
        session_id=chat_session.id,
        role="assistant",
        content="已为你完成第三章大纲推演。",
        tool_calls=json.dumps([{"id": "tc-1", "name": "read_files", "status": "success"}]),
        message_metadata=raw_metadata,
        created_at=utcnow(),
    )
    db_session.add(msg)
    db_session.commit()

    # 1. Default include_thinking=True preserves full thinking_content on both /recent and /bootstrap
    r_full = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        headers=owner_headers,
    )
    assert r_full.status_code == 200
    full_wire_bytes = len(r_full.content)
    full_meta = json.loads(r_full.json()[0]["metadata"])
    assert full_meta["display_events"][0]["content"] == thinking_1
    assert full_meta["display_events"][3]["content"] == thinking_2
    assert "kept_author_messages" not in full_meta["compaction"]

    # 2. include_thinking=False projects non-empty thinking_content on /recent and shrinks wire size dramatically
    r_slim = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"include_thinking": "false"},
        headers=owner_headers,
    )
    assert r_slim.status_code == 200
    slim_wire_bytes = len(r_slim.content)
    assert slim_wire_bytes < full_wire_bytes * 0.10, (
        f"Expected >90% wire reduction, got {slim_wire_bytes} vs {full_wire_bytes}"
    )

    slim_meta = json.loads(r_slim.json()[0]["metadata"])
    assert "kept_author_messages" not in slim_meta["compaction"]
    events = slim_meta["display_events"]
    assert events[0] == {
        "type": "thinking_content",
        "id": "th-1",
        "content": "",
        "collapsed": True,
        "truncated": False,
        "has_content": True,
        "char_count": len(thinking_1),
    }
    assert events[1] == {"type": "tool_call", "tool_call_index": 0}
    # Empty thinking_content is left intact without has_content=True
    assert events[2] == {"type": "thinking_content", "content": ""}
    assert events[3] == {
        "type": "thinking_content",
        "content": "",
        "truncated": True,
        "has_content": True,
        "char_count": len(thinking_2),
    }
    assert events[4] == {"type": "content", "content": "已为你完成第三章大纲推演。"}

    # 3. Bootstrap endpoint parity with include_thinking=false
    boot_full = await client.get(
        f"/api/v1/projects/{project.id}/bootstrap",
        headers=owner_headers,
    )
    boot_slim = await client.get(
        f"/api/v1/projects/{project.id}/bootstrap",
        params={"include_thinking": "false"},
        headers=owner_headers,
    )
    assert boot_full.status_code == 200 and boot_slim.status_code == 200
    assert len(boot_slim.content) < len(boot_full.content) * 0.15
    assert boot_slim.json()["recent_messages"][0]["metadata"] == r_slim.json()[0]["metadata"]

    # 4. DB row must NEVER be mutated
    db_session.expire_all()
    persisted = db_session.get(ChatMessage, msg.id)
    assert persisted is not None
    persisted_meta = json.loads(persisted.message_metadata or "{}")
    assert persisted_meta["display_events"][0]["content"] == thinking_1
    assert persisted_meta["display_events"][3]["content"] == thinking_2

    # 5. GET /api/v1/chat/messages/{message_id}/thinking auth & ownership isolation
    r_unauth = await client.get(f"/api/v1/chat/messages/{msg.id}/thinking")
    assert r_unauth.status_code == 401

    r_foreign = await client.get(
        f"/api/v1/chat/messages/{msg.id}/thinking",
        headers=other_headers,
    )
    assert r_foreign.status_code == 404

    r_missing = await client.get(
        "/api/v1/chat/messages/no-such-message/thinking",
        headers=owner_headers,
    )
    assert r_missing.status_code == 404

    r_ok = await client.get(
        f"/api/v1/chat/messages/{msg.id}/thinking",
        headers=owner_headers,
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {
        "message_id": msg.id,
        "thinking_blocks": [
            {"index": 0, "id": "th-1", "content": thinking_1},
            {"index": 1, "id": None, "content": ""},
            {"index": 2, "id": None, "content": thinking_2},
        ],
    }

    # Soft-deleted project hides the message behind 404
    project.is_deleted = True
    db_session.add(project)
    db_session.commit()
    r_deleted_proj = await client.get(
        f"/api/v1/chat/messages/{msg.id}/thinking",
        headers=owner_headers,
    )
    assert r_deleted_proj.status_code == 404


@pytest.mark.integration
async def test_cursor_and_thinking_work_with_cold_archive_rows(
    client: AsyncClient,
    db_session: Session,
):
    if not has_chat_message_archive_table(db_session.connection()):
        pytest.skip("chat_message_archive table not present in test schema")

    owner, headers = await _create_and_login(client, db_session, username="archive_cursor_owner")
    project = make_project(db_session, owner.id, name="Archive Cursor Novel", project_type="novel")
    chat_session = make_chat_session(db_session, owner.id, project.id)

    base_ts = utcnow() - timedelta(days=5)
    cold_1 = ChatMessageArchive(
        id="arch-01",
        session_id=chat_session.id,
        role="user",
        content="cold-1",
        created_at=base_ts,
    )
    cold_2 = ChatMessageArchive(
        id="arch-02",
        session_id=chat_session.id,
        role="assistant",
        content="cold-2",
        message_metadata=json.dumps(
            {"display_events": [{"type": "thinking_content", "id": "arch-t1", "content": "归档思考内容"}]},
            ensure_ascii=False,
        ),
        created_at=base_ts + timedelta(seconds=10),
    )
    hot_1 = ChatMessage(
        id="hot-01",
        session_id=chat_session.id,
        role="user",
        content="hot-1",
        created_at=base_ts + timedelta(seconds=20),
    )
    hot_2 = ChatMessage(
        id="hot-02",
        session_id=chat_session.id,
        role="assistant",
        content="hot-2",
        created_at=base_ts + timedelta(seconds=30),
    )
    db_session.add_all([cold_1, cold_2, hot_1, hot_2])
    db_session.commit()

    # before_id from hot row reaches into cold archive cleanly
    earlier = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 2, "before_id": "hot-01", "include_thinking": "false"},
        headers=headers,
    )
    assert earlier.status_code == 200
    assert [m["id"] for m in earlier.json()] == ["arch-01", "arch-02"]
    assert earlier.headers.get("x-has-more") == "false"
    arch_meta = json.loads(earlier.json()[1]["metadata"])
    assert arch_meta["display_events"][0]["content"] == ""
    assert arch_meta["display_events"][0]["has_content"] is True
    assert arch_meta["display_events"][0]["char_count"] == len("归档思考内容")

    # after_id from cold anchor advances into hot rows cleanly
    newer = await client.get(
        f"/api/v1/chat/session/{project.id}/recent",
        params={"limit": 10, "after_id": "arch-02"},
        headers=headers,
    )
    assert newer.status_code == 200
    assert [m["id"] for m in newer.json()] == ["hot-01", "hot-02"]

    # Lazy thinking endpoint also reads from cold archive
    arch_thinking = await client.get(
        "/api/v1/chat/messages/arch-02/thinking",
        headers=headers,
    )
    assert arch_thinking.status_code == 200
    assert arch_thinking.json() == {
        "message_id": "arch-02",
        "thinking_blocks": [{"index": 0, "id": "arch-t1", "content": "归档思考内容"}],
    }
