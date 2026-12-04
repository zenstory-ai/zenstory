"""Chat session management API integration tests."""

import json
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from config.datetime_utils import utcnow
from models import AgentArtifactLedger, ChatMessage, ChatSession
from tests._factories import make_authed_user, make_chat_session, make_user_project


@pytest.mark.integration
class TestChatAPI:
    async def test_get_or_create_session_new_and_existing(self, client: AsyncClient, db_session: Session):
        user, headers, project = make_user_project(db_session)

        r1 = await client.get(f"/api/v1/chat/session/{project.id}", headers=headers)
        assert r1.status_code == 200
        d1 = r1.json()
        assert (d1["user_id"], d1["project_id"], d1["title"], d1["is_active"], d1["message_count"]) == (
            user.id, project.id, "AI 助手对话", True, 0,
        )
        assert {"id", "created_at", "updated_at"} <= set(d1)
        assert db_session.exec(select(ChatSession).where(ChatSession.project_id == project.id)).first() is not None

        # Existing session is returned verbatim
        user2, headers2, project2 = make_user_project(db_session)
        existing = make_chat_session(db_session, user2.id, project2.id, title="Existing Session", is_active=True, message_count=5)
        r2 = await client.get(f"/api/v1/chat/session/{project2.id}", headers=headers2)
        assert r2.status_code == 200
        assert (r2.json()["id"], r2.json()["title"], r2.json()["message_count"]) == (existing.id, "Existing Session", 5)

    async def test_get_session_messages_empty_populated_and_latest_window(self, client: AsyncClient, db_session: Session):
        user, headers, project = make_user_project(db_session)
        assert (await client.get(f"/api/v1/chat/session/{project.id}/recent", headers=headers)).json() == []

        session = make_chat_session(db_session, user.id, project.id, title="Test Session", is_active=True, message_count=5)
        base = utcnow()
        db_session.add_all([
            ChatMessage(
                session_id=session.id,
                role="user" if i % 2 == 0 else "assistant",
                content=f"message-{i}",
                created_at=base + timedelta(seconds=i),
            )
            for i in range(5)
        ])
        db_session.commit()

        full = (await client.get(f"/api/v1/chat/session/{project.id}/recent", headers=headers)).json()
        assert len(full) == 5 and (full[0]["role"], full[0]["session_id"], full[1]["role"]) == ("user", session.id, "assistant")

        # Over limit returns the newest `limit` messages in ascending order
        tail = (await client.get(f"/api/v1/chat/session/{project.id}/recent", params={"limit": 2}, headers=headers)).json()
        assert [m["content"] for m in tail] == ["message-3", "message-4"]

    @pytest.mark.parametrize("limit", [0, -1, 101])
    async def test_history_endpoints_reject_out_of_range_limits(self, client: AsyncClient, db_session: Session, limit: int):
        _, headers, project = make_user_project(db_session)
        resp = await client.get(f"/api/v1/chat/session/{project.id}/recent", params={"limit": limit}, headers=headers)
        assert resp.status_code == 422

    async def test_clear_session_and_create_new_session(self, client: AsyncClient, db_session: Session):
        user, headers, project = make_user_project(db_session)

        # No session yet
        no_sess = await client.delete(f"/api/v1/chat/session/{project.id}", headers=headers)
        assert no_sess.status_code == 200 and "No session to clear" in no_sess.json()["message"]

        # Seed session + messages + non-message ledger row (ledger row must survive clear)
        session = make_chat_session(db_session, user.id, project.id, title="Old Session", is_active=True, message_count=3)
        db_session.add_all([ChatMessage(session_id=session.id, role="user", content=f"Msg {i}") for i in range(3)])
        db_session.add(
            AgentArtifactLedger(
                project_id=project.id,
                session_id=session.id,
                user_id=user.id,
                action="create_file",
                tool_name="create_file",
                artifact_ref="file-keep-1",
                payload=json.dumps({"title": "chapter-1"}),
            )
        )
        db_session.commit()

        cleared = await client.delete(f"/api/v1/chat/session/{project.id}", headers=headers)
        assert cleared.status_code == 200 and "Cleared 3 messages" in cleared.json()["message"]
        assert db_session.exec(select(ChatMessage).where(ChatMessage.session_id == session.id)).all() == []
        db_session.refresh(session)
        assert session.message_count == 0
        assert len(db_session.exec(select(AgentArtifactLedger).where(AgentArtifactLedger.session_id == session.id)).all()) == 1

        # Create new session deactivates old session
        new_resp = await client.post(f"/api/v1/chat/session/{project.id}/new", headers=headers, params={"title": "New Session"})
        assert new_resp.status_code == 200
        new_data = new_resp.json()
        assert (new_data["title"], new_data["is_active"], new_data["message_count"]) == ("New Session", True, 0)
        assert new_data["id"] != session.id
        db_session.refresh(session)
        assert session.is_active is False

    async def test_access_control_unauthenticated_other_user_admin_and_missing(self, client: AsyncClient, db_session: Session):
        assert (await client.get("/api/v1/chat/session/test-project-id")).status_code == 401

        _, _, project = make_user_project(db_session)
        _, other_h = make_authed_user(db_session)
        admin, admin_h = make_authed_user(db_session, is_superuser=True)

        assert (await client.get(f"/api/v1/chat/session/{project.id}", headers=other_h)).status_code == 403
        assert (await client.get("/api/v1/chat/session/non-existent-project", headers=other_h)).status_code == 403

        admin_resp = await client.get(f"/api/v1/chat/session/{project.id}", headers=admin_h)
        assert admin_resp.status_code == 200
        assert (admin_resp.json()["project_id"], admin_resp.json()["user_id"]) == (project.id, admin.id)

    async def test_get_recent_messages_slims_query_files_and_parallel_execute_without_altering_db(
        self, client: AsyncClient, db_session: Session
    ):
        """GET /recent strips heavy content from query_files & parallel_execute while keeping UI fields, other tools, and DB replay intact."""
        from agent.loop.history import load_loop_history

        user, headers, project = make_user_project(db_session, project_name="Slim Novel")
        chat_sess = make_chat_session(db_session, user.id, project.id, title="Slim Session", is_active=True, message_count=2)

        heavy_chapter = "这是整章长篇正文内容。" * 1000
        heavy_preview = "这是预览内容片段。" * 100
        stored_tool_calls = [
            {
                "id": "tc-qf",
                "name": "query_files",
                "arguments": {"id": "file-1"},
                "status": "success",
                "result": [
                    {
                        "id": "file-1",
                        "title": "第1章 开端",
                        "file_type": "draft",
                        "word_count": 10000,
                        "content_length": len(heavy_chapter),
                        "content": heavy_chapter,
                        "content_preview": heavy_preview,
                        "matches": [{"line": 1, "snippet": heavy_preview}],
                        "author_edits": {"changed": True},
                        "file_metadata": '{"chapter_number": 1}',
                    }
                ],
            },
            {
                "id": "tc-pe",
                "name": "parallel_execute",
                "arguments": {"tasks": []},
                "status": "success",
                "result": {
                    "total_tasks": 2,
                    "completed": 1,
                    "failed": 1,
                    "partial": 0,
                    "tasks": [
                        {
                            "id": "t0",
                            "type": "query_files",
                            "description": "读取第1章",
                            "status": "completed",
                            "result": [{"id": "file-1", "title": "第1章 开端", "file_type": "draft", "content": heavy_chapter, "content_preview": heavy_preview}],
                        },
                        {
                            "id": "t1",
                            "type": "edit_file",
                            "description": "修改第2章",
                            "status": "failed",
                            "result": {
                                "error_type": "stale_content",
                                "user_message": "文件已被作者修改",
                                "author_edits_touched": [{"restored_deleted": False}],
                                "original_content": heavy_chapter,
                                "new_content": heavy_chapter,
                            },
                        },
                    ],
                },
            },
            {"id": "tc-edit", "name": "edit_file", "arguments": {"id": "file-2"}, "status": "success", "result": {"id": "file-2", "title": "第2章", "file_type": "draft", "details": [{"op": "replace", "old_preview": "旧句", "new_preview": "新句"}], "undo": {"before_version_number": 2, "expected_after_updated_at": "2026-11-23T00:00:00Z", "undone": False}}},
            {"id": "tc-wc", "name": "write_chapter", "arguments": {"chapter": 3}, "status": "success", "result": {"id": "file-3", "title": "第3章", "action": "replaced", "body_saved": True, "mutation_applied": True, "new_word_count": 3200, "previous_word_count": 2800, "undo": {"before_version_number": 1, "undone": False}}},
            {"id": "tc-del", "name": "delete_file", "arguments": {"id": "file-4"}, "status": "success", "result": {"id": "file-4", "title": "废稿", "file_type": "draft", "mutation_applied": True, "restored": False}},
            {"id": "tc-up", "name": "update_project", "arguments": {"notes": ["保持冷峻"]}, "status": "success", "result": {"updated_fields": ["notes"], "notes_added": ["保持冷峻"]}},
        ]

        user_msg = ChatMessage(session_id=chat_sess.id, role="user", content="帮我检查第一章并修改", created_at=utcnow())
        assistant_msg = ChatMessage(
            session_id=chat_sess.id,
            role="assistant",
            content="已完成检查",
            tool_calls=json.dumps(stored_tool_calls, ensure_ascii=False),
            message_metadata=json.dumps({"engine": "loop", "display_events": [{"type": "tool_call", "tool_call_index": 0}, {"type": "content", "content": "已完成检查"}]}, ensure_ascii=False),
            created_at=utcnow() + timedelta(seconds=1),
        )
        db_session.add_all([user_msg, assistant_msg])
        db_session.commit()

        resp = await client.get(f"/api/v1/chat/session/{project.id}/recent", headers=headers)
        assert resp.status_code == 200
        assert "这是整章长篇正文内容" not in resp.text and "这是预览内容片段" not in resp.text

        by_id = {c["id"]: c for c in json.loads(resp.json()[1]["tool_calls"])}
        assert by_id["tc-qf"]["result"] == [{"id": "file-1", "title": "第1章 开端", "file_type": "draft", "word_count": 10000, "content_length": len(heavy_chapter)}]
        pe = by_id["tc-pe"]["result"]
        assert (pe["total_tasks"], pe["completed"], pe["failed"]) == (2, 1, 1)
        assert pe["tasks"][0]["result"] == [{"id": "file-1", "title": "第1章 开端", "file_type": "draft"}]
        assert pe["tasks"][1]["result"] == {"error_type": "stale_content", "user_message": "文件已被作者修改", "author_edits_touched": [{"restored_deleted": False}]}
        for idx, tid in ((2, "tc-edit"), (3, "tc-wc"), (4, "tc-del"), (5, "tc-up")):
            assert by_id[tid]["result"] == stored_tool_calls[idx]["result"]

        db_session.refresh(assistant_msg)
        assert heavy_chapter in (assistant_msg.tool_calls or "")
        replayed = load_loop_history(db_session, project_id=project.id, user_id=user.id, chat_session_id=chat_sess.id)
        assert any(heavy_chapter in i["output"] for i in replayed.items if i.get("type") == "function_call_output")
