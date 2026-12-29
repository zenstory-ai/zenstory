"""Integration tests for Files API: CRUD, tree/sorting, move/cycle guards, recursive delete, version intent, and snippet upload."""

import json
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select

from api.files import MATERIAL_MAX_BYTES, MATERIAL_MAX_CHARS
from core.error_codes import ErrorCode
from models import File, FileVersion
from models.subscription import UserSubscription
from tests._factories import auth_headers_for, ensure_plan, make_file, make_project, make_user
from utils.text_metrics import count_words


def _user_project(db_session, name: str, *, project_type: str = "novel"):
    user = make_user(db_session, name)
    project = make_project(db_session, user.id, name=f"{name} Project", project_type=project_type)
    return user, project, auth_headers_for(user)


@pytest.mark.integration
async def test_files_crud_filters_metadata_nul_validation_and_word_count(client: AsyncClient, db_session):
    _user, project, headers = _user_project(db_session, "files_crud")

    # Empty list, create basic + with metadata + with parent, invalid/non-folder parent guards.
    assert (await client.get(f"/api/v1/projects/{project.id}/files", headers=headers)).json() == []

    c1 = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "Chapter 1", "file_type": "outline", "content": "Outline 1", "order": 1},
        headers=headers,
    )
    assert c1.status_code == 200
    d1 = c1.json()
    assert (d1["title"], d1["file_type"], d1["content"], d1["project_id"]) == ("Chapter 1", "outline", "Outline 1", project.id)

    c_meta = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "Chapter Meta", "file_type": "draft", "content": "Draft 1", "metadata": {"chapter_number": 1, "status": "in_progress"}},
        headers=headers,
    )
    assert c_meta.status_code == 200 and c_meta.json()["file_metadata"] is not None
    draft_id = c_meta.json()["id"]

    folder = make_file(db_session, project.id, title="Folder", file_type="folder")
    c_child = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "Scene 1", "file_type": "character", "content": "Hero", "parent_id": folder.id},
        headers=headers,
    )
    assert c_child.status_code == 200 and c_child.json()["parent_id"] == folder.id

    assert (
        await client.post(
            f"/api/v1/projects/{project.id}/files",
            json={"title": "Bad", "file_type": "outline", "parent_id": "00000000-0000-0000-0000-000000000000"},
            headers=headers,
        )
    ).status_code == 400
    assert (
        await client.post(
            f"/api/v1/projects/{project.id}/files",
            json={"title": "Bad2", "file_type": "outline", "parent_id": draft_id},
            headers=headers,
        )
    ).status_code == 400

    # List all vs filtered by file_type.
    all_files = (await client.get(f"/api/v1/projects/{project.id}/files", headers=headers)).json()
    assert len(all_files) == 4
    outlines = (await client.get(f"/api/v1/projects/{project.id}/files?file_type=outline", headers=headers)).json()
    assert len(outlines) == 1 and outlines[0]["title"] == "Chapter 1"

    # Get single + 404.
    got = await client.get(f"/api/v1/files/{d1['id']}", headers=headers)
    assert got.status_code == 200 and (got.json()["title"], got.json()["content"]) == ("Chapter 1", "Outline 1")
    assert (await client.get("/api/v1/files/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404

    # Embedded NUL rejection on create and update leaves stored file untouched.
    for method, url, payload in (
        ("post", f"/api/v1/projects/{project.id}/files", {"title": "bad\x00title"}),
        ("post", f"/api/v1/projects/{project.id}/files", {"title": "ok", "content": "bad\x00content"}),
        ("put", f"/api/v1/files/{draft_id}", {"title": "bad\x00title"}),
        ("put", f"/api/v1/files/{draft_id}", {"content": "bad\x00content"}),
    ):
        assert (await client.request(method, url, json=payload, headers=headers)).status_code == 422
    assert db_session.get(File, draft_id).content == "Draft 1"

    # Update title/content/metadata/word_count persistence.
    new_content = "Hello world 你好世界"
    expected_wc = count_words(new_content)
    upd = await client.put(
        f"/api/v1/files/{draft_id}",
        json={"title": "Updated Draft", "content": new_content, "word_count": expected_wc, "metadata": {"role": "protagonist"}},
        headers=headers,
    )
    assert upd.status_code == 200
    assert (upd.json()["title"], upd.json()["content"]) == ("Updated Draft", new_content)
    assert json.loads(upd.json()["file_metadata"])["word_count"] == expected_wc
    db_session.expire_all()
    assert json.loads(db_session.get(File, draft_id).file_metadata or "{}")["word_count"] == expected_wc

    # Soft delete + 404.
    assert (await client.delete(f"/api/v1/files/{d1['id']}", headers=headers)).status_code == 200
    db_session.expire_all()
    deleted_row = db_session.get(File, d1["id"])
    assert deleted_row.is_deleted is True and deleted_row.deleted_at is not None
    assert (await client.delete("/api/v1/files/00000000-0000-0000-0000-000000000000", headers=headers)).status_code == 404


@pytest.mark.integration
async def test_files_move_cycle_guards_tree_nesting_and_recursive_delete(client: AsyncClient, db_session):
    _user, project, headers = _user_project(db_session, "files_tree")

    # Empty tree.
    empty = (await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=headers)).json()
    assert empty["tree"] == []

    # Multi-level nesting + content_flag + deleted exclusion.
    part = make_file(db_session, project.id, title="Part 1", file_type="folder", order=1)
    chap = make_file(db_session, project.id, title="Chapter 1", file_type="folder", order=1, parent_id=part.id)
    scene = make_file(db_session, project.id, title="Scene 1", file_type="outline", content="heavy content", parent_id=chap.id)
    root_char = make_file(db_session, project.id, title="Root File", file_type="character", content="char")
    deleted_file = make_file(db_session, project.id, title="Gone", file_type="draft", content="x")
    deleted_file.is_deleted = True
    deleted_file.deleted_at = deleted_file.updated_at
    deleted_folder = make_file(db_session, project.id, title="Deleted Folder", file_type="folder")
    deleted_folder.is_deleted = True
    deleted_folder.deleted_at = deleted_folder.updated_at
    db_session.commit()

    tree_default = (await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=headers)).json()["tree"]
    assert {n["title"] for n in tree_default} == {"Part 1", "Root File"}
    part_node = next(n for n in tree_default if n["title"] == "Part 1")
    assert part_node["children"][0]["title"] == "Chapter 1"
    assert part_node["children"][0]["children"][0]["content"] == ""

    tree_full = (await client.get(f"/api/v1/projects/{project.id}/file-tree?include_content=true", headers=headers)).json()["tree"]
    part_full = next(n for n in tree_full if n["title"] == "Part 1")
    assert part_full["children"][0]["children"][0]["content"] == "heavy content"

    # Move between parents, move to root, and reject invalid/deleted/non-folder/cycle moves (via PUT and POST /move).
    folder2 = make_file(db_session, project.id, title="Folder 2", file_type="folder")
    assert (await client.put(f"/api/v1/files/{scene.id}", json={"parent_id": folder2.id}, headers=headers)).json()["parent_id"] == folder2.id
    assert (await client.put(f"/api/v1/files/{scene.id}", json={"parent_id": None}, headers=headers)).json()["parent_id"] is None

    for bad_parent in ("00000000-0000-0000-0000-000000000000", deleted_folder.id, root_char.id):
        assert (await client.put(f"/api/v1/files/{scene.id}", json={"parent_id": bad_parent}, headers=headers)).status_code == 400
    assert (await client.put(f"/api/v1/files/{part.id}", json={"parent_id": chap.id}, headers=headers)).status_code == 400
    assert (await client.post(f"/api/v1/files/{part.id}/move", json={"target_parent_id": chap.id}, headers=headers)).status_code == 400

    # Non-recursive folder delete preserves children; recursive delete cascades all levels.
    f_nonrec = make_file(db_session, project.id, title="NonRec", file_type="folder")
    c_keep = make_file(db_session, project.id, title="KeepMe", file_type="draft", parent_id=f_nonrec.id)
    assert (await client.delete(f"/api/v1/files/{f_nonrec.id}", headers=headers)).status_code == 200
    db_session.refresh(f_nonrec)
    db_session.refresh(c_keep)
    assert f_nonrec.is_deleted is True and c_keep.is_deleted is False

    leaf = make_file(db_session, project.id, title="Leaf", file_type="draft", parent_id=chap.id)
    sibling = make_file(db_session, project.id, title="Sibling", file_type="outline", parent_id=part.id)
    assert (await client.delete(f"/api/v1/files/{part.id}?recursive=true", headers=headers)).status_code == 200
    for row in (part, chap, leaf, sibling):
        db_session.refresh(row)
        assert row.is_deleted is True


