"""Regression & query-budget tests for the backend performance speedup sprint.

Verifies exact behavioral parity, cache invalidation safety, event-loop
unblocking, and strict SQL/Redis round-trip budgets across all 12 items.
"""

from __future__ import annotations

import inspect
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, text

import database as db_module
import middleware.rate_limit as rl_mod
import models  # noqa: F401 - register all SQLModel tables
from api import auth as auth_api
from api import files as files_api
from api import public_skills as public_skills_api
from api import skills as skills_api
from api import subscription as subscription_api
from api import verification as verification_api
from api.materials import entities as materials_entities_api
from api.materials import import_ as materials_import_api
from api.materials import search as materials_search_api
from api.materials import upload as materials_upload_api
from api.materials.schemas import BatchImportItem, BatchImportRequest
from models.announcement import ANNOUNCEMENT_CONFIG_ID, AnnouncementConfig
from models.chat_message_ux_summary import ChatMessageUxSummary
from models.entities import ChatMessage, ChatSession, Project, User
from models.file_model import File
from models.file_version import FileVersion
from models.llm_usage import LLMUsageEvent
from models.material_models import (
    Character,
    CharacterRelationship,
    GoldenFinger,
    IngestionJob,
    Novel,
    Story,
    StoryLine,
    WorldView,
)
from models.payment import PaymentOrder
from models.public_skill import PublicSkill
from models.subscription import SubscriptionHistory, SubscriptionPlan, UserSubscription
from services.features.activation_event_service import (
    activation_event_service,
    clear_recorded_events_cache,
)
from services.features.announcement_service import get_enabled_announcement
from services.features.file_version_service import FileVersionService
from services.file_tree_rules import (
    FileRestoreConflictError,
    is_descendant_of,
    restore_deleted_file,
)
from services.skill_package_service import list_active_official_skills
from services.usage.admin_growth_service import get_growth_dashboard
from services.usage.admin_stage_latency_service import (
    _compute_ai_draft_survival,
    trailing_period,
)
from services.usage.admin_ux_metrics_service import (
    _periods,
    _query_output_metrics,
    _query_output_metrics_pair,
    _query_w1_retention,
    _query_w1_retention_pair,
    list_chat_feedback_votes,
)
from tests._pg_test_utils import create_isolated_pg_schema_engine
from utils.text_metrics import count_words


@contextmanager
def _count_sql(engine):
    stats = {"count": 0, "sqls": []}

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        stats["count"] += 1
        stats["sqls"].append(statement)

    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield stats
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def _fresh_engine():
    engine = create_isolated_pg_schema_engine()
    SQLModel.metadata.create_all(engine)
    return engine


def test_1_ai_draft_survival_exact_counts_and_single_query():
    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    created = now - timedelta(days=3)
    with Session(engine) as s:
        s.add(User(id="u1", username="u1", email="u1@example.com", hashed_password="x", is_superuser=False))
        s.flush()
        s.add(Project(id="p1", name="P1", owner_id="u1", is_deleted=False))
        s.flush()
        # f_ai_coedit: AI v1 -> user v2 (survived + co_edited)
        # f_ai_only: AI v1 only (survived, not co_edited)
        # f_ai_deleted: AI v1, file deleted (deleted_or_reverted)
        # f_ai_restored: AI v1 -> restore v2 (deleted_or_reverted)
        # f_ai_wiped: AI v1 (500w) -> user v2 (0w) (deleted_or_reverted)
        # f_user_only: user v1 -> AI v2 (NOT eligible: first_source != ai)
        specs = [
            ("f_ai_coedit", False, [("ai", "create", 500), ("user", "edit", 650)]),
            ("f_ai_only", False, [("ai", "create", 500)]),
            ("f_ai_deleted", True, [("ai", "create", 500), ("user", "edit", 600)]),
            ("f_ai_restored", False, [("ai", "create", 500), ("user", "restore", 400)]),
            ("f_ai_wiped", False, [("ai", "create", 500), ("user", "edit", 0)]),
            ("f_user_only", False, [("user", "create", 500), ("ai", "ai_edit", 800)]),
        ]
        for fid, is_del, vers in specs:
            s.add(
                File(
                    id=fid,
                    project_id="p1",
                    title=fid,
                    file_type="draft",
                    content="x",
                    is_deleted=is_del,
                    created_at=created,
                )
            )
            s.flush()
            for idx, (src, ctype, words) in enumerate(vers, start=1):
                s.add(
                    FileVersion(
                        id=f"{fid}_v{idx}",
                        file_id=fid,
                        project_id="p1",
                        version_number=idx,
                        is_base_version=(idx == 1),
                        content="x",
                        word_count=words,
                        change_source=src,
                        change_type=ctype,
                        created_at=created + timedelta(minutes=idx),
                    )
                )
        s.commit()

        period = trailing_period(7, now)
        with _count_sql(engine) as q:
            res = _compute_ai_draft_survival(s, period, now)

    assert q["count"] == 1
    assert res["eligible_drafts"] == 5
    assert res["survived_drafts"] == 2
    assert res["co_edited_drafts"] == 1
    assert res["deleted_or_reverted_drafts"] == 3


