"""Tests for database entity models (User, Project, Snapshot, ChatSession, ChatMessage, SystemPromptConfig, File)."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from models.entities import ChatMessage, Project, Snapshot, SystemPromptConfig, User
from models.file_model import FILE_TYPE_CHARACTER, FILE_TYPE_DRAFT, FILE_TYPE_LORE, FILE_TYPE_OUTLINE, File
from tests._factories import make_chat_session, make_file, make_project, make_user


@pytest.mark.unit
def test_user_fields_timestamps_and_unique_constraints(db_session: Session):
    user = User(
        username="testuser",
        email="test@example.com",
        hashed_password="hashed_password_123",
        avatar_url="https://example.com/avatar.jpg",
        is_active=True,
        is_superuser=False,
        email_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    assert (user.username, user.email, user.avatar_url, user.is_active, user.is_superuser, user.email_verified) == (
        "testuser", "test@example.com", "https://example.com/avatar.jpg", True, False, True,
    )
    assert user.id and user.created_at and user.updated_at

    # Timestamp update persistence
    orig_created = user.created_at
    newer = user.updated_at + timedelta(seconds=5)
    user.username = "updated_user"
    user.updated_at = newer
    db_session.commit()
    db_session.refresh(user)
    assert user.created_at == orig_created and user.updated_at == newer and user.updated_at > user.created_at

    # Unique email & unique username constraints
    db_session.add(User(username="other", email="test@example.com", hashed_password="p"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(User(username="updated_user", email="other@example.com", hashed_password="p"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.unit
def test_project_fields_types_ownership_and_soft_delete(db_session: Session):
    u1 = make_user(db_session, "u1")
    u2 = make_user(db_session, "u2")

    project = Project(
        name="Test Novel",
        description="Desc",
        owner_id=u1.id,
        project_type="novel",
        summary="Sum",
        current_phase="outline",
        writing_style="Third person",
        notes="Notes",
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    assert (project.name, project.owner_id, project.project_type, project.summary, project.is_deleted, project.deleted_at) == (
        "Test Novel", u1.id, "novel", "Sum", False, None,
    )

    for ptype in ("short", "screenplay"):
        make_project(db_session, u1.id, name=f"P {ptype}", project_type=ptype)
    make_project(db_session, u2.id, name="U2 Project")

    u1_projects = db_session.execute(select(Project).where(Project.owner_id == u1.id)).scalars().all()
    u2_projects = db_session.execute(select(Project).where(Project.owner_id == u2.id)).scalars().all()
    assert len(u1_projects) == 3 and [p.name for p in u2_projects] == ["U2 Project"]

    project.is_deleted = True
    project.deleted_at = datetime.utcnow()
    db_session.commit()
    db_session.refresh(project)
    assert project.is_deleted is True and project.deleted_at is not None


@pytest.mark.unit
def test_snapshot_chat_and_system_prompt_config_models(db_session: Session):
    user = make_user(db_session)
    project = make_project(db_session, user.id)

    snap = Snapshot(project_id=project.id, file_id=None, data='{"test": "data"}', description="Desc", snapshot_type="manual", version=2)
    cfg = SystemPromptConfig(
        project_type="novel", role_definition="AI assistant", capabilities="Help", directory_structure="Std",
        content_structure="Chapters", file_types="outline, draft", writing_guidelines="Third person",
        include_dialogue_guidelines=True, primary_content_type="chapter", is_active=True, version=1,
    )
    db_session.add_all([snap, cfg])
    db_session.commit()
    db_session.refresh(snap)
    db_session.refresh(cfg)
    assert (snap.project_id, snap.data, snap.snapshot_type, snap.version) == (project.id, '{"test": "data"}', "manual", 2)
    assert (cfg.project_type, cfg.include_dialogue_guidelines, cfg.is_active, cfg.version) == ("novel", True, True, 1)

    chat = make_chat_session(db_session, user.id, project.id, title="Test Chat", is_active=True)
    m1 = ChatMessage(session_id=chat.id, role="user", content="Hello")
    m2 = ChatMessage(
        session_id=chat.id, role="assistant", content="Help",
        tool_calls='[{"name": "create_file"}]', tool_call_id="call_123", message_metadata='{"tokens": 50}',
    )
    db_session.add_all([m1, m2])
    db_session.commit()
    msgs = db_session.execute(select(ChatMessage).where(ChatMessage.session_id == chat.id)).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[1].tool_calls and msgs[1].tool_call_id == "call_123" and msgs[1].message_metadata


@pytest.mark.unit
def test_file_fields_types_hierarchy_soft_delete_and_metadata(db_session: Session):
    user = make_user(db_session)
    project = make_project(db_session, user.id)

    parent = make_file(db_session, project.id, title="Chapter 1", file_type=FILE_TYPE_OUTLINE, content="Intro", order=0)
    assert (parent.project_id, parent.title, parent.file_type, parent.is_deleted, parent.deleted_at) == (
        project.id, "Chapter 1", FILE_TYPE_OUTLINE, False, None,
    )

    children = [
        make_file(db_session, project.id, title=f"F {ft}", file_type=ft, parent_id=parent.id, order=idx)
        for idx, ft in enumerate((FILE_TYPE_DRAFT, FILE_TYPE_CHARACTER, FILE_TYPE_LORE), start=1)
    ]
    queried = db_session.execute(select(File).where(File.parent_id == parent.id)).scalars().all()
    assert len(queried) == 3 and all(c.parent_id == parent.id for c in queried)

    # Metadata set/get/update
    char = children[1]
    char.set_metadata({"age": 25, "gender": "male", "role": "protagonist"})
    db_session.commit()
    db_session.refresh(char)
    meta = char.get_metadata()
    assert meta == {"age": 25, "gender": "male", "role": "protagonist"}
    meta["age"] = 26
    char.set_metadata(meta)
    db_session.commit()
    db_session.refresh(char)
    assert char.get_metadata()["age"] == 26

    # Soft delete
    parent.is_deleted = True
    parent.deleted_at = datetime.utcnow()
    db_session.commit()
    db_session.refresh(parent)
    assert parent.is_deleted is True and parent.deleted_at is not None