@pytest.mark.integration
async def test_files_ordering_inference_nonzero_preservation_and_reorder(client: AsyncClient, db_session):
    _user, project, headers = _user_project(db_session, "files_order")

    # Episode-number sorting when order=0 (even mixed with nonzero sibling).
    ep_folder = make_file(db_session, project.id, title="分集大纲", file_type="folder", order=0)
    for title, order in (("第2集：测试", 0), ("第10集：测试", 0), ("第8集：测试", 8), ("第1集：测试", 0)):
        make_file(db_session, project.id, title=title, file_type="outline", parent_id=ep_folder.id, order=order)
    tree = (await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=headers)).json()["tree"]
    ep_node = next(n for n in tree if n["id"] == ep_folder.id)
    assert [c["title"] for c in ep_node["children"]] == ["第1集：测试", "第2集：测试", "第8集：测试", "第10集：测试"]

    # Create infers order from episode title when omitted, preserves explicit nonzero order, and prefers metadata over conflicting title.
    r_ep = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "第7集：测试", "file_type": "outline", "content": "c", "parent_id": ep_folder.id},
        headers=headers,
    )
    assert r_ep.status_code == 200 and r_ep.json()["order"] == 7

    body = make_file(db_session, project.id, title="正文", file_type="folder", order=0)
    r_580 = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "第58章 真相", "file_type": "draft", "content": "c", "parent_id": body.id, "order": 580},
        headers=headers,
    )
    assert r_580.status_code == 200 and r_580.json()["order"] == 580
    r_meta = await client.post(
        f"/api/v1/projects/{project.id}/files",
        json={"title": "第58章 真相", "file_type": "draft", "content": "c", "parent_id": body.id, "metadata": {"chapter_number": 99}},
        headers=headers,
    )
    # Number 99 (not the title's 58) follows chapter 58, which sits at 580.
    assert r_meta.status_code == 200 and r_meta.json()["order"] == 621

    # Nonzero stored order is authoritative over chapter title numbers on tree read, update, and reorder.
    f57 = make_file(db_session, project.id, title="第57章 魔君", file_type="draft", parent_id=body.id, order=57)
    f59 = make_file(db_session, project.id, title="第59章 潜入", file_type="draft", parent_id=body.id, order=59)
    upd = await client.put(f"/api/v1/files/{f57.id}", json={"title": "第58章 改名", "order": 1}, headers=headers)
    assert upd.status_code == 200 and (upd.json()["title"], upd.json()["order"]) == ("第58章 改名", 1)

    reorder = await client.post(
        f"/api/v1/projects/{project.id}/files/reorder",
        json={"ordered_ids": [f59.id, f57.id]},
        headers=headers,
    )
    assert reorder.status_code == 200
    tree2 = (await client.get(f"/api/v1/projects/{project.id}/file-tree", headers=headers)).json()["tree"]
    body_titles = [c["title"] for c in next(n for n in tree2 if n["id"] == body.id)["children"]]
    assert body_titles.index("第59章 潜入") < body_titles.index("第58章 改名") < body_titles.index("第58章 真相")