def test_2_growth_dashboard_query_budget_and_exact_metrics():
    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    with Session(engine) as s:
        u1 = User(id="u1", username="u1", email="u1@e.com", hashed_password="x", is_superuser=False, created_at=now - timedelta(days=1))
        u2 = User(id="u2", username="u2", email="u2@e.com", hashed_password="x", is_superuser=False, created_at=now - timedelta(days=2))
        u_prev = User(id="u3", username="u3", email="u3@e.com", hashed_password="x", is_superuser=False, created_at=now - timedelta(days=9))
        s.add_all([u1, u2, u_prev])
        s.flush()
        # Multiple LLM events for u1 (must NOT inflate cohort activation count!)
        for k in range(5):
            s.add(
                LLMUsageEvent(
                    id=f"e1_{k}",
                    user_id="u1",
                    source="chat",
                    model="deepseek-chat",
                    price_band="standard",
                    pricing_version="v1",
                    cache_hit_tokens=10,
                    cache_miss_tokens=20,
                    output_tokens=30,
                    is_backfilled=False,
                    occurred_at=now - timedelta(hours=12 - k),
                )
            )
        s.add(
            PaymentOrder(
                id="po1",
                user_id="u1",
                out_trade_no="otn1",
                plan_name="pro",
                plan_display_name="Pro",
                product_name="Pro Monthly",
                cycle="monthly",
                duration_days=30,
                amount_cents=2900,
                currency="CNY",
                provider="zpay",
                payment_method="alipay",
                status="paid",
                paid_at=now - timedelta(hours=6),
                created_at=now - timedelta(hours=7),
            )
        )
        s.add(
            SubscriptionHistory(
                id="sh1",
                user_id="u2",
                plan_name="pro",
                action="upgraded",
                start_date=now - timedelta(days=1),
                event_metadata={"source": "redemption_code"},
                created_at=now - timedelta(days=1),
            )
        )
        s.commit()

        with _count_sql(engine) as q:
            res = get_growth_dashboard(s, days=7, now=now)

    select_sqls = [sql for sql in q["sqls"] if not sql.lstrip().upper().startswith("SET LOCAL")]
    assert len(select_sqls) == 4
    curr = res["current"]["metrics"]
    assert curr["new_users"] == 2
    assert curr["ai_active_users"] == 1
    assert curr["cohort_activated_users"] == 1
    assert curr["paid_orders"] == 1
    assert curr["paid_users"] == 1
    assert curr["cohort_paid_users"] == 1
    assert curr["grant_upgrade_events"] == 1
    assert res["previous"]["metrics"]["new_users"] == 1


def test_3_event_loop_unblocking_route_signatures():
    # Pure-sync routes must be plain `def` so FastAPI dispatches them to AnyIO's threadpool.
    sync_routes = [
        materials_upload_api.download_upload_file_for_worker,
        materials_entities_api.get_stories,
        skills_api.list_skills,
        skills_api.create_skill,
        skills_api.update_skill,
        skills_api.delete_skill,
        skills_api.get_my_skills,
        skills_api.share_skill,
        skills_api.export_skill,
        skills_api.list_skill_resources,
        skills_api.get_skill_resource_content,
        skills_api.upsert_skill_resource,
        skills_api.delete_skill_resource,
        skills_api.batch_update_skills,
        public_skills_api.get_categories,
        public_skills_api.list_public_skills,
        public_skills_api.get_public_skill,
        public_skills_api.add_skill_to_collection,
        public_skills_api.remove_skill_from_collection,
        auth_api.login,
        auth_api.get_current_user_info,
        verification_api.check_verification,
    ]
    for fn in sync_routes:
        assert not inspect.iscoroutinefunction(fn), f"{fn.__module__}.{fn.__name__} must be sync def"


