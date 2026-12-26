"""Official content-only maintenance preserves the DB identity users reference."""
import json
import stat
import sys
from typing import get_args

import pytest
from pydantic import ValidationError
from sqlmodel import select

import scripts.update_official_skill_content as content_script
from agent.skills.active_skills import load_active_skills, resolve_selected_skills
from agent.skills.context_injector import SkillContextInjector
from agent.skills.package import (
    MAX_INSTRUCTIONS_CHARS,
    MAX_RESOURCE_BYTES,
    MAX_RESOURCES_PER_SKILL,
    MAX_TOTAL_RESOURCE_BYTES,
)
from api.skills import ShareCategory
from models import PublicSkill, SkillResource, User, UserAddedSkill
from scripts.update_official_skill_content import (
    SkillCategory,
    SkillContentUpdate,
    SkillCreateSpec,
    apply_updates,
    create_official_skills,
)


def make_rows(session):
    user = User(email="content-update@example.com", username="contentupdate", hashed_password="hash")
    session.add(user)
    session.commit()
    official = PublicSkill(name="Existing", description="Before", instructions="Before instructions", source="official", status="approved", add_count=19, category="plot", tags='["old"]', skill_metadata='{"license":"MIT"}')
    community = PublicSkill(name="Existing", description="Community", instructions="Community instructions", source="community", status="approved")
    session.add_all([official, community])
    session.commit()
    link = UserAddedSkill(user_id=user.id, public_skill_id=official.id, custom_name="My name")
    session.add(link)
    session.commit()
    return user, official, community, link


def update_for(skill):
    return SkillContentUpdate(id=skill.id, name=skill.name, expected_description=skill.description, expected_instructions=skill.instructions, description="After", instructions="After instructions")


def test_content_update_reaches_existing_activation_without_reseeding(db_session):
    user, official, community, link = make_rows(db_session)
    identity = (official.id, official.name, official.category, official.tags, official.skill_metadata, official.add_count, official.status, link.id, link.custom_name)
    apply_updates(db_session, [update_for(official)])
    db_session.commit()
    db_session.expire_all()
    active = load_active_skills(db_session, user.id)
    assert [(s.name, s.instructions) for s in active] == [("My name", "After instructions")]
    assert resolve_selected_skills(db_session, user.id, [link.id])[0].instructions == "After instructions"
    assert "After" in SkillContextInjector().build_skill_catalog(db_session, user.id)
    assert community.instructions == "Community instructions"
    assert identity == (official.id, official.name, official.category, official.tags, official.skill_metadata, official.add_count, official.status, link.id, link.custom_name)
    assert len(db_session.exec(select(PublicSkill)).all()) == 2


@pytest.mark.parametrize("change", ["source", "status", "name", "instructions", "description"])
def test_changed_snapshot_or_wrong_identity_is_rejected(db_session, change):
    _, official, _, _ = make_rows(db_session)
    patch = update_for(official)
    setattr(official, change, "changed")
    db_session.add(official)
    db_session.commit()
    with pytest.raises(ValueError):
        apply_updates(db_session, [patch])
    db_session.rollback()
    assert getattr(official, change) == "changed"


def test_duplicate_ids_are_rejected(db_session):
    _, official, _, _ = make_rows(db_session)
    patch = update_for(official)
    with pytest.raises(ValueError):
        apply_updates(db_session, [patch, patch])
    assert official.instructions == "Before instructions"


def test_entire_batch_is_validated_before_any_row_is_changed(db_session):
    _, official, community, _ = make_rows(db_session)
    with pytest.raises(ValueError):
        apply_updates(db_session, [update_for(official), update_for(community)])
    db_session.rollback()
    assert official.instructions == "Before instructions"
    assert community.instructions == "Community instructions"


# ---- L3 SkillResource CAS and official skill creation ----


def resource_map(session, skill_id):
    rows = session.exec(select(SkillResource).where(SkillResource.public_skill_id == skill_id)).all()
    return {row.path: (row.content, row.size) for row in rows}