@pytest.mark.integration
async def test_update_file_version_intents_skip_flag_and_quota_graceful_save(client: AsyncClient, db_session):
    user, project, headers = _user_project(db_session, "files_ver")

    # Default intent, custom auto_save intent, ai_edit review intent (change_source stays 'user'), deprecated skip_version.
    for payload, expected_type, expected_summary in (
        ({"content": "v1"}, "edit", "File updated"),
        ({"content": "v2", "change_type": "auto_save", "change_source": "ai", "change_summary": "Auto save"}, "auto_save", "Auto save"),
        ({"content": "v3", "change_type": "ai_edit", "change_source": "ai", "change_summary": "AI reviewed"}, "ai_edit", "AI reviewed"),
        ({"content": "v4", "skip_version": True}, "edit", "File updated"),
    ):
        f = make_file(db_session, project.id, title=f"f-{payload['content']}", file_type="draft", content="Old")
        assert (await client.put(f"/api/v1/files/{f.id}", json=payload, headers=headers)).status_code == 200
        ver = db_session.exec(select(FileVersion).where(FileVersion.file_id == f.id).order_by(FileVersion.version_number.desc())).first()
        assert ver is not None and (ver.change_type, ver.change_source, ver.change_summary) == (expected_type, "user", expected_summary)

    # When file_versions_per_file quota is full, content save still returns 200 with version_quota_exceeded=True.
    plan = ensure_plan(db_session, f"fv-limit-{user.id[:8]}", features={"file_versions_per_file": 1}, price_monthly_cents=999, price_yearly_cents=9999)
    now = datetime.utcnow()
    db_session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=30),
            cancel_at_period_end=False,
        )
    )
    db_session.commit()

    qf = make_file(db_session, project.id, title="Quota File", file_type="draft", content="Old content")
    v1_resp = await client.post(f"/api/v1/files/{qf.id}/versions", json={"content": "Old content", "change_type": "edit"}, headers=headers)
    assert v1_resp.status_code == 200
    v1_row = db_session.get(FileVersion, v1_resp.json()["id"])
    v1_row.created_at -= timedelta(minutes=30)
    db_session.add(v1_row)
    db_session.commit()

    saved = await client.put(f"/api/v1/files/{qf.id}", json={"content": "New content"}, headers=headers)
    assert saved.status_code == 200
    assert (saved.json()["content"], saved.json()["version_quota_exceeded"]) == ("New content", True)
    db_session.expire_all()
    assert db_session.get(File, qf.id).content == "New content"
    assert len(db_session.exec(select(FileVersion).where(FileVersion.file_id == qf.id)).all()) == 1