def test_4_ux_metrics_paired_queries_match_single_period_and_summary_votes():
    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    with Session(engine) as s:
        s.add(User(id="u1", username="writer1", email="w1@e.com", hashed_password="x", is_superuser=False, created_at=now - timedelta(days=30)))
        s.flush()
        s.add(Project(id="p1", name="P1", owner_id="u1", is_deleted=False))
        s.flush()
        s.add(ChatSession(id="cs1", user_id="u1", project_id="p1", is_active=True))
        s.add(File(id="f1", project_id="p1", title="Ch1", file_type="draft", content="hello", is_deleted=False, created_at=now - timedelta(days=25)))
        s.flush()
        # Versions spanning prior-prior week, prior week, and current week
        for idx, (days_ago, words) in enumerate([(18, 100), (10, 300), (2, 750)], start=1):
            s.add(
                FileVersion(
                    id=f"fv_{idx}",
                    file_id="f1",
                    project_id="p1",
                    version_number=idx,
                    is_base_version=True,
                    content="x",
                    word_count=words,
                    change_source="user",
                    change_type="edit",
                    created_at=now - timedelta(days=days_ago),
                )
            )
        # Voted + unvoted assistant messages with summary rows
        for idx in range(10):
            ts = now - timedelta(hours=idx + 1)
            vote = "up" if idx == 0 else ("down" if idx == 1 else None)
            meta = json.dumps({"feedback": {"vote": vote, "preset": "too_long" if vote == "down" else None, "comment": f"note_{idx}"}}) if vote else None
            s.add(ChatMessage(id=f"m_{idx}", session_id="cs1", role="assistant", content="reply", message_metadata=meta, created_at=ts))
            s.add(
                ChatMessageUxSummary(
                    message_id=f"m_{idx}",
                    session_id="cs1",
                    created_at=ts,
                    round_category="normal",
                    feedback_vote=vote,
                    feedback_preset="too_long" if vote == "down" else None,
                )
            )
        s.commit()

        current, previous = _periods(7, now)
        pair_w1 = _query_w1_retention_pair(s, current, previous)
        assert pair_w1 == (
            _query_w1_retention(s, current),
            _query_w1_retention(s, previous),
        )
        pair_out = _query_output_metrics_pair(s, current, previous)
        assert pair_out == (
            _query_output_metrics(s, current),
            _query_output_metrics(s, previous),
        )

        votes_down = list_chat_feedback_votes(s, days=7, vote="down", page=1, page_size=10, now=now)
        assert votes_down["summary"]["up"] == 1
        assert votes_down["summary"]["down"] == 1
        assert votes_down["total"] == 1
        assert votes_down["items"][0]["comment"] == "note_1"