def seed_resources(session, skill, mapping):
    for path, content in mapping.items():
        session.add(SkillResource(public_skill_id=skill.id, path=path, content=content, size=len(content.encode())))
    session.commit()


def resource_update_for(skill, expected, new):
    return SkillContentUpdate(
        id=skill.id, name=skill.name, expected_description=skill.description,
        expected_instructions=skill.instructions, description=skill.description,
        instructions=skill.instructions, expected_resources=expected, resources=new,
    )


def test_text_only_patch_leaves_resources_untouched(db_session):
    _, official, _, _ = make_rows(db_session)
    seed_resources(db_session, official, {"references/a.md": "A"})
    before = apply_updates(db_session, [update_for(official)])
    db_session.commit()
    assert before[0]["resources"] == {"references/a.md": "A"}
    assert resource_map(db_session, official.id) == {"references/a.md": ("A", 1)}


def test_resource_cas_adds_updates_and_deletes_atomically(db_session):
    _, official, community, _ = make_rows(db_session)
    seed_resources(db_session, official, {"references/keep.md": "old", "references/drop.md": "gone"})
    seed_resources(db_session, community, {"references/keep.md": "community"})
    patch = resource_update_for(
        official,
        {"references/keep.md": "old", "references/drop.md": "gone"},
        {"references/keep.md": "新内容", "references/new.md": "added"},
    )
    before = apply_updates(db_session, [patch])
    db_session.commit()
    assert before[0]["resources"] == {"references/keep.md": "old", "references/drop.md": "gone"}
    assert resource_map(db_session, official.id) == {
        "references/keep.md": ("新内容", len("新内容".encode())),
        "references/new.md": ("added", 5),
    }
    assert resource_map(db_session, community.id) == {"references/keep.md": ("community", 9)}


@pytest.mark.parametrize("expected", [{}, {"references/a.md": "stale"}, {"references/a.md": "A", "references/b.md": "B"}])
def test_resource_snapshot_mismatch_aborts_before_any_change(db_session, expected):
    _, official, _, _ = make_rows(db_session)
    seed_resources(db_session, official, {"references/a.md": "A"})
    patch = resource_update_for(official, expected, {"references/a.md": "changed"})
    patch.description = "After"
    with pytest.raises(ValueError, match="resource snapshot mismatch"):
        apply_updates(db_session, [patch])
    db_session.rollback()
    db_session.expire_all()
    assert official.description == "Before"
    assert resource_map(db_session, official.id) == {"references/a.md": ("A", 1)}


def test_expected_resources_alone_is_a_pure_cas_guard(db_session):
    _, official, _, _ = make_rows(db_session)
    patch = update_for(official)
    patch.expected_resources = {"references/missing.md": "x"}
    with pytest.raises(ValueError):
        apply_updates(db_session, [patch])
    db_session.rollback()
    patch.expected_resources = {}
    apply_updates(db_session, [patch])
    db_session.commit()
    assert official.instructions == "After instructions"