@pytest.mark.integration
async def test_upload_project_material_snippets_auto_folder_split_and_limits(client: AsyncClient, db_session):
    _user, project, headers = _user_project(db_session, "files_upload", project_type="short")

    # Auto-creates missing material folder on first upload.
    r_auto = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("test_material.txt", b"line1\nline2", "text/plain")},
        headers=headers,
    )
    assert r_auto.status_code == 200
    folder_id = f"{project.id}-material-folder"
    assert (r_auto.json()["file_type"], r_auto.json()["parent_id"], r_auto.json()["title"], r_auto.json()["content"]) == (
        "snippet",
        folder_id,
        "test_material",
        "line1\nline2",
    )
    mat_folder = db_session.get(File, folder_id)
    assert mat_folder is not None and mat_folder.file_type == "folder" and mat_folder.is_deleted is False

    # .md accepted, .docx rejected.
    assert (
        await client.post(
            f"/api/v1/projects/{project.id}/files/upload",
            files={"file": ("bad.docx", b"PK\x03\x04", "application/octet-stream")},
            headers=headers,
        )
    ).status_code == 400
    r_md = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("澜溪镇设定.md", "# 设定\n\n温梨从不说谎。".encode(), "text/markdown")},
        headers=headers,
    )
    assert r_md.status_code == 200 and (r_md.json()["title"], r_md.json()["content"]) == ("澜溪镇设定", "# 设定\n\n温梨从不说谎。")

    # Char limit and byte limit rejected with explicit error codes.
    r_char = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("big.txt", ("a" * (MATERIAL_MAX_CHARS + 1)).encode("utf-8"), "text/plain")},
        headers=headers,
    )
    assert r_char.status_code == 400 and r_char.json()["detail"] == ErrorCode.FILE_CONTENT_TOO_LONG
    assert r_char.json()["error_detail"] == {
        "char_count": MATERIAL_MAX_CHARS + 1,
        "limit": MATERIAL_MAX_CHARS,
    }

    r_byte = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("huge.txt", b"x" * (MATERIAL_MAX_BYTES + 1), "text/plain")},
        headers=headers,
    )
    assert r_byte.status_code == 400 and r_byte.json()["detail"] == ErrorCode.FILE_TOO_LARGE

    # GBK text with a character outside GBK is kept; damaged text is refused, never stored as junk.
    rare = "海上生明月，𠮷野家。" * 50
    r_rare = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("rare.txt", rare.encode("gb18030"), "text/plain")},
        headers=headers,
    )
    assert r_rare.status_code == 200 and r_rare.json()["content"] == rare
    r_damaged = await client.post(
        f"/api/v1/projects/{project.id}/files/upload",
        files={"file": ("damaged.txt", ("海上生明月" * 50).encode("gbk")[:-1], "text/plain")},
        headers=headers,
    )
    assert r_damaged.status_code == 400
    assert r_damaged.json()["detail"] == ErrorCode.FILE_ENCODING_UNSUPPORTED

    # A whole novel at the limit (over 2 MB, under the byte limit) is stored without losing text.
    _u3, proj3, h3 = _user_project(db_session, "files_whole_novel")
    heading_chars = len("第1章 夜\n") + 1
    novel = "".join(f"第{number}章 夜\n{'海' * (250_000 - heading_chars)}\n" for number in range(1, 9))
    assert len(novel) == MATERIAL_MAX_CHARS == 2_000_000
    r_novel = await client.post(
        f"/api/v1/projects/{proj3.id}/files/upload",
        files={"file": ("novel.txt", novel.encode("utf-8"), "text/plain")},
        headers=h3,
    )
    assert r_novel.status_code == 200
    stored = db_session.exec(
        select(File).where(File.project_id == proj3.id, File.file_type == "snippet").order_by(File.order)
    ).all()
    assert "".join("".join(item.content.split()) for item in stored) == "".join(novel.split())

    # Long content auto-splits into multiple <= 20,000-char snippets.
    _u2, proj2, h2 = _user_project(db_session, "files_split")
    mf2 = make_file(db_session, proj2.id, title="素材", file_type="folder", order=0, id=f"{proj2.id}-material-folder")
    long_content = f"第1章 起始\n{'甲' * 13000}\n\n第2章 发展\n{'乙' * 13000}\n\n第3章 收束\n{'丙' * 13000}"
    r_split = await client.post(
        f"/api/v1/projects/{proj2.id}/files/upload",
        files={"file": ("long.txt", long_content.encode("utf-8"), "text/plain")},
        headers=h2,
    )
    assert r_split.status_code == 200 and r_split.json()["parent_id"] == mf2.id
    snippets = db_session.exec(select(File).where(File.project_id == proj2.id, File.parent_id == mf2.id, File.file_type == "snippet")).all()
    assert len(snippets) >= 2 and all(len(s.content or "") <= 20_000 for s in snippets)
    assert any("split" in (s.file_metadata or "") for s in snippets)