def test_5_editor_autosave_single_diff_pass_single_word_count_and_activation_cache():
    svc = FileVersionService()
    # Verify exact parity of single-pass _create_diff_and_stats across edge cases
    cases = [
        ("line1\nline2\nline3\n", "line1\nline2_mod\nline3\nline4\n"),
        ("no trailing newline", "no trailing newline\nadded"),
        ("a\r\nb\r\n", "a\r\nc\r\n"),
        ("", "hello\nworld"),
    ]
    for old_text, new_text in cases:
        diff_json, added, removed = svc._create_diff_and_stats(old_text, new_text)
        assert diff_json == svc._create_diff(old_text, new_text)
        assert (added, removed) == svc._calculate_diff_stats(old_text, new_text)

    # Verify coalesced update_file avoids duplicate count_words & activation SELECTs
    engine = _fresh_engine()
    clear_recorded_events_cache()
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        s.add(u)
        s.flush()
        p = Project(id="p1", name="P1", owner_id="u1", is_deleted=False)
        s.add(p)
        s.flush()
        f = File(id="f1", project_id="p1", title="Ch1", file_type="draft", content="第一段正文。", is_deleted=False)
        s.add(f)
        s.commit()
        svc.create_version(s, "f1", "第一段正文。", change_type="create", change_source="user", skip_quota=True)
        svc.create_version(s, "f1", "第一段正文。\n第二段。", change_type="edit", change_source="user", skip_quota=True)
        f.content = "第一段正文。\n第二段。"
        s.commit()

        # First save populates activation_event; subsequent saves skip activation SELECT
        files_api.update_file("f1", files_api.FileUpdate(content="第一段正文。\n第二段。\n第三段。"), current_user=u, session=s)

        word_count_calls = 0
        orig_count = count_words

        def _counting_cw(txt):
            nonlocal word_count_calls
            word_count_calls += 1
            return orig_count(txt)

        with (
            patch.object(files_api, "count_words", side_effect=_counting_cw),
            patch("models.file_model.count_words", side_effect=_counting_cw),
            patch("services.features.file_version_service.count_words", side_effect=_counting_cw),
            _count_sql(engine) as q,
        ):
            files_api.update_file(
                "f1",
                files_api.FileUpdate(content="第一段正文。\n第二段。\n第三段。\n第四段。"),
                current_user=u,
                session=s,
            )

        assert word_count_calls == 1
        assert not any("activation_event" in sql.lower() for sql in q["sqls"])
        # Raw SQL DELETE invalidates cache cleanly
        s.exec(text("DELETE FROM activation_event"))
        s.commit()
        activation_event_service.record_once_best_effort(
            s, user_id="u1", event_name="first_file_saved", project_id="p1"
        )
        assert s.exec(text("SELECT COUNT(*) FROM activation_event")).scalar() == 1


def test_6_skills_official_cache_invalidation_and_public_projection():
    engine = _fresh_engine()
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        s.add(u)
        s.add(
            PublicSkill(
                id="off_1",
                name="官方技能",
                description="desc",
                instructions="SECRET " * 500,
                category="writing",
                source="official",
                status="approved",
                add_count=10,
            )
        )
        s.add(
            PublicSkill(
                id="com_1",
                name="社区技能",
                description="desc",
                instructions="A" * 600,
                category="writing",
                source="community",
                status="approved",
                add_count=5,
            )
        )
        s.commit()

        # 5 calls -> only 1 PublicSkill SELECT (cached across calls on same engine)
        with _count_sql(engine) as q:
            for _ in range(5):
                res = list_active_official_skills(s, "u1")
        public_skill_selects = [sql for sql in q["sqls"] if "from public_skill" in sql.lower()]
        assert len(public_skill_selects) == 1
        assert len(res) == 1
        assert res[0][0].instructions == ""

        # Raw SQL delete invalidates official skill cache immediately
        s.exec(text("DELETE FROM public_skill WHERE id = 'off_1'"))
        s.commit()
        assert list_active_official_skills(s, "u1") == []

        # Public skills list projects truncated community instructions without full TOAST load
        pub = public_skills_api.list_public_skills(
            category=None,
            source=None,
            search=None,
            page=1,
            page_size=20,
            session=s,
            current_user=u,
            language="zh",
        )
        assert pub.total == 1
        assert pub.skills[0].instructions_truncated is True
        assert len(pub.skills[0].instructions) == 500


def test_7_subscription_quota_query_budget_and_plan_cache_invalidation():
    engine = _fresh_engine()
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        plan = SubscriptionPlan(
            name="free",
            display_name="Free",
            features={"ai_conversations_per_day": 3, "ai_conversations_lifetime": 12, "max_projects": 3},
        )
        s.add_all([u, plan])
        s.flush()
        s.add(
            UserSubscription(
                user_id="u1",
                plan_id=plan.id,
                status="active",
                current_period_start=datetime(2026, 12, 1),
                current_period_end=datetime(2099, 12, 31),
            )
        )
        s.commit()

        # Warmup creates UsageQuota & populates plan catalog cache
        subscription_api.get_quota(session=s, current_user=u)

        with _count_sql(engine) as q_quota:
            resp_q = subscription_api.get_quota(session=s, current_user=u)
        assert q_quota["count"] <= 4
        assert resp_q.ai_conversations.limit == 3

        with _count_sql(engine) as q_me:
            resp_m = subscription_api.get_subscription_status(session=s, current_user=u)
        assert q_me["count"] <= 1
        assert resp_m.display_name == "Free"

        # Mutating SubscriptionPlan immediately invalidates plan cache
        plan.display_name = "Free Updated"
        s.add(plan)
        s.commit()
        resp_m2 = subscription_api.get_subscription_status(session=s, current_user=u)
        assert resp_m2.display_name == "Free Updated"


