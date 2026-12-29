"""Contract and service tests for Phase-1 Admin UX Health & Chat Votes endpoints."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import event
from sqlmodel import Session

from models import (
    ACTIVATION_EVENT_DASHBOARD_VIEWED,
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
    ACTIVATION_EVENT_FIRST_FILE_SAVED,
    ActivationEvent,
    ChatMessage,
    ChatSession,
    File,
    FileVersion,
    Project,
    User,
    UserFrictionDaily,
)
from models.llm_usage import (
    CALL_OUTCOME_ERROR,
    CALL_OUTCOME_SUCCESS,
    LLMUsageEvent,
)
from services.usage.admin_ux_metrics_service import (
    TOP_FRICTION_LIMIT,
    UxPeriod,
    _query_output_metrics,
    _query_output_metrics_pair,
    get_ux_health_dashboard,
    list_chat_feedback_votes,
)
from tests._factories import make_chat_session, make_file, make_user

NOW = datetime(2026, 10, 7, 8, 0, tzinfo=UTC)  # 16:00 Beijing


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def _user(
    session: Session,
    name: str,
    created_at: datetime,
    *,
    admin: bool = False,
) -> User:
    user = make_user(session, name, email=f"{name}@example.com", is_superuser=admin, created_at=_naive(created_at), updated_at=_naive(created_at))
    return user


def _project_and_session(
    session: Session,
    owner: User,
    name: str,
    created_at: datetime,
) -> tuple[Project, ChatSession]:
    project = Project(
        name=name,
        owner_id=owner.id,
        created_at=_naive(created_at),
        updated_at=_naive(created_at),
    )
    session.add(project)
    session.commit()
    session.refresh(project)

    chat_session = make_chat_session(session, owner.id, project.id, title=f"Session {name}", created_at=_naive(created_at), updated_at=_naive(created_at))
    return project, chat_session


def _assistant_message(
    session: Session,
    chat_session: ChatSession,
    created_at: datetime,
    *,
    content: str = "SECRET_MANUSCRIPT_PROSE_DO_NOT_LEAK",
    metadata: dict | None = None,
    tool_calls: list | None = None,
) -> ChatMessage:
    msg = ChatMessage(
        session_id=chat_session.id,
        role="assistant",
        content=content,
        reasoning_content="SECRET_REASONING_DO_NOT_LEAK",
        message_metadata=json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
        tool_calls=json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None,
        created_at=_naive(created_at),
    )
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return msg


def _usage(
    session: Session,
    user: User,
    at: datetime,
    *,
    outcome: str | None = CALL_OUTCOME_SUCCESS,
    ttft_ms: int | None = 1200,
    duration_ms: int | None = 4000,
    cache_hit: int = 800,
    cache_miss: int = 200,
    output_tokens: int = 100,
    source: str = "agent",
    backfilled: bool = False,
) -> None:
    session.add(
        LLMUsageEvent(
            user_id=user.id,
            source=source,
            model="deepseek-flash",
            cache_hit_tokens=cache_hit,
            cache_miss_tokens=cache_miss,
            output_tokens=output_tokens,
            price_band="offpeak",
            pricing_version="test",
            occurred_at=_naive(at),
            is_backfilled=backfilled,
            outcome=outcome,
            ttft_ms=ttft_ms,
            duration_ms=duration_ms,
        )
    )


def _activation(
    session: Session,
    user: User,
    event_name: str,
    at: datetime,
    metadata: dict | None = None,
) -> None:
    session.add(
        ActivationEvent(
            user_id=user.id,
            event_name=event_name,
            event_metadata=metadata or {},
            created_at=_naive(at),
        )
    )


def _file_with_versions(
    session: Session,
    project: Project,
    title: str,
    file_type: str,
    versions: list[tuple[int, int, datetime]],
    created_at: datetime | None = None,
) -> File:
    first_at = created_at or versions[0][2]
    file = make_file(session, project.id, title=title, file_type=file_type, content="x", created_at=_naive(first_at), updated_at=_naive(versions[-1][2]))
    for version_number, word_count, at in versions:
        session.add(
            FileVersion(
                file_id=file.id,
                project_id=project.id,
                version_number=version_number,
                content="",
                is_base_version=True,
                word_count=word_count,
                char_count=word_count,
                change_type="edit",
                change_source="user",
                created_at=_naive(at),
            )
        )
    session.commit()
    return file


async def _headers(client: AsyncClient, user: User) -> dict[str, str]:
    response = await client.post(
        "/api/auth/login",
        data={"username": user.username, "password": "password123"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.integration
async def test_ux_health_and_chat_votes_guard_validation_and_empty_state(
    client: AsyncClient,
    db_session: Session,
    monkeypatch,
):
    monkeypatch.setattr("services.usage.admin_ux_metrics_service.utcnow", lambda: NOW)
    admin = _user(db_session, "ux_empty_admin", NOW - timedelta(days=40), admin=True)
    normal = _user(db_session, "ux_empty_normal", NOW - timedelta(days=40))

    normal_headers = await _headers(client, normal)
    admin_headers = await _headers(client, admin)

    # Non-superusers get 403 on both endpoints
    assert (await client.get("/api/admin/dashboard/ux-health?days=7", headers=normal_headers)).status_code == 403
    assert (await client.get("/api/admin/feedback/chat-votes?days=7", headers=normal_headers)).status_code == 403

    # Validation checks
    assert (await client.get("/api/admin/dashboard/ux-health?days=10", headers=admin_headers)).status_code == 422
    assert (await client.get("/api/admin/feedback/chat-votes?days=10", headers=admin_headers)).status_code == 422
    assert (await client.get("/api/admin/feedback/chat-votes?days=7&vote=maybe", headers=admin_headers)).status_code == 422

    # Empty state: safe zero/null values, no division by zero
    ux_resp = await client.get("/api/admin/dashboard/ux-health?days=7", headers=admin_headers)
    assert ux_resp.status_code == 200
    ux = ux_resp.json()
    assert ux["days"] == 7
    assert ux["timezone"] == "Asia/Shanghai"
    m = ux["current"]["metrics"]
    assert m["ttft_p50_ms"] is None
    assert m["ttft_p95_ms"] is None
    assert m["ttft_slow_tail_rate"] is None
    assert m["duration_slow_tail_rate"] is None
    assert m["prompt_cache_hit_rate"] is None
    assert m["total_rounds"] == 0
    assert m["healthy_round_rate"] is None
    assert m["user_stopped_rate"] is None
    assert m["client_disconnected_rate"] is None
    assert m["ai_edit_undo_rate"] is None
    assert m["ai_delete_restore_rate"] is None
    assert m["thumbs_up_rate"] is None
    assert m["ttfv_p50_minutes"] is None
    assert m["w1_retention_rate"] is None
    assert m["chapters_written"] == 0
    assert m["net_words_written"] == 0
    assert m["mobile_share"] is None
    assert len(ux["daily"]) == 7
    assert all(day["rounds"] == 0 and day["healthy_rate"] is None for day in ux["daily"])
    assert ux["delta"]["healthy_round_rate"] is None

    votes_resp = await client.get("/api/admin/feedback/chat-votes?days=7", headers=admin_headers)
    assert votes_resp.status_code == 200
    votes = votes_resp.json()
    assert votes["summary"] == {
        "up": 0,
        "down": 0,
        "total_votes": 0,
        "up_rate": None,
        "preset_counts": [],
    }
    assert votes["items"] == []
    assert votes["total"] == 0


@pytest.mark.integration
async def test_ux_health_metrics_prior_period_delta_and_daily_trend(
    client: AsyncClient,
    db_session: Session,
    monkeypatch,
):
    monkeypatch.setattr("services.usage.admin_ux_metrics_service.utcnow", lambda: NOW)
    admin = _user(db_session, "ux_admin", NOW - timedelta(days=30), admin=True)
    writer_a = _user(db_session, "ux_writer_a", NOW - timedelta(days=3))
    writer_b = _user(db_session, "ux_writer_b", NOW - timedelta(days=2))
    returning_writer = _user(db_session, "ux_returning", NOW - timedelta(days=20))
    churned_writer = _user(db_session, "ux_churned", NOW - timedelta(days=20))

    proj_a, sess_a = _project_and_session(db_session, writer_a, "Novel A", NOW - timedelta(days=3))
    proj_b, sess_b = _project_and_session(db_session, writer_b, "Novel B", NOW - timedelta(days=2))
    _proj_adm, sess_adm = _project_and_session(db_session, admin, "Admin Proj", NOW - timedelta(days=3))
    _proj_ret, sess_ret = _project_and_session(db_session, returning_writer, "Returning", NOW - timedelta(days=15))

    # --- Current 7d window (2026-09-30 16:00Z .. 2026-10-07 08:00Z) ---
    # LLM usage: 4 customer successful calls + 1 error + 1 backfilled + 1 superuser (excluded)
    _usage(db_session, writer_a, NOW - timedelta(days=2), ttft_ms=1000, duration_ms=4000, cache_hit=800, cache_miss=200)
    _usage(db_session, writer_a, NOW - timedelta(days=1), ttft_ms=2000, duration_ms=6000, cache_hit=600, cache_miss=400)
    _usage(db_session, writer_b, NOW - timedelta(hours=5), ttft_ms=12000, duration_ms=15000, cache_hit=900, cache_miss=100)
    _usage(db_session, returning_writer, NOW - timedelta(hours=2), ttft_ms=4000, duration_ms=11000, cache_hit=700, cache_miss=300)
    # Failed attempt: excluded from ttft/duration success samples, tokens still 0
    _usage(db_session, writer_b, NOW - timedelta(hours=4), outcome=CALL_OUTCOME_ERROR, ttft_ms=None, duration_ms=3000, cache_hit=0, cache_miss=0, output_tokens=0)
    # Excluded: backfilled and superuser
    _usage(db_session, writer_a, NOW - timedelta(days=1), ttft_ms=99999, duration_ms=99999, cache_hit=0, cache_miss=10000, backfilled=True)
    _usage(db_session, admin, NOW - timedelta(hours=1), ttft_ms=99999, duration_ms=99999, cache_hit=0, cache_miss=10000)

    # Prior 7d window (2026-09-23 16:00Z .. 2026-09-30 08:00Z)
    _usage(db_session, returning_writer, NOW - timedelta(days=9), ttft_ms=5000, duration_ms=9000, cache_hit=500, cache_miss=500)
    _usage(db_session, churned_writer, NOW - timedelta(days=8), ttft_ms=5000, duration_ms=9000, cache_hit=500, cache_miss=500)
    db_session.commit()

    # Assistant messages in current window (8 customer rounds + 1 superuser excluded):
    # 1. Healthy + 1 undoable edit (not undone) + 1 undone write_chapter + thumbs up
    _assistant_message(
        db_session,
        sess_a,
        NOW - timedelta(days=2),
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "up", "preset": None, "comment": "Great pacing", "created_at": (NOW - timedelta(days=2)).isoformat()},
        },
        tool_calls=[
            {"id": "tc1", "name": "edit_file", "status": "success", "result": {"data": {"id": "f1", "undo": {"before_version_number": 1, "undone": False}}}},
            {"id": "tc2", "name": "write_chapter", "status": "success", "result": {"id": "f2", "undo": {"before_version_number": 1, "undone": True}}},
            # Failed edit card should not count
            {"id": "tc3", "name": "edit_file", "status": "error", "result": {"undo": {"before_version_number": 1, "undone": False}}},
        ],
    )
    # 2. Healthy + 2 delete cards (1 restored, 1 not) + thumbs up
    _assistant_message(
        db_session,
        sess_a,
        NOW - timedelta(days=1),
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "up", "preset": None, "comment": None, "created_at": (NOW - timedelta(days=1)).isoformat()},
        },
        tool_calls=[
            {"id": "tc4", "name": "delete_file", "status": "success", "result": {"id": "f3", "mutation_applied": True, "restored": True}},
            {"id": "tc5", "name": "delete_file", "status": "success", "result": {"id": "f4", "mutation_applied": True}},
        ],
    )
    # 3. Healthy
    _assistant_message(db_session, sess_b, NOW - timedelta(hours=6), metadata={"stop_reason": "end_turn"})
    # 4. User stopped
    _assistant_message(
        db_session,
        sess_b,
        NOW - timedelta(hours=5),
        metadata={"stop_reason": "user_stopped", "stop_outcome": {"reason": "user_stopped"}},
    )
    # 5. Client disconnected
    _assistant_message(
        db_session,
        sess_b,
        NOW - timedelta(hours=4),
        metadata={"stop_reason": "client_disconnected", "stop_outcome": {"reason": "client_disconnected"}},
    )
    # 6. Abnormal: run_deadline_exceeded + thumbs down preset="too_slow"
    _assistant_message(
        db_session,
        sess_b,
        NOW - timedelta(hours=3),
        metadata={
            "stop_reason": "run_deadline_exceeded",
            "feedback": {"vote": "down", "preset": "too_slow", "comment": "Timed out", "created_at": (NOW - timedelta(hours=3)).isoformat()},
        },
    )
    # 7. Abnormal: end_turn with unexecuted_tool_text + thumbs down preset="off_topic"
    _assistant_message(
        db_session,
        sess_b,
        NOW - timedelta(hours=2),
        metadata={
            "stop_reason": "end_turn",
            "stop_outcome": {"reason": "completed", "unexecuted_tool_text": True},
            "feedback": {"vote": "down", "preset": "off_topic", "comment": "Did not edit file", "created_at": (NOW - timedelta(hours=2)).isoformat()},
        },
    )
    # 8. Abnormal: tool_failure_circuit_open + thumbs down preset="too_slow"
    _assistant_message(
        db_session,
        sess_ret,
        NOW - timedelta(hours=1),
        metadata={
            "stop_reason": "tool_failure_circuit_open",
            "feedback": {"vote": "down", "preset": "too_slow", "comment": None, "created_at": (NOW - timedelta(hours=1)).isoformat()},
        },
    )
    # Excluded superuser message
    _assistant_message(
        db_session,
        sess_adm,
        NOW - timedelta(hours=1),
        metadata={
            "stop_reason": "terminal_model_failure",
            "feedback": {"vote": "down", "preset": "admin_only", "comment": "Should not appear"},
        },
    )

    # Prior period assistant message (1 healthy, 1 thumbs up)
    _assistant_message(
        db_session,
        sess_ret,
        NOW - timedelta(days=9),
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "up", "created_at": (NOW - timedelta(days=9)).isoformat()},
        },
        tool_calls=[
            {"id": "prev1", "name": "edit_file", "status": "success", "result": {"id": "fp", "undo": {"before_version_number": 1, "undone": False}}},
        ],
    )

    # Activation events: TTFV & device split
    # writer_a signed up NOW - 3d -> first_file_saved 10 min later, first_ai_action_accepted 30 min later -> earliest = 10.0 min
    _activation(db_session, writer_a, ACTIVATION_EVENT_FIRST_FILE_SAVED, NOW - timedelta(days=3) + timedelta(minutes=10))
    _activation(db_session, writer_a, ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED, NOW - timedelta(days=3) + timedelta(minutes=30))
    _activation(db_session, writer_a, ACTIVATION_EVENT_DASHBOARD_VIEWED, NOW - timedelta(days=3) + timedelta(minutes=2), {"is_mobile": True})
    # writer_b signed up NOW - 2d -> first_ai_action_accepted 20 min later -> 20.0 min; median(10, 20) = 15.0 min
    _activation(db_session, writer_b, ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED, NOW - timedelta(days=2) + timedelta(minutes=20))
    _activation(db_session, writer_b, ACTIVATION_EVENT_DASHBOARD_VIEWED, NOW - timedelta(days=2) + timedelta(minutes=1), {"is_mobile": False})
    db_session.commit()

    # Chapters & net words written:
    # Chapter 1 (draft): pre-window baseline v1=500 words, in-window v2=1200 words -> net +700
    _file_with_versions(
        db_session,
        proj_a,
        "Chapter 1",
        "draft",
        [(1, 500, NOW - timedelta(days=10)), (2, 1200, NOW - timedelta(days=1))],
    )
    # Episode 1 (script): new in window v1=800 -> net +800
    _file_with_versions(
        db_session,
        proj_b,
        "Episode 1",
        "script",
        [(1, 800, NOW - timedelta(hours=3))],
    )
    # Outline file (non-content): ignored
    _file_with_versions(
        db_session,
        proj_a,
        "Outline",
        "outline",
        [(1, 5000, NOW - timedelta(hours=2))],
    )

    response = await client.get(
        "/api/admin/dashboard/ux-health?days=7",
        headers=await _headers(client, admin),
    )
    assert response.status_code == 200
    payload = response.json()

    assert payload["days"] == 7
    assert payload["current"]["period_start"] == "2026-09-30T16:00:00+00:00"
    assert payload["current"]["period_end"] == "2026-10-07T08:00:00+00:00"
    assert payload["previous"]["period_start"] == "2026-09-23T16:00:00+00:00"
    assert payload["previous"]["period_end"] == "2026-09-30T08:00:00+00:00"

    m = payload["current"]["metrics"]
    # TTFT sorted: [1000, 2000, 4000, 12000] -> nearest-rank p50=2000, p95=12000
    assert m["ttft_p50_ms"] == 2000
    assert m["ttft_p95_ms"] == 12000
    assert m["ttft_samples"] == 4
    assert m["ttft_slow_tail_count"] == 1
    assert m["ttft_slow_tail_rate"] == 0.25
    assert m["duration_samples"] == 4
    assert m["duration_slow_tail_count"] == 2
    assert m["duration_slow_tail_rate"] == 0.5
    # Cache: hit = 800+600+900+700 = 3000, miss = 200+400+100+300 = 1000 -> 3000/4000 = 0.75
    assert m["prompt_cache_hit_rate"] == 0.75

    # Rounds: 8 total -> 3 healthy, 1 user_stopped, 1 client_disconnected, 1 paused, 2 abnormal
    assert m["total_rounds"] == 8
    assert m["healthy_rounds"] == 3
    assert m["healthy_round_rate"] == 0.375
    assert m["user_stopped_rounds"] == 1
    assert m["user_stopped_rate"] == 0.125
    assert m["client_disconnected_rounds"] == 1
    assert m["client_disconnected_rate"] == 0.125
    assert m["paused_rounds"] == 1
    assert m["paused_rate"] == 0.125
    assert m["pauses"] == [{"reason": "run_deadline_exceeded", "count": 1, "rate": 0.125}]
    assert payload["delta"]["paused_rate"] == 0.125
    assert m["abnormal_stop_rounds"] == 2
    assert m["abnormal_stop_rate"] == 0.25
    assert {item["reason"]: item["count"] for item in m["abnormal_stops"]} == {
        "unexecuted_tool_text": 1,
        "tool_failure_circuit_open": 1,
    }

    # Edit undo & delete restore
    assert m["ai_edit_cards"] == 2
    assert m["ai_edit_undone"] == 1
    assert m["ai_edit_undo_rate"] == 0.5
    assert m["ai_delete_cards"] == 2
    assert m["ai_delete_restored"] == 1
    assert m["ai_delete_restore_rate"] == 0.5

    # Feedback
    assert m["feedback_up"] == 2
    assert m["feedback_down"] == 3
    assert m["feedback_total"] == 5
    assert m["thumbs_up_rate"] == 0.4
    assert m["top_dislike_presets"] == [
        {"preset": "too_slow", "count": 2},
        {"preset": "off_topic", "count": 1},
    ]

    # Creator value
    assert m["ttfv_p50_minutes"] == 15.0
    assert m["ttfv_samples"] == 2
    # W1 returning: prior week had {returning_writer, churned_writer, writer_a (v1 of Chapter 1 at -10d)}
    # Actually proj_a belongs to writer_a and had v1 at NOW - 10d -> 3 prior writers, 2 returned (returning_writer + writer_a)
    assert m["w1_eligible_writers"] == 3
    assert m["w1_returning_writers"] == 2
    assert m["w1_retention_rate"] == 0.6667
    assert m["chapters_written"] == 2
    assert m["net_words_written"] == 1500
    assert m["mobile_users"] == 1
    assert m["desktop_users"] == 1
    assert m["mobile_share"] == 0.5

    # Prior period & delta
    prev = payload["previous"]["metrics"]
    assert prev["healthy_round_rate"] == 1.0
    assert prev["thumbs_up_rate"] == 1.0
    assert payload["delta"]["healthy_round_rate"] == -0.625
    assert payload["delta"]["thumbs_up_rate"] == -0.6
    assert payload["delta"]["ai_edit_undo_rate"] == 0.5
    assert payload["delta"]["ttft_p95_ms"] == 7000

    # Daily trend sums to 8 rounds across 7 Beijing days
    assert len(payload["daily"]) == 7
    assert sum(day["rounds"] for day in payload["daily"]) == 8


@pytest.mark.integration
async def test_chat_votes_endpoint_filters_paginates_and_never_leaks_content(
    client: AsyncClient,
    db_session: Session,
    monkeypatch,
):
    monkeypatch.setattr("services.usage.admin_ux_metrics_service.utcnow", lambda: NOW)
    admin = _user(db_session, "votes_admin", NOW - timedelta(days=10), admin=True)
    writer = _user(db_session, "votes_writer", NOW - timedelta(days=10))
    _p1, sess_writer = _project_and_session(db_session, writer, "P1", NOW - timedelta(days=5))
    _p2, sess_admin = _project_and_session(db_session, admin, "PA", NOW - timedelta(days=5))

    _assistant_message(
        db_session,
        sess_writer,
        NOW - timedelta(hours=3),
        content="PRIVATE_NOVEL_CHAPTER_TEXT_1",
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "up", "preset": None, "comment": "Nice!", "updated_at": (NOW - timedelta(hours=3)).isoformat()},
        },
    )
    _assistant_message(
        db_session,
        sess_writer,
        NOW - timedelta(hours=2),
        content="PRIVATE_NOVEL_CHAPTER_TEXT_2",
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "down", "preset": "inaccurate", "comment": "Wrong character name", "updated_at": (NOW - timedelta(hours=2)).isoformat()},
        },
    )
    _assistant_message(
        db_session,
        sess_writer,
        NOW - timedelta(hours=1),
        content="PRIVATE_NOVEL_CHAPTER_TEXT_3",
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "down", "preset": "inaccurate", "comment": "Repeated scene", "updated_at": (NOW - timedelta(hours=1)).isoformat()},
        },
    )
    # Superuser vote excluded
    _assistant_message(
        db_session,
        sess_admin,
        NOW - timedelta(minutes=30),
        content="PRIVATE_ADMIN_TEXT",
        metadata={
            "stop_reason": "end_turn",
            "feedback": {"vote": "down", "preset": "admin_secret", "comment": "Admin vote"},
        },
    )

    headers = await _headers(client, admin)

    # All votes, page_size=2 -> page 1 has 2 newest, page 2 has 1
    resp_all = await client.get("/api/admin/feedback/chat-votes?days=7&vote=all&page=1&page_size=2", headers=headers)
    assert resp_all.status_code == 200
    raw_body = resp_all.text
    assert "PRIVATE_NOVEL_CHAPTER_TEXT" not in raw_body
    assert "SECRET_REASONING" not in raw_body
    assert "admin_secret" not in raw_body

    data = resp_all.json()
    assert data["summary"] == {
        "up": 1,
        "down": 2,
        "total_votes": 3,
        "up_rate": 0.3333,
        "preset_counts": [{"preset": "inaccurate", "count": 2}],
    }
    assert data["total"] == 3
    assert len(data["items"]) == 2
    assert set(data["items"][0].keys()) == {
        "message_id",
        "user_id",
        "username",
        "vote",
        "preset",
        "comment",
        "created_at",
    }
    assert data["items"][0]["comment"] == "Repeated scene"

    # Filter vote=down
    resp_down = await client.get("/api/admin/feedback/chat-votes?days=7&vote=down&page=1&page_size=20", headers=headers)
    assert resp_down.status_code == 200
    down_data = resp_down.json()
    assert down_data["total"] == 2
    assert all(item["vote"] == "down" for item in down_data["items"])
    # Summary still reflects full window
    assert down_data["summary"]["up"] == 1
    assert down_data["summary"]["down"] == 2

    # Direct service check for page 2
    page2 = list_chat_feedback_votes(db_session, days=7, vote="all", page=2, page_size=2, now=NOW)
    assert len(page2["items"]) == 1
    assert page2["items"][0]["vote"] == "up"


@pytest.mark.integration
async def test_ux_health_friction_ranks_problems_by_affected_customers(client: AsyncClient, db_session: Session):
    created = NOW - timedelta(days=60)
    writers = [_user(db_session, f"friction_writer_{index}", created) for index in range(3)]
    admin = _user(db_session, "friction_admin", created, admin=True)
    last_at = datetime(2026, 10, 7, 1, 0)

    def friction(user: User, day: date, code: str, occurrences: int, surface: str = "POST /upload") -> None:
        db_session.add(UserFrictionDaily(
            day=day, user_id=user.id, surface=surface, code=code, occurrences=occurrences,
            first_at=last_at - timedelta(hours=1), last_at=last_at, detail={},
        ))

    today = date(2026, 10, 7)
    first_day = date(2026, 10, 1)
    for writer in writers[:2]:
        friction(writer, today, "ERR_FILE_TOO_LARGE", 1)
    # The same account on two days is one affected user.
    friction(writers[0], first_day, "ERR_FILE_TOO_LARGE", 3)
    friction(writers[2], today, "ERR_RESOURCE_CONFLICT", 40)
    friction(writers[2], first_day - timedelta(days=1), "ERR_VALIDATION_ERROR", 9)
    friction(admin, today, "ERR_RESOURCE_CONFLICT", 500)
    for index in range(TOP_FRICTION_LIMIT):
        friction(writers[2], today, f"HTTP_4{index:02d}", 1, surface="GET /other")
    db_session.commit()

    week = get_ux_health_dashboard(db_session, days=7, now=NOW)["friction"]
    assert week["items"][:2] == [
        {"code": "ERR_FILE_TOO_LARGE", "surface": "POST /upload", "affected_users": 2, "occurrences": 5, "last_at": last_at},
        {"code": "ERR_RESOURCE_CONFLICT", "surface": "POST /upload", "affected_users": 1, "occurrences": 40, "last_at": last_at},
    ]
    assert len(week["items"]) == TOP_FRICTION_LIMIT
    assert (week["problem_count"], week["affected_users"], week["occurrences"]) == (22, 3, 65)

    fortnight = get_ux_health_dashboard(db_session, days=14, now=NOW)["friction"]
    assert (fortnight["problem_count"], fortnight["occurrences"]) == (23, 74)

    # Exactly midnight Beijing: the day that just began is in the window.
    midnight = get_ux_health_dashboard(db_session, days=7, now=datetime(2026, 10, 6, 16, 0, tzinfo=UTC))
    assert midnight["friction"]["problem_count"] == 22

    login = await client.post(
        "/api/auth/login", data={"username": "friction_admin", "password": "password123"}
    )
    response = await client.get(
        "/api/admin/dashboard/ux-health?days=7", headers={"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    assert response.status_code == 200
    assert set(response.json()["friction"]) == {"affected_users", "occurrences", "problem_count", "items"}


@pytest.mark.integration
def test_ux_health_30_days_has_bounded_query_count(db_session: Session):
    statements = 0

    def count_statement(*_args):
        nonlocal statements
        statements += 1

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", count_statement)
    try:
        payload = get_ux_health_dashboard(db_session, days=30, now=NOW)
    finally:
        event.remove(bind, "before_cursor_execute", count_statement)

    assert len(payload["daily"]) == 30
    assert statements <= 20


@pytest.mark.integration
def test_ux_health_and_votes_stream_multi_mb_rows_with_yield_per(
    db_session: Session,
    monkeypatch,
):
    """Multi-MB message_metadata/tool_calls must stream via yield_per and skip non-card tool_calls."""
    from sqlalchemy.exc import DataError

    import services.usage.admin_ux_metrics_service as ux_svc

    writer = _user(db_session, "ux_stream_writer", NOW - timedelta(days=10))
    _proj, chat_sess = _project_and_session(db_session, writer, "Large Novel", NOW - timedelta(days=5))

    big_prose = "长篇正文内容" * 50_000  # ~300k chars (~900 KB UTF-8) per blob
    big_thinking = "深度思考过程" * 40_000

    # 1. Read-only query_files turn (no edit/write/delete cards) with giant blobs
    _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=3),
        metadata={
            "stop_reason": "end_turn",
            "display_events": [{"type": "thinking_content", "content": big_thinking}],
            "feedback": {"vote": "up", "comment": "Good analysis", "created_at": (NOW - timedelta(hours=3)).isoformat()},
        },
        tool_calls=[
            {
                "id": "tc-read",
                "name": "query_files",
                "status": "success",
                "result": [{"id": "f-1", "title": "Ch 1", "file_type": "draft", "content": big_prose}],
            }
        ],
    )
    # 2. Mixed read + edit/delete turn with giant query_files blob alongside undo/restore cards
    _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=2),
        metadata={
            "stop_reason": "end_turn",
            "display_events": [{"type": "thinking_content", "content": big_thinking}],
            "feedback": {"vote": "down", "preset": "too_slow", "comment": "Slow", "created_at": (NOW - timedelta(hours=2)).isoformat()},
        },
        tool_calls=[
            {
                "id": "tc-read-2",
                "name": "query_files",
                "status": "success",
                "result": [{"id": "f-2", "title": "Ch 2", "file_type": "draft", "content": big_prose}],
            },
            {
                "id": "tc-edit",
                "name": "edit_file",
                "status": "success",
                "result": {"data": {"id": "f-2", "undo": {"before_version_number": 1, "undone": True}}},
            },
            {
                "id": "tc-del",
                "name": "delete_file",
                "status": "success",
                "result": {"id": "f-3", "mutation_applied": True, "restored": True},
            },
        ],
    )
    # 3. Malformed JSON metadata/tool_calls row must never crash metrics
    bad_msg = ChatMessage(
        session_id=chat_sess.id,
        role="assistant",
        content="corrupt",
        message_metadata="{not-valid-json",
        tool_calls="[not-valid-json",
        created_at=_naive(NOW - timedelta(hours=1)),
    )
    db_session.add(bad_msg)
    db_session.commit()

    recorded_exec_options: list[dict] = []
    seen_tool_call_values: list[str | None] = []
    ux_health_toast_queries: list[str] = []
    metadata_queries_with_tool_calls: list[str] = []
    original_exec = db_session.exec

    def spy_exec(stmt, *args, **kwargs):
        opts = kwargs.get("execution_options")
        if opts:
            recorded_exec_options.append(dict(opts))
        result = original_exec(stmt, *args, **kwargs)
        sql_text = str(stmt)
        if "chat_message.message_metadata" in sql_text and "chat_message.tool_calls" in sql_text:
            metadata_queries_with_tool_calls.append(sql_text)
        if "chat_message.message_metadata" in sql_text or "chat_message.tool_calls" in sql_text:
            ux_health_toast_queries.append(sql_text)
        if "chat_message.tool_calls" in sql_text:
            # Intercept streamed tuples without altering yield_per semantics
            class _SpyResult:
                def __iter__(self_inner):
                    for row in result:
                        seen_tool_call_values.append(row[1])
                        yield row

                def close(self_inner):
                    result.close()

            return _SpyResult()
        return result

    monkeypatch.setattr(db_session, "exec", spy_exec)
    payload = get_ux_health_dashboard(db_session, days=7, now=NOW)
    # Fast path via chat_message_ux_summary must NEVER select message_metadata or tool_calls!
    assert ux_health_toast_queries == []

    votes = list_chat_feedback_votes(db_session, days=7, vote="all", now=NOW)

    m = payload["current"]["metrics"]
    assert m["total_rounds"] == 3
    assert m["healthy_rounds"] == 2
    assert m["abnormal_stop_rounds"] == 1
    assert m["ai_edit_cards"] == 1
    assert m["ai_edit_undone"] == 1
    assert m["ai_delete_cards"] == 1
    assert m["ai_delete_restored"] == 1
    assert m["feedback_up"] == 1
    assert m["feedback_down"] == 1
    assert votes["summary"]["total_votes"] == 2

    # Simulate un-backfilled legacy rows by clearing chat_message_ux_summary:
    # fallback path must stream via yield_per, keep metadata/tool_calls decoupled,
    # skip read-only/corrupt tool_calls, and match summary metrics identically.
    from sqlalchemy import delete as sa_delete

    from models import ChatMessageUxSummary

    original_exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()

    recorded_exec_options.clear()
    seen_tool_call_values.clear()
    metadata_queries_with_tool_calls.clear()

    unbackfilled_payload = get_ux_health_dashboard(db_session, days=7, now=NOW)
    assert any(opt.get("yield_per") == ux_svc._STREAM_CHAT_BATCH_SIZE for opt in recorded_exec_options)
    assert any(opt.get("yield_per") == ux_svc._STREAM_PG_PROJECTED_BATCH_SIZE for opt in recorded_exec_options)
    assert metadata_queries_with_tool_calls == []
    assert len(seen_tool_call_values) == 1
    assert seen_tool_call_values[0] is not None
    assert unbackfilled_payload["current"]["metrics"] == payload["current"]["metrics"]

    # Verify PostgreSQL projection path falls back cleanly on DataError (e.g. corrupt JSON row)
    pg_attempts = 0

    def fail_pg_projected_exec(stmt, *args, **kwargs):
        nonlocal pg_attempts
        sql_text = str(stmt)
        if "projected_metadata" in sql_text or "projected_feedback" in sql_text:
            pg_attempts += 1
            raise DataError("SELECT ...", {}, Exception("invalid input syntax for type json"))
        return original_exec(stmt, *args, **kwargs)

    monkeypatch.setattr(db_session, "exec", fail_pg_projected_exec)
    fallback_payload = get_ux_health_dashboard(db_session, days=7, now=NOW)
    fallback_votes = list_chat_feedback_votes(db_session, days=7, vote="all", now=NOW)

    assert pg_attempts == 2  # Uncovered hot rows only. The empty archive needs no JSON query.
    assert fallback_payload["current"]["metrics"] == payload["current"]["metrics"]
    assert fallback_votes["summary"] == votes["summary"]


@pytest.mark.integration
def test_chat_message_ux_summary_syncs_across_mutations_and_backfill(db_session: Session):
    """chat_message_ux_summary stays in sync across insert, feedback, undo/restore, load_only, and backfill."""
    from sqlalchemy import delete as sa_delete
    from sqlalchemy.orm import load_only
    from sqlmodel import select

    from models import ChatMessageUxSummary
    from services.chat_feedback_service import chat_feedback_service
    from services.chat_tool_cards import record_delete_card_restored, record_edit_card_undone
    from services.usage.chat_message_ux_summary_backfill import (
        backfill_chat_message_ux_summaries,
        count_pending_chat_message_ux_summaries,
    )

    writer = _user(db_session, "ux_sync_writer", NOW - timedelta(days=5))
    proj, chat_sess = _project_and_session(db_session, writer, "Sync Novel", NOW - timedelta(days=3))
    after_token = NOW - timedelta(hours=2)

    msg = _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=2),
        metadata={"stop_reason": "end_turn"},
        tool_calls=[
            {
                "id": "tc-edit-sync",
                "name": "edit_file",
                "status": "success",
                "result": {
                    "data": {
                        "id": "file-1",
                        "undo": {
                            "before_version_number": 1,
                            "expected_after_updated_at": after_token.isoformat(),
                            "undone": False,
                        },
                    }
                },
            },
            {
                "id": "tc-del-sync",
                "name": "delete_file",
                "status": "success",
                "result": {"id": "file-2", "mutation_applied": True, "restored": False},
            },
        ],
    )

    summary = db_session.get(ChatMessageUxSummary, msg.id)
    assert summary is not None
    assert summary.round_category == "healthy"
    assert summary.feedback_vote is None
    assert summary.ai_edit_cards == 1
    assert summary.ai_edit_undone == 0
    assert summary.ai_delete_cards == 1
    assert summary.ai_delete_restored == 0

    # 1. Feedback update syncs vote + preset
    chat_feedback_service.submit_feedback(
        session=db_session,
        current_user=writer,
        message_id=msg.id,
        vote="down",
        preset="too_slow",
        comment="slow response",
    )
    db_session.expire_all()
    summary = db_session.get(ChatMessageUxSummary, msg.id)
    assert summary is not None
    assert summary.feedback_vote == "down"
    assert summary.feedback_preset == "too_slow"

    # 2. Edit undo & delete restore card updates sync counters
    assert record_edit_card_undone(
        db_session,
        user_id=writer.id,
        project_id=proj.id,
        file_id="file-1",
        message_id=msg.id,
        tool_use_id="tc-edit-sync",
        before_version_number=1,
        expected_after_updated_at=after_token,
    )
    assert record_delete_card_restored(
        db_session,
        user_id=writer.id,
        project_id=proj.id,
        file_id="file-2",
        message_id=msg.id,
        tool_use_id="tc-del-sync",
    )
    db_session.expire_all()
    summary = db_session.get(ChatMessageUxSummary, msg.id)
    assert summary is not None
    assert summary.ai_edit_undone == 1
    assert summary.ai_delete_restored == 1

    # 3. Partial load_only update (chat_storage archival pattern) must not fail or corrupt summary
    locked = db_session.exec(
        select(ChatMessage)
        .options(load_only(ChatMessage.id, ChatMessage.tool_calls))
        .where(ChatMessage.id == msg.id)
    ).one()
    locked.tool_calls = locked.tool_calls  # no-op touch on load_only object
    db_session.add(locked)
    db_session.commit()

    # 4. Deleting summary and running backfill restores identical row
    db_session.exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()
    assert count_pending_chat_message_ux_summaries(db_session.connection()) == 1
    backfilled = backfill_chat_message_ux_summaries(db_session.connection(), batch_size=10)
    db_session.commit()
    assert backfilled == 1
    assert count_pending_chat_message_ux_summaries(db_session.connection()) == 0

    rebuilt = db_session.get(ChatMessageUxSummary, msg.id)
    assert rebuilt is not None
    assert rebuilt.round_category == "healthy"
    assert rebuilt.feedback_vote == "down"
    assert rebuilt.feedback_preset == "too_slow"
    assert rebuilt.ai_edit_cards == 1
    assert rebuilt.ai_edit_undone == 1
    assert rebuilt.ai_delete_cards == 1
    assert rebuilt.ai_delete_restored == 1


def test_postgres_autocommit_backfill_skips_savepoint():
    """Inside Alembic's autocommit_block(), SQLAlchemy reports in_transaction()=True
    on a fake transaction while PostgreSQL is in AUTOCOMMIT; backfill must never emit SAVEPOINT."""
    from types import SimpleNamespace

    from services.usage.chat_message_ux_summary_backfill import backfill_chat_message_ux_summaries

    executed_sql: list[str] = []
    select_calls = 0

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakePgAutocommitConnection:
        dialect = SimpleNamespace(name="postgresql")

        def get_execution_options(self):
            return {"isolation_level": "AUTOCOMMIT"}

        def get_isolation_level(self):
            return "AUTOCOMMIT"

        def in_transaction(self):
            return True

        def begin_nested(self):
            raise AssertionError("SAVEPOINT must not be used in AUTOCOMMIT mode")

        def execute(self, stmt, params=None):
            nonlocal select_calls
            sql = str(stmt)
            executed_sql.append(sql)
            if "SELECT cm.id" in sql:
                select_calls += 1
                return _FakeResult([("m1",), ("m2",)] if select_calls == 1 else [])
            return _FakeResult([])

    processed = backfill_chat_message_ux_summaries(
        _FakePgAutocommitConnection(),  # type: ignore[arg-type]
        batch_size=10,
        commit_each_batch=False,
    )
    assert processed == 2
    assert any("INSERT INTO chat_message_ux_summary" in sql for sql in executed_sql)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        # Clean completion stays healthy
        ({"stop_reason": "end_turn", "stop_outcome": {"reason": "completed"}}, ("healthy", None)),
        # Collaboration 12-iteration cap with stop_reason='end_turn' must NOT be healthy
        (
            {
                "stop_reason": "end_turn",
                "stop_outcome": {"reason": "incomplete", "charged": True, "saved_output": True},
                "status_cards": [
                    {"type": "iteration_exhausted", "layer": "collaboration", "iterationsUsed": 12, "maxIterations": 12}
                ],
            },
            ("abnormal", "iteration_exhausted"),
        ),
        # Empty-file correction exhaustion (even after rollback leaves no unwritten_files)
        (
            {
                "stop_reason": "end_turn",
                "stop_outcome": {"reason": "incomplete", "charged": True, "saved_output": False},
                "status_cards": [
                    {
                        "type": "iteration_exhausted",
                        "layer": "empty_file_correction",
                        "rolledBackFiles": [{"id": "f1", "title": "第1章"}],
                    }
                ],
            },
            ("abnormal", "empty_file_correction"),
        ),
        # A whole-chapter rewrite that was not saved is a failure of its own, not a pause
        (
            {
                "stop_reason": "end_turn",
                "status_cards": [
                    {
                        "type": "iteration_exhausted",
                        "layer": "chapter_replacement_unsaved",
                        "unsavedFiles": [{"id": "f1", "title": "第1章"}],
                    }
                ],
            },
            ("abnormal", "chapter_replacement_unsaved"),
        ),
        # Wall-clock pause card under end_turn maps to run_deadline_exceeded
        (
            {
                "stop_reason": "end_turn",
                "status_cards": [
                    {"type": "iteration_exhausted", "layer": "collaboration", "limit": "wall_clock"}
                ],
            },
            ("abnormal", "run_deadline_exceeded"),
        ),
        # Unexecuted tool text card even if stop_outcome was not persisted
        (
            {
                "stop_reason": "end_turn",
                "status_cards": [{"type": "iteration_exhausted", "layer": "unexecuted_tool_text"}],
            },
            ("abnormal", "unexecuted_tool_text"),
        ),
        # Tool call layer card under end_turn maps to max_turns_exceeded
        (
            {
                "stop_reason": "end_turn",
                "status_cards": [{"type": "iteration_exhausted", "layer": "tool_call"}],
            },
            ("abnormal", "max_turns_exceeded"),
        ),
        # Incomplete stop_outcome without status cards still counts as abnormal
        (
            {"stop_reason": "end_turn", "stop_outcome": {"reason": "incomplete"}},
            ("abnormal", "incomplete"),
        ),
        # Unwritten files without exhaustion cards keeps unwritten_files reason
        (
            {
                "stop_reason": "end_turn",
                "stop_outcome": {"reason": "incomplete", "unwritten_files": [{"id": "f1", "title": "Ch1"}]},
            },
            ("abnormal", "unwritten_files"),
        ),
    ],
)
def test_classify_round_marks_iteration_exhausted_and_incomplete_rounds_abnormal(metadata, expected):
    from models.chat_message_ux_summary import classify_round

    assert classify_round(metadata) == expected


@pytest.mark.integration
@pytest.mark.parametrize(
    ("cards", "reason"),
    [
        (["chapter_replacement_unsaved"], "chapter_replacement_unsaved"),
        (["collaboration", "chapter_replacement_unsaved"], "chapter_replacement_unsaved"),
        (["chapter_replacement_unsaved", "empty_file_correction"], "empty_file_correction"),
        (["tool_call"], "max_turns_exceeded"),
        (["collaboration"], "iteration_exhausted"),
    ],
)
def test_backfill_sql_and_python_agree_on_exhaustion_layers(db_session: Session, cards, reason):
    from sqlalchemy import delete as sa_delete

    from models import ChatMessageUxSummary
    from models.chat_message_ux_summary import PAUSE_REASONS
    from services.usage.chat_message_ux_summary_backfill import backfill_chat_message_ux_summaries

    writer = _user(db_session, "ux_layer_writer", NOW - timedelta(days=5))
    _, chat_sess = _project_and_session(db_session, writer, "Layer Novel", NOW - timedelta(days=2))
    msg = _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=1),
        metadata={
            "stop_reason": "end_turn",
            "status_cards": [{"type": "iteration_exhausted", "layer": layer} for layer in cards],
        },
    )
    live = db_session.get(ChatMessageUxSummary, msg.id)
    assert (live.round_category, live.abnormal_reason) == ("abnormal", reason)

    db_session.exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()
    assert backfill_chat_message_ux_summaries(db_session.connection(), batch_size=10) == 1
    db_session.commit()
    db_session.expire_all()
    rebuilt = db_session.get(ChatMessageUxSummary, msg.id)
    assert (rebuilt.round_category, rebuilt.abnormal_reason) == ("abnormal", reason)
    assert "chapter_replacement_unsaved" not in PAUSE_REASONS


@pytest.mark.integration
def test_pauses_and_failures_split_the_same_way_with_and_without_summary_rows(db_session: Session):
    from sqlalchemy import delete as sa_delete

    from models import ChatMessageUxSummary

    writer = _user(db_session, "ux_pause_writer", NOW - timedelta(days=5))
    _, chat_sess = _project_and_session(db_session, writer, "Pause Novel", NOW - timedelta(days=2))
    pauses = {"run_deadline_exceeded", "iteration_exhausted", "max_turns_exceeded", "model_call_budget_exhausted"}
    failures = {"error", "tool_failure_circuit_open", "leaked_tool_call_early_stop", "no_progress"}
    others = {"end_turn", "user_stopped", "client_disconnected"}
    messages = {
        reason: _assistant_message(db_session, chat_sess, NOW - timedelta(hours=1), metadata={"stop_reason": reason})
        for reason in sorted(pauses | failures | others)
    }

    def check(metrics, *, failed_reasons):
        assert {item["reason"] for item in metrics["pauses"]} == pauses
        assert {item["reason"] for item in metrics["abnormal_stops"]} == failed_reasons
        assert metrics["paused_rounds"] == len(pauses)
        assert metrics["abnormal_stop_rounds"] == len(failures)
        assert metrics["total_rounds"] == len(messages) == sum(
            metrics[key]
            for key in (
                "healthy_rounds",
                "paused_rounds",
                "abnormal_stop_rounds",
                "user_stopped_rounds",
                "client_disconnected_rounds",
            )
        )

    check(get_ux_health_dashboard(db_session, days=7, now=NOW)["current"]["metrics"], failed_reasons=failures)

    # A row without a recorded reason is still a failure, and the groups still add up.
    summary = db_session.get(ChatMessageUxSummary, messages["error"].id)
    summary.abnormal_reason = None
    db_session.add(summary)
    db_session.commit()
    check(
        get_ux_health_dashboard(db_session, days=7, now=NOW)["current"]["metrics"],
        failed_reasons=failures - {"error"},
    )

    db_session.exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()
    check(get_ux_health_dashboard(db_session, days=7, now=NOW)["current"]["metrics"], failed_reasons=failures)


@pytest.mark.integration
def test_ux_health_dashboard_and_fallback_classify_iteration_exhausted_as_abnormal(
    db_session: Session,
):
    """End-to-end verification across chat_message_ux_summary fast path and un-backfilled fallback."""
    from sqlalchemy import delete as sa_delete

    from models import ChatMessageUxSummary

    writer = _user(db_session, "ux_exhausted_writer", NOW - timedelta(days=5))
    _, chat_sess = _project_and_session(db_session, writer, "Exhausted Novel", NOW - timedelta(days=2))

    # 1. Clean healthy end_turn
    _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=3),
        metadata={"stop_reason": "end_turn", "stop_outcome": {"reason": "completed"}},
    )
    # 2. Collaboration cap hit (0-char chat text + iteration_exhausted card, stop_reason='end_turn')
    collab_msg = _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=2),
        content="",
        metadata={
            "stop_reason": "end_turn",
            "stop_outcome": {"reason": "incomplete", "charged": True, "saved_output": True},
            "status_cards": [
                {"type": "iteration_exhausted", "layer": "collaboration", "iterationsUsed": 12, "maxIterations": 12}
            ],
        },
    )
    # 3. Empty file correction exhaustion (stop_reason='end_turn')
    empty_msg = _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=1),
        content="",
        metadata={
            "stop_reason": "end_turn",
            "stop_outcome": {"reason": "incomplete", "charged": True, "saved_output": False},
            "status_cards": [
                {"type": "iteration_exhausted", "layer": "empty_file_correction", "rolledBackFiles": []}
            ],
        },
    )

    collab_summary = db_session.get(ChatMessageUxSummary, collab_msg.id)
    empty_summary = db_session.get(ChatMessageUxSummary, empty_msg.id)
    assert collab_summary is not None
    assert collab_summary.round_category == "abnormal"
    assert collab_summary.abnormal_reason == "iteration_exhausted"
    assert empty_summary is not None
    assert empty_summary.round_category == "abnormal"
    assert empty_summary.abnormal_reason == "empty_file_correction"

    fast_payload = get_ux_health_dashboard(db_session, days=7, now=NOW)
    m = fast_payload["current"]["metrics"]
    assert m["total_rounds"] == 3
    assert m["healthy_rounds"] == 1
    # The run limit is a pause the author can continue; the rolled back empty file is a failure.
    assert m["paused_rounds"] == 1
    assert {item["reason"]: item["count"] for item in m["pauses"]} == {"iteration_exhausted": 1}
    assert m["abnormal_stop_rounds"] == 1
    assert {item["reason"]: item["count"] for item in m["abnormal_stops"]} == {"empty_file_correction": 1}

    # Clear summary table -> un-backfilled fallback path must produce identical metrics
    db_session.exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()
    fallback_payload = get_ux_health_dashboard(db_session, days=7, now=NOW)
    assert fallback_payload["current"]["metrics"] == fast_payload["current"]["metrics"]


@pytest.mark.integration
def test_ux_health_and_summary_count_batch_replace_files_undo_cards(db_session: Session):
    """P1-1: batch_replace_files per-file undo anchors count in UX summary, dashboard, fallback, and PG backfill SQL."""
    from sqlalchemy import delete as sa_delete

    from models import ChatMessageUxSummary
    from models.chat_message_ux_summary import build_chat_message_ux_summary_row, count_tool_cards
    from services.usage.admin_ux_metrics_service import _TOOL_CARD_MARKERS
    from services.usage.chat_message_ux_summary_backfill import _PG_INSERT_BATCH_SQL

    assert '"batch_replace_files"' in _TOOL_CARD_MARKERS
    backfill_sql = str(_PG_INSERT_BATCH_SQL)
    assert '"batch_replace_files"' in backfill_sql
    assert "COALESCE(" in backfill_sql and "THEN (d.data->>'modified_files')::numeric <> 0" in backfill_sql

    # Omitted dry_run / modified_files keys must still count files[].undo cleanly (matches COALESCE/CASE SQL).
    assert count_tool_cards(
        [
            {
                "id": "tc-batch-minimal",
                "name": "batch_replace_files",
                "status": "success",
                "result": {"files": [{"id": "f-min", "undo": {"before_version_number": 1, "undone": False}}]},
            }
        ]
    ) == (1, 0, 0, 0)

    # Unit check: normal (2 files, 1 undone) + partial (1 file, not undone) + dry_run (excluded) + modified_files=0 (excluded)
    calls = [
        {
            "id": "tc-batch-live",
            "name": "batch_replace_files",
            "status": "success",
            "result": {
                "data": {
                    "dry_run": False,
                    "modified_files": 2,
                    "files": [
                        {"id": "f1", "undo": {"before_version_number": 1, "undone": True}},
                        {"id": "f2", "undo": {"before_version_number": 2, "undone": False}},
                    ],
                }
            },
        },
        {
            "id": "tc-batch-partial",
            "name": "batch_replace_files",
            "status": "partial",
            "result": {
                "dry_run": False,
                "modified_files": 1,
                "files": [{"id": "f3", "undo": {"before_version_number": 3, "undone": False}}],
            },
        },
        {
            "id": "tc-batch-dry",
            "name": "batch_replace_files",
            "status": "success",
            "result": {
                "dry_run": True,
                "modified_files": 0,
                "files": [{"id": "f4", "undo": {"before_version_number": 4, "undone": False}}],
            },
        },
        {
            "id": "tc-batch-zero",
            "name": "batch_replace_files",
            "status": "success",
            "result": {
                "dry_run": False,
                "modified_files": 0,
                "files": [{"id": "f5", "undo": {"before_version_number": 5, "undone": False}}],
            },
        },
        {
            "id": "tc-batch-err",
            "name": "batch_replace_files",
            "status": "error",
            "result": {
                "dry_run": False,
                "modified_files": 1,
                "files": [{"id": "f6", "undo": {"before_version_number": 6, "undone": False}}],
            },
        },
    ]
    assert count_tool_cards(calls) == (3, 1, 0, 0)

    row = build_chat_message_ux_summary_row(
        message_id="m-batch-1",
        session_id="s-batch-1",
        created_at=_naive(NOW),
        raw_metadata=json.dumps({"stop_reason": "end_turn"}),
        raw_tool_calls=json.dumps(calls),
    )
    assert row["ai_edit_cards"] == 3
    assert row["ai_edit_undone"] == 1

    # End-to-end DB trigger + fast path + un-backfilled fallback parity
    writer = _user(db_session, "ux_batch_writer", NOW - timedelta(days=5))
    _, chat_sess = _project_and_session(db_session, writer, "Batch UX Novel", NOW - timedelta(days=2))
    msg = _assistant_message(
        db_session,
        chat_sess,
        NOW - timedelta(hours=1),
        metadata={"stop_reason": "end_turn"},
        tool_calls=calls,
    )
    summary = db_session.get(ChatMessageUxSummary, msg.id)
    assert summary is not None
    assert summary.ai_edit_cards == 3
    assert summary.ai_edit_undone == 1

    fast = get_ux_health_dashboard(db_session, days=7, now=NOW)["current"]["metrics"]
    assert fast["ai_edit_cards"] == 3
    assert fast["ai_edit_undone"] == 1
    assert fast["ai_edit_undo_rate"] == round(1 / 3, 4)

    db_session.exec(sa_delete(ChatMessageUxSummary))
    db_session.commit()
    fallback = get_ux_health_dashboard(db_session, days=7, now=NOW)["current"]["metrics"]
    assert fallback["ai_edit_cards"] == 3
    assert fallback["ai_edit_undone"] == 1
    assert fallback["ai_edit_undo_rate"] == round(1 / 3, 4)

@pytest.mark.integration
def test_feedback_window_skips_large_fields_until_there_are_candidate_ids(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    from sqlalchemy import delete

    from models import ChatMessageArchive, ChatMessageUxSummary
    from services.usage import admin_ux_metrics_service as ux

    writer = _user(db_session, "narrow_votes", NOW - timedelta(days=31))
    _, chat = _project_and_session(db_session, writer, "narrow", NOW - timedelta(days=30))
    _assistant_message(db_session, chat, NOW - timedelta(hours=1), metadata={"padding": "x" * 100_000})
    _assistant_message(db_session, chat, NOW - timedelta(days=8), metadata={"feedback": {"vote": "up"}})

    reads = []

    def capture(_conn, _cursor, sql, *_args):
        if "message_metadata" in sql:
            reads.append(sql)

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        empty = list_chat_feedback_votes(db_session, days=7, now=NOW)
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert empty["total"] == 0
    assert not reads, "covered windows without votes should not read any message metadata"

    legacy = _assistant_message(
        db_session, chat, NOW - timedelta(hours=2),
        metadata={"feedback": {"vote": "up", "comment": "hot"}},
    )
    db_session.execute(delete(ChatMessageUxSummary).where(ChatMessageUxSummary.message_id == legacy.id))
    db_session.add_all([
        ChatMessageArchive(
            id="legacy-cold", session_id=chat.id, role="assistant", content="",
            created_at=_naive(NOW - timedelta(hours=3)),
            message_metadata=json.dumps({"feedback": {"vote": "down", "preset": "too_slow"}}),
        ),
        ChatMessageArchive(
            id="corrupt", session_id=chat.id, role="assistant", content="",
            created_at=_naive(NOW - timedelta(hours=4)), message_metadata='{"feedback": ',
        ),
    ])
    db_session.commit()
    monkeypatch.setattr(ux, "_MISSING_ID_CHUNK_SIZE", 1)
    both = list_chat_feedback_votes(db_session, days=7, now=NOW)
    assert [row["message_id"] for row in both["items"]] == [legacy.id, "legacy-cold"]
    assert both["summary"]["preset_counts"] == [{"preset": "too_slow", "count": 1}]
    assert both["summary"]["total_votes"] == 2
    # The wider window has one voted summary and the same two unbackfilled votes.
    wider = list_chat_feedback_votes(db_session, days=14, vote="down", now=NOW)
    assert wider["summary"]["total_votes"] == 3
    assert [row["message_id"] for row in wider["items"]] == ["legacy-cold"]
    monkeypatch.setattr(ux, "has_chat_message_ux_summary_table", lambda _: False)
    assert list_chat_feedback_votes(db_session, days=7, now=NOW) == both


def test_net_words_do_not_count_existing_text_when_the_baseline_version_made_room(db_session: Session):
    """A full file drops its oldest user versions, including the last one before the period."""
    start = datetime(2026, 9, 1, tzinfo=UTC)
    period = UxPeriod(start, start + timedelta(days=7))
    previous = UxPeriod(start - timedelta(days=7), start)
    user = _user(db_session, "ux_rolling_baseline", start - timedelta(days=40))
    project, _ = _project_and_session(db_session, user, "Rolling", start - timedelta(days=40))
    before, inside = start - timedelta(days=20), start + timedelta(days=2)
    # Baseline kept: 5,000 -> 5,300.
    _file_with_versions(db_session, project, "intact", "draft", [(1, 5000, before), (2, 5200, inside), (3, 5300, inside)])
    # Baseline gone, nothing older left: measured from the period's first remaining version.
    _file_with_versions(db_session, project, "rolled", "draft", [(5, 5010, inside), (6, 5060, inside)], created_at=before)
    # Only a much older version is left before the gap: not a baseline either.
    _file_with_versions(db_session, project, "old base", "draft", [(1, 10, before), (7, 4000, inside), (8, 4025, inside)])
    # A file started inside the period still counts in full.
    _file_with_versions(db_session, project, "new", "draft", [(1, 100, inside), (2, 700, inside)])

    # Also when its own first versions already made room: nothing existed before the period.
    _file_with_versions(db_session, project, "new rolled", "draft", [(7, 1400, inside), (16, 3200, inside)], created_at=inside)

    expected = (5, 300 + 50 + 25 + 700 + 3200)
    assert _query_output_metrics(db_session, period) == expected
    assert _query_output_metrics_pair(db_session, period, previous) == (expected, (0, 0))
    # Each period of the pair decides by its own start.
    following = UxPeriod(period.end, period.end + timedelta(days=7))
    assert _query_output_metrics_pair(db_session, following, period) == ((0, 0), expected)
