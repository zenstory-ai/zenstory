"""End-to-end contracts for materials upload, retry, tree/delete, summary/search/preview/import, and worker download."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from models import File
from models.material_models import Chapter, Character, IngestionJob, Novel, Plot, StoryLine, WorldView
from tests._factories import make_pro_user, make_user

pytestmark = pytest.mark.e2e


@pytest.mark.asyncio
async def test_materials_upload_retry_and_quota_roundtrip(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    from config.material_settings import material_settings

    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))
    dispatch = AsyncMock(return_value="flow-run-test")
    monkeypatch.setattr("api.materials.upload._start_flow_deployment", dispatch)

    _, headers = make_pro_user(db_session)
    upload = await client.post(
        "/api/v1/materials/upload",
        files={"file": ("novel.txt", io.BytesIO(("Chapter 1\n\n" + "Upload test content. " * 10).encode()), "text/plain")},
        params={"title": "Upload Novel", "author": "Upload Author"},
        headers=headers,
    )
    assert upload.status_code == 200
    up = upload.json()
    assert up["status"] == "pending" and dispatch.await_count == 1

    novel = db_session.get(Novel, up["novel_id"])
    job = db_session.get(IngestionJob, up["job_id"])
    assert novel is not None and job is not None
    assert Path(json.loads(novel.source_meta or "{}")["file_path"]).exists()

    job.status = "failed"
    job.error_message = "Prefect unavailable"
    db_session.add(job)
    db_session.commit()

    retry = await client.post(f"/api/v1/materials/{novel.id}/retry", headers=headers)
    assert retry.status_code == 200 and retry.json()["status"] == "pending" and retry.json()["job_id"] != job.id
    assert dispatch.await_count == 2
    assert len(db_session.exec(select(IngestionJob).where(IngestionJob.novel_id == novel.id)).all()) == 2
    assert (await client.get("/api/v1/subscription/quota", headers=headers)).json()["material_decompositions"]["used"] >= 1


@pytest.mark.asyncio
async def test_materials_tree_summary_search_preview_import_and_delete(client: AsyncClient, db_session: Session):
    user, headers = make_pro_user(db_session)
    novel = Novel(
        user_id=user.id,
        title="Contract Novel",
        author="Tester",
        synopsis="Summary/search/tree coverage",
        source_meta=json.dumps({"original_filename": "contract.txt", "file_path": "/tmp/contract.txt"}),
    )
    db_session.add(novel)
    db_session.commit()
    db_session.refresh(novel)

    job = IngestionJob(novel_id=novel.id, source_path="/tmp/contract.txt", status="completed", total_chapters=2, processed_chapters=2)
    ch1 = Chapter(novel_id=novel.id, chapter_number=1, title="第一章 开场", summary="摘要1", original_content="林川登场")
    ch2 = Chapter(novel_id=novel.id, chapter_number=2, title="第二章 转折", summary="摘要2", original_content="转折")
    db_session.add_all([job, ch1, ch2])
    db_session.commit()
    db_session.refresh(ch1)
    db_session.refresh(ch2)

    char = Character(novel_id=novel.id, name="林川", aliases=json.dumps(["阿川"]), description="主角", archetype="Hero", first_appearance_chapter_id=ch1.id)
    db_session.add_all([
        Plot(chapter_id=ch1.id, index=0, plot_type="SETUP", description="铺垫1"),
        Plot(chapter_id=ch1.id, index=1, plot_type="CONFLICT", description="冲突1"),
        Plot(chapter_id=ch2.id, index=0, plot_type="TURNING_POINT", description="转折1"),
        char,
        StoryLine(novel_id=novel.id, title="主线", description="成长", main_characters=json.dumps(["林川"]), themes=json.dumps(["成长"])),
        WorldView(novel_id=novel.id, power_system="灵力", world_structure="九州", key_factions=json.dumps([{"name": "青岚宗"}])),
    ])
    db_session.commit()
    db_session.refresh(char)

    # List, detail, tree
    listed = (await client.get("/api/v1/materials/list", headers=headers)).json()
    assert len(listed) == 1 and listed[0]["chapters_count"] == 2 and listed[0]["original_filename"] == "contract.txt"
    detail = (await client.get(f"/api/v1/materials/{novel.id}", headers=headers)).json()
    assert (detail["chapters_count"], detail["characters_count"], detail["story_lines_count"], detail["has_world_view"]) == (2, 1, 1, True)
    tree = (await client.get(f"/api/v1/materials/{novel.id}/tree", headers=headers)).json()["tree"]
    assert [t["title"] for t in tree] == ["第一章 开场", "第二章 转折"]
    assert (tree[0]["metadata"]["plots_count"], tree[1]["metadata"]["plots_count"]) == (2, 1)

    # Summary, search, preview, import
    summary = (await client.get("/api/v1/materials/library-summary", headers=headers)).json()
    assert summary[0]["counts"]["characters"] == 1 and summary[0]["counts"]["worldview"] == 1
    found = (await client.get("/api/v1/materials/search", params={"q": "林川"}, headers=headers)).json()
    assert any(i["entity_type"] == "characters" and i["entity_id"] == char.id for i in found)
    prev = (await client.get(f"/api/v1/materials/{novel.id}/characters/{char.id}/preview", headers={**headers, "Accept-Language": "zh-CN"})).json()
    assert prev["title"] == "林川" and prev["suggested_file_type"] == "character"

    proj = (await client.post("/api/v1/projects", json={"name": "Import Target"}, headers=headers)).json()
    imp = (
        await client.post(
            "/api/v1/materials/import",
            json={"project_id": proj["id"], "novel_id": novel.id, "entity_type": "characters", "entity_id": char.id},
            headers=headers,
        )
    ).json()
    imported = db_session.get(File, imp["file_id"])
    assert imported is not None and imported.project_id == proj["id"] and "林川" in (imported.content or "")

    # Soft delete hides novel from list/detail/tree
    assert (await client.delete(f"/api/v1/materials/{novel.id}", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/materials/list", headers=headers)).json() == []
    assert (await client.get(f"/api/v1/materials/{novel.id}", headers=headers)).status_code == 403
    assert (await client.get(f"/api/v1/materials/{novel.id}/tree", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_materials_internal_worker_download_roundtrip(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    from config.material_settings import material_settings

    user = make_user(db_session)
    monkeypatch.setenv("MATERIAL_INTERNAL_TOKEN", "worker-token")
    monkeypatch.setattr(material_settings, "UPLOAD_FOLDER", str(tmp_path))

    filename = f"{user.id}_20260405_test.txt"
    (tmp_path / filename).write_text("internal worker download content", encoding="utf-8")

    resp = await client.get(
        f"/api/v1/materials/internal/system/files/{filename}",
        params={"user_id": user.id},
        headers={"X-Internal-Token": "worker-token"},
    )
    assert resp.status_code == 200 and resp.text == "internal worker download content"