def test_8_file_tree_restore_batch_conflict_and_descendant_cte():
    engine = _fresh_engine()
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        s.add(u)
        s.flush()
        p = Project(id="p1", name="P1", owner_id="u1", is_deleted=False)
        s.add(p)
        s.flush()
        fld = File(id="fld1", project_id="p1", title="Vol1", file_type="folder", content="", is_deleted=False)
        s.add(fld)
        s.flush()
        for i in range(25):
            s.add(File(id=f"c_{i}", project_id="p1", parent_id="fld1", title=f"Ch {i}", file_type="draft", content="prose" * 500, is_deleted=False))
        s.commit()

        files_api.delete_file("fld1", recursive=True, current_user=u, session=s)

        with _count_sql(engine) as q_rest:
            restore_deleted_file(s, file_id="fld1", user_id="u1", verify_ownership=lambda _pid: None)
            s.commit()
        # Batched conflict check: <= 10 queries for 26 restored items (was 30+ N+1)
        assert q_rest["count"] <= 10

        # Conflict check still catches a live sibling clash
        files_api.delete_file("fld1", recursive=True, current_user=u, session=s)
        s.add(File(id="clash", project_id="p1", parent_id=None, title="Vol1", file_type="folder", content="", is_deleted=False))
        s.commit()
        with pytest.raises(FileRestoreConflictError):
            restore_deleted_file(s, file_id="fld1", user_id="u1", verify_ownership=lambda _pid: None)

        # Depth-10 ancestry check runs in 1 CTE query
        pid = "clash"
        for d in range(10):
            nid = f"d_{d}"
            s.add(File(id=nid, project_id="p1", parent_id=pid, title=f"D{d}", file_type="folder", content="", is_deleted=False))
            pid = nid
        s.commit()
        s.expire_all()
        with _count_sql(engine) as q_desc:
            assert is_descendant_of(s, "clash", pid, refresh_nodes=True) is True
        assert q_desc["count"] == 1


def test_10_rate_limit_lua_1_rtt_and_announcement_cache_invalidation():
    class LuaRedis:
        def __init__(self):
            self.counts: dict[str, int] = {}
            self.rtts = 0

        def register_script(self, _script: str):
            def _exec(keys, args):
                self.rtts += 1
                k = keys[0]
                self.counts[k] = self.counts.get(k, 0) + 1
                return self.counts[k]

            return _exec

    class SimpleFakeRedis:
        """Fake Redis without register_script (tests clean fallback)."""

        def __init__(self):
            self.counts: dict[str, int] = {}

        def incr(self, k):
            self.counts[k] = self.counts.get(k, 0) + 1
            return self.counts[k]

        def expire(self, _k, _w):
            return True

        def ttl(self, _k):
            return 30

    lua_r = LuaRedis()
    with patch.object(rl_mod, "_should_try_redis", return_value=True), patch.object(rl_mod, "get_redis_client", return_value=lua_r):
        for _ in range(10):
            allowed, _ = rl_mod._check_rate_limit_redis("k1", 10, 60)
            assert allowed is True
        allowed, rem = rl_mod._check_rate_limit_redis("k1", 10, 60)
        assert allowed is False and rem == 0
    assert lua_r.rtts == 11  # exactly 1 RTT per check!

    fallback_r = SimpleFakeRedis()
    with patch.object(rl_mod, "_should_try_redis", return_value=True), patch.object(rl_mod, "get_redis_client", return_value=fallback_r):
        allowed, rem = rl_mod._check_rate_limit_redis("k2", 2, 60)
        assert allowed is True and rem == 1

    # Announcement TTL cache + auto-invalidation
    engine = _fresh_engine()
    with Session(engine) as s:
        s.add(AnnouncementConfig(id=ANNOUNCEMENT_CONFIG_ID, enabled=True, title="V1", description="Body"))
        s.commit()
        with _count_sql(engine) as q:
            for _ in range(25):
                ann = get_enabled_announcement(s)
                assert ann is not None and ann.title == "V1"
        assert q["count"] == 1

        s.exec(text("UPDATE announcement_config SET title = 'V2'"))
        s.commit()
        ann2 = get_enabled_announcement(s)
        assert ann2 is not None and ann2.title == "V2"