@pytest.mark.integration
async def test_files_auth_and_cross_user_isolation(client: AsyncClient, db_session):
    assert (await client.get("/api/v1/projects/fake-project-id/files")).status_code == 401
    assert (await client.post("/api/v1/projects/fake-project-id/files", json={"title": "x"})).status_code == 401

    _u1, proj1, h1 = _user_project(db_session, "files_iso1")
    _u2, proj2, _h2 = _user_project(db_session, "files_iso2")
    file1 = make_file(db_session, proj1.id, title="F1", file_type="draft", content="c")
    file2 = make_file(db_session, proj2.id, title="F2", file_type="draft", content="c")
    folder2 = make_file(db_session, proj2.id, title="Folder2", file_type="folder")

    assert (await client.get(f"/api/v1/projects/{proj2.id}/file-tree", headers=h1)).status_code == 403
    assert (await client.get(f"/api/v1/files/{file2.id}", headers=h1)).status_code == 403
    assert (await client.put(f"/api/v1/files/{file2.id}", json={"title": "Hacked"}, headers=h1)).status_code == 403
    assert (await client.delete(f"/api/v1/files/{file2.id}", headers=h1)).status_code == 403
    assert (await client.put(f"/api/v1/files/{file1.id}", json={"parent_id": folder2.id}, headers=h1)).status_code == 400