@pytest.mark.parametrize(
    "resources",
    [
        {"../escape.md": "x"},
        {"/abs/a.md": "x"},
        {"scripts/run.md": "x"},
        {"references/a.exe": "x"},
        {"references/empty.md": "   "},
        {"references/nul.md": "a\x00b"},
        {"references/big.md": "x" * (MAX_RESOURCE_BYTES + 1)},
        {f"references/{i}.md": "x" for i in range(MAX_RESOURCES_PER_SKILL + 1)},
        {
            f"references/{i}.md": "x" * MAX_RESOURCE_BYTES
            for i in range(MAX_TOTAL_RESOURCE_BYTES // MAX_RESOURCE_BYTES + 1)
        },
        {"references/a.md": "x", " references/a.md": "y"},
    ],
)
def test_resource_limits_and_paths_are_validated(resources):
    with pytest.raises(ValidationError):
        SkillContentUpdate(
            id="x", name="n", expected_description=None, expected_instructions="i",
            description="d", instructions="i", expected_resources={}, resources=resources,
        )
    with pytest.raises(ValidationError):
        SkillCreateSpec(name="n", description="d", instructions="i", resources=resources)


def test_resources_without_snapshot_are_rejected():
    with pytest.raises(ValidationError):
        SkillContentUpdate(
            id="x", name="n", expected_description=None, expected_instructions="i",
            description="d", instructions="i", resources={"references/a.md": "x"},
        )


def test_apply_updates_accepts_28_resources_within_new_budget(db_session):
    _, official, _, _ = make_rows(db_session)
    resources = {f"references/题材-{i:02d}.md": "原" * 4200 for i in range(28)}
    total_bytes = sum(len(content.encode("utf-8")) for content in resources.values())
    assert 256 * 1024 < total_bytes <= MAX_TOTAL_RESOURCE_BYTES
    patch = SkillContentUpdate(
        id=official.id,
        name=official.name,
        expected_description=official.description,
        expected_instructions=official.instructions,
        description=official.description,
        instructions=official.instructions,
        expected_resources={},
        resources=resources,
    )
    apply_updates(db_session, [patch])
    db_session.commit()
    stored = resource_map(db_session, official.id)
    assert len(stored) == 28
    assert sum(size for _, size in stored.values()) == total_bytes


def test_create_official_skill_with_resources(db_session):
    spec = SkillCreateSpec(
        name="章节审稿", description="挑毛病不背书", instructions="只读审稿", category="writing",
        tags=["审稿"], resources={"references/rubric.md": "检查 OOC"},
    )
    created = create_official_skills(db_session, [spec])
    db_session.commit()
    skill = db_session.exec(select(PublicSkill).where(PublicSkill.name == "章节审稿")).one()
    assert (skill.source, skill.status, skill.author_id, json.loads(skill.tags)) == ("official", "approved", None, ["审稿"])
    assert created[0]["id"] == skill.id and created[0]["resources"] == {"references/rubric.md": "检查 OOC"}
    assert resource_map(db_session, skill.id) == {"references/rubric.md": ("检查 OOC", len("检查 OOC".encode()))}


def test_create_rejects_existing_official_name_and_rolls_back_batch(db_session):
    _, official, _, _ = make_rows(db_session)
    fresh = SkillCreateSpec(name="Fresh", description="d", instructions="i")
    clash = SkillCreateSpec(name=official.name, description="d", instructions="i")
    with pytest.raises(ValueError, match="already exists"):
        create_official_skills(db_session, [fresh, clash])
    db_session.rollback()
    with pytest.raises(ValueError):
        create_official_skills(db_session, [fresh, fresh])
    db_session.rollback()
    assert db_session.exec(select(PublicSkill).where(PublicSkill.name == "Fresh")).first() is None


def test_create_dry_run_rolls_back(db_session):
    create_official_skills(db_session, [SkillCreateSpec(name="DryRun", description="d", instructions="i", resources={"references/a.md": "A"})])
    db_session.rollback()
    assert db_session.exec(select(PublicSkill).where(PublicSkill.name == "DryRun")).first() is None
    assert db_session.exec(select(SkillResource)).all() == []


def test_create_spec_rejects_untrimmed_name():
    with pytest.raises(ValidationError):
        SkillCreateSpec(name=" 章节审稿", description="d", instructions="i")


def _run_cli(monkeypatch, capsys, *argv):
    import database
    from tests.conftest import test_engine

    monkeypatch.setattr(database, "sync_engine", test_engine)
    monkeypatch.setattr(sys, "argv", ["update_official_skill_content.py", *argv])
    content_script.main()
    return json.loads(capsys.readouterr().out)


def test_cli_apply_writes_private_backup_with_resources(db_session, tmp_path, monkeypatch, capsys):
    _, official, _, _ = make_rows(db_session)
    seed_resources(db_session, official, {"references/a.md": "A"})
    patch_file = tmp_path / "patch.json"
    patch_file.write_text(json.dumps([resource_update_for(official, {"references/a.md": "A"}, {"references/b.md": "B"}).model_dump()]))
    backup = tmp_path / "backup.json"
    summary = _run_cli(monkeypatch, capsys, str(patch_file), "--apply", "--backup", str(backup))
    assert summary == {"applied": True, "matched_skills": 1}
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert json.loads(backup.read_text())[0]["resources"] == {"references/a.md": "A"}
    db_session.expire_all()
    assert resource_map(db_session, official.id) == {"references/b.md": ("B", 1)}


def test_cli_create_defaults_to_dry_run(db_session, tmp_path, monkeypatch, capsys):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps([{"name": "章节审稿", "description": "d", "instructions": "i"}, {"name": "Untranslated", "description": "d", "instructions": "i"}]))
    summary = _run_cli(monkeypatch, capsys, "--create", str(spec_file))
    assert summary == {"applied": False, "created_skills": 2, "missing_translation": ["Untranslated"]}
    db_session.expire_all()
    assert db_session.exec(select(PublicSkill)).all() == []