def test_11_materials_summary_union_all_and_batch_import_savepoints():
    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        s.add(u)
        s.flush()
        p = Project(id="p1", name="P1", owner_id="u1", is_deleted=False)
        nov = Novel(id=1, user_id="u1", title="Novel 1", author="Auth", created_at=now)
        s.add_all([p, nov])
        s.flush()
        s.add(IngestionJob(novel_id=1, source_path="a.txt", status="failed", created_at=now - timedelta(hours=2)))
        s.add(IngestionJob(novel_id=1, source_path="a.txt", status="completed", created_at=now - timedelta(hours=1)))
        s.add(Character(id=11, novel_id=1, name="Hero", description="brave"))
        s.add(Character(id=12, novel_id=1, name="Villain", description="dark"))
        s.add(GoldenFinger(id=21, novel_id=1, name="System", description="op"))
        s.add(StoryLine(id=31, novel_id=1, title="Main", description="arc"))
        s.flush()
        s.add(Story(id=41, novel_id=1, story_line_id=31, title="Ep1", summary="start"))
        s.add(WorldView(id=51, novel_id=1, power_system="qi"))
        s.add(CharacterRelationship(id=61, novel_id=1, character_a_id=11, character_b_id=12, relationship_type="rival"))
        s.commit()

        with _count_sql(engine) as q_sum:
            summary = materials_search_api.get_library_summary(current_user=u, session=s)
        assert q_sum["count"] <= 3
        assert len(summary) == 1
        assert summary[0].counts == {
            "characters": 2,
            "worldview": 1,
            "golden_fingers": 1,
            "storylines": 1,
            "stories": 1,
            "relationships": 1,
        }

        # Batch import with 2 valid + 1 missing entity -> partial success via savepoints
        req = BatchImportRequest(
            project_id="p1",
            items=[
                BatchImportItem(novel_id=1, entity_type="characters", entity_id=11),
                BatchImportItem(novel_id=1, entity_type="characters", entity_id=99999),
                BatchImportItem(novel_id=1, entity_type="characters", entity_id=12),
            ],
        )
        res = materials_import_api.batch_import_materials(request=req, current_user=u, session=s)
        assert len(res.results) == 2
        assert res.failed_count == 1


def test_12_postgres_performance_indexes_registered():
    joined = "\n".join(db_module.POSTGRES_PERFORMANCE_INDEX_SQL)
    expected = [
        "ix_file_version_file_ver_meta",
        "ix_file_version_created_file_ver",
        "ix_llm_usage_event_occurred_active",
        "ix_file_project_updated_active",
        "ix_chat_message_role_created_cov",
        "ix_public_skill_status_source_rank",
        "ix_payment_order_user_status_paid",
    ]
    for name in expected:
        assert f"CREATE INDEX IF NOT EXISTS {name}" in joined
    assert "ON payment_order (user_id, paid_at)" in joined


def test_13_process_table_cache_isolation_destructive_only_cte_and_gc():
    """Hardening regressions for process_table_cache:
    - activation_event INSERT never wipes the monotonic recorded-events cache
    - DELETE FROM activation_event DOES invalidate it
    - Unrelated begin_nested() savepoint rollback never wipes announcement/plan caches
    - Writable CTEs (WITH ... UPDATE) invalidate affected caches
    - Post-commit re-invalidation evicts stale values re-cached before COMMIT
    - Engine GC evicts all cached entries via weakref.finalize
    """
    import gc

    from services.features.activation_event_service import _recorded_events_cache

    clear_recorded_events_cache()
    engine = _fresh_engine()
    with Session(engine) as s:
        s.add(User(id="u1", username="u1", email="u1@e.com", hashed_password="x"))
        s.add(User(id="u2", username="u2", email="u2@e.com", hashed_password="x"))
        s.add(AnnouncementConfig(id=ANNOUNCEMENT_CONFIG_ID, enabled=True, title="Init", description="Body"))
        s.commit()

        # Populate monotonic cache for u1, then insert a NEW event for u2:
        # u2's INSERT must NOT wipe u1 from _recorded_events_cache!
        activation_event_service.record_once_best_effort(s, user_id="u1", event_name="signup_success")
        activation_event_service.record_once_best_effort(s, user_id="u2", event_name="signup_success")
        with _count_sql(engine) as q_hit:
            activation_event_service.record_once_best_effort(s, user_id="u1", event_name="signup_success")
            activation_event_service.record_once_best_effort(s, user_id="u2", event_name="signup_success")
        assert q_hit["count"] == 0

        # DELETE FROM activation_event MUST still invalidate the monotonic cache.
        s.exec(text("DELETE FROM activation_event WHERE user_id = 'u1'"))
        s.commit()
        with _count_sql(engine) as q_after_del:
            activation_event_service.record_once_best_effort(s, user_id="u1", event_name="signup_success")
        assert q_after_del["count"] > 0

        # Warm announcement cache, then roll back an UNRELATED savepoint -> cache stays hot!
        assert get_enabled_announcement(s).title == "Init"
        try:
            with s.begin_nested():
                s.exec(text("SELECT 1"))
                raise RuntimeError("unrelated savepoint abort")
        except RuntimeError:
            pass
        with _count_sql(engine) as q_sp:
            assert get_enabled_announcement(s).title == "Init"
        assert q_sp["count"] == 0

        # Writable CTE must invalidate announcement cache.
        s.exec(
            text(
                "WITH target AS (SELECT id FROM announcement_config) "
                "UPDATE announcement_config SET title = 'ViaCTE' WHERE id IN (SELECT id FROM target)"
            )
        )
        s.commit()
        assert get_enabled_announcement(s).title == "ViaCTE"

        # Simulate READ COMMITTED pre-commit stale re-cache AFTER Engine.commit fires
        # (during DBAPI do_commit RTT): Session.after_commit must still evict it!
        s.exec(text("UPDATE announcement_config SET title = 'PostCommit'"))
        from services.features import announcement_service as ann_mod
        from services.infra.process_table_cache import _classify_write_statement, engine_cache_key

        ekey = engine_cache_key(s)
        stale = AnnouncementConfig(id=ANNOUNCEMENT_CONFIG_ID, enabled=True, title="StaleBeforeCommit", description="Body")
        ann_mod._announcement_cache[ekey] = (1e18, stale)
        s.commit()
        assert ekey not in ann_mod._announcement_cache
        assert get_enabled_announcement(s).title == "PostCommit"

        # Multi-CTE with UPDATE followed by DELETE must classify as destructive.
        is_write, is_destructive, _, _ = _classify_write_statement(
            "WITH u AS (UPDATE foo SET a = 1 RETURNING id) DELETE FROM activation_event WHERE id IN (SELECT id FROM u)"
        )
        assert is_write is True and is_destructive is True

    # Engine GC must evict its entries via weakref.finalize.
    def _populate_ephemeral_engine() -> int:
        ephemeral_engine = _fresh_engine()
        with Session(ephemeral_engine) as es:
            es.add(User(id="egc", username="egc", email="egc@e.com", hashed_password="x"))
            es.commit()
            activation_event_service.record_once_best_effort(es, user_id="egc", event_name="signup_success")
            key = engine_cache_key(es)
        ephemeral_engine.dispose()
        return key

    ephemeral_key = _populate_ephemeral_engine()
    gc.collect()
    assert not any(k[0] == ephemeral_key for k in _recorded_events_cache)