def test_tags_and_metadata_cas_update(db_session):
    _, official, _, _ = make_rows(db_session)
    patch = update_for(official)
    patch.expected_tags, patch.tags = ["old"], ["新", "审稿"]
    patch.expected_skill_metadata, patch.skill_metadata = '{"license":"MIT"}', '{"license":"MIT","sources":["x"]}'
    before = apply_updates(db_session, [patch])
    db_session.commit()
    db_session.expire_all()
    assert (before[0]["tags"], before[0]["skill_metadata"]) == ('["old"]', '{"license":"MIT"}')
    assert json.loads(official.tags) == ["新", "审稿"]
    assert official.skill_metadata == '{"license":"MIT","sources":["x"]}'


@pytest.mark.parametrize("field", ["expected_tags", "expected_skill_metadata"])
def test_tags_or_metadata_mismatch_aborts(db_session, field):
    _, official, _, _ = make_rows(db_session)
    patch = update_for(official)
    patch.expected_tags, patch.tags = ["old"], ["new"]
    patch.expected_skill_metadata, patch.skill_metadata = '{"license":"MIT"}', "{}"
    setattr(patch, field, ["stale"] if field == "expected_tags" else '{"license": "MIT"}')
    with pytest.raises(ValueError, match="snapshot mismatch"):
        apply_updates(db_session, [patch])
    db_session.rollback()
    db_session.expire_all()
    assert (official.description, official.tags) == ("Before", '["old"]')


@pytest.mark.parametrize(
    "extra",
    [
        {"tags": ["x"]},
        {"skill_metadata": "{}"},
        {"expected_skill_metadata": "{}", "skill_metadata": "[1]"},
        {"expected_skill_metadata": "{}", "skill_metadata": "not json"},
        {"expected_skill_metadata": "{}", "skill_metadata": json.dumps({"k": "x" * 20000})},
        {"instructions": "x" * (MAX_INSTRUCTIONS_CHARS + 1)},
    ],
)
def test_update_field_validation(extra):
    base = {"id": "x", "name": "n", "expected_description": None, "expected_instructions": "i", "description": "d", "instructions": "i"}
    with pytest.raises(ValidationError):
        SkillContentUpdate(**{**base, **extra})


def test_create_category_matches_share_category_and_metadata_is_stored(db_session):
    assert set(get_args(SkillCategory)) == set(get_args(ShareCategory))
    with pytest.raises(ValidationError):
        SkillCreateSpec(name="n", description="d", instructions="i", category="review")
    with pytest.raises(ValidationError):
        SkillCreateSpec(name="n", description="d", instructions="i", skill_metadata="[]")
    spec = SkillCreateSpec(name="Meta", description="d", instructions="i", category="style", skill_metadata='{"license":"MIT"}')
    create_official_skills(db_session, [spec])
    db_session.commit()
    skill = db_session.exec(select(PublicSkill).where(PublicSkill.name == "Meta")).one()
    assert (skill.category, skill.skill_metadata) == ("style", '{"license":"MIT"}')