def test_14_official_skills_cache_returns_isolated_clones():
    engine = _fresh_engine()
    with Session(engine) as s:
        s.add(User(id="u1", username="u1", email="u1@e.com", hashed_password="x"))
        s.add(
            PublicSkill(
                id="os1",
                name="Official One",
                description="Desc",
                instructions="Secret",
                category="writing",
                source="official",
                status="approved",
            )
        )
        s.commit()

        first = list_active_official_skills(s, "u1")
        assert first[0][0].name == "Official One"
        first[0][0].name = "MUTATED_BY_CALLER"

        second = list_active_official_skills(s, "u1")
        assert second[0][0].name == "Official One"
        assert second[0][0] is not first[0][0]


def test_15_feedback_votes_missing_summary_table_and_chunked_ids():
    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    with Session(engine) as s:
        s.add(User(id="u1", username="u1", email="u1@e.com", hashed_password="x", is_superuser=False))
        s.flush()
        s.add(Project(id="p1", name="P1", owner_id="u1", is_deleted=False))
        s.flush()
        s.add(ChatSession(id="cs1", project_id="p1", user_id="u1", title="S1"))
        s.flush()
        # 520 voted messages (> _MISSING_ID_CHUNK_SIZE=500) to exercise chunked PK hydration.
        for i in range(520):
            mid = f"m-{i:04d}"
            t = now - timedelta(minutes=i + 1)
            s.add(
                ChatMessage(
                    id=mid,
                    session_id="cs1",
                    role="assistant",
                    content=f"reply {i}",
                    message_metadata=json.dumps({"feedback": {"vote": "up", "comment": ""}}),
                    created_at=t,
                )
            )
            s.add(
                ChatMessageUxSummary(
                    message_id=mid,
                    session_id="cs1",
                    created_at=t,
                    round_category="normal",
                    feedback_vote="up",
                    feedback_preset=None,
                )
            )
        s.commit()

        # Chunked summary fast path
        res = list_chat_feedback_votes(s, days=7, vote="up", page=1, page_size=20, now=now)
        assert res["summary"]["up"] == 520
        assert res["total"] == 520
        assert len(res["items"]) == 20

        # Fallback when chat_message_ux_summary table is absent
        with patch(
            "services.usage.admin_ux_metrics_service.has_chat_message_ux_summary_table",
            return_value=False,
        ):
            fallback = list_chat_feedback_votes(s, days=7, vote="up", page=1, page_size=10, now=now)
            assert fallback["summary"]["up"] == 520
            assert len(fallback["items"]) == 10


def test_16_non_agent_async_routes_use_run_in_threadpool_not_asyncio_to_thread():
    """Verify request-session offloads use run_in_threadpool (abandon_on_cancel=False)."""
    for mod in (auth_api, verification_api, public_skills_api, skills_api):
        source = inspect.getsource(mod)
        assert "asyncio.to_thread" not in source, f"{mod.__name__} must use run_in_threadpool"


def test_17_batch_import_sqlite_savepoint_rolls_back_auto_created_folder_on_error():
    """Regression: batch_import_materials uses begin_file_creation_savepoint on SQLite
    so an auto-created folder does not leak into DB when the item fails mid-import."""
    from sqlmodel import select as sm_select

    from core.error_codes import ErrorCode
    from core.error_handler import APIException

    engine = _fresh_engine()
    now = datetime(2026, 12, 4, 12, 0, 0)
    with Session(engine) as s:
        u = User(id="u1", username="u1", email="u1@e.com", hashed_password="x")
        s.add(u)
        s.flush()
        p = Project(id="p1", name="P1", owner_id="u1", is_deleted=False)
        nov = Novel(id=1, user_id="u1", title="Novel 1", author="Auth", created_at=now)
        s.add_all([p, nov])
        s.flush()
        s.add(Character(id=11, novel_id=1, name="Hero", description="brave"))
        s.commit()

        req = BatchImportRequest(
            project_id="p1",
            items=[BatchImportItem(novel_id=1, entity_type="characters", entity_id=11)],
        )
        with patch.object(
            FileVersionService,
            "create_initial_version",
            side_effect=APIException(error_code=ErrorCode.VALIDATION_ERROR, status_code=422),
        ):
            res = materials_import_api.batch_import_materials(request=req, current_user=u, session=s)

        assert res.results == []
        assert res.failed_count == 1
        remaining_files = s.exec(sm_select(File).where(File.project_id == "p1")).all()
        assert remaining_files == []
