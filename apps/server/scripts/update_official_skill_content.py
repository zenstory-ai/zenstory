#!/usr/bin/env python3
"""Apply a reviewed, snapshot-matched content patch to official DB skills, or create new ones.

No catalog/default content is bundled. Dry-run is the default. The caller owns
one transaction for the entire patch; identities, metadata and user links stay.
Optional ``resources`` / ``tags`` / ``skill_metadata`` replace those values after an exact
``expected_*`` snapshot match; ``--create`` inserts new official skills.

Locking boundary: each target PublicSkill row is read ``FOR UPDATE`` (PostgreSQL; SQLite serializes
writers) and its text/tags/metadata are re-checked in the UPDATE itself. SkillResource rows are
compared after that lock but are not locked themselves, so a resource edit that bypasses the parent
row and commits between the comparison and this transaction's write can be overwritten. Run the
script while no admin is editing the same skills, and read the result back.
"""
import argparse
import json
import os
import sys
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator  # noqa: E402
from sqlalchemy import update  # noqa: E402
from sqlmodel import Session, select  # noqa: E402

from agent.skills.active_skills import list_skill_resources  # noqa: E402
from agent.skills.package import (  # noqa: E402
    MAX_INSTRUCTIONS_CHARS,
    MAX_RESOURCES_PER_SKILL,
    MAX_SKILL_METADATA_BYTES,
    MAX_TOTAL_RESOURCE_BYTES,
    validate_resource_content,
    validate_resource_path,
)
from config.datetime_utils import utcnow  # noqa: E402
from config.official_skill_translations import OFFICIAL_SKILL_EN  # noqa: E402
from models import PublicSkill, SkillResource  # noqa: E402

# Same values as api.skills.ShareCategory (kept local so the script does not import the API layer).
SkillCategory = Literal["writing", "character", "worldbuilding", "plot", "style"]


def validate_skill_metadata(text: str) -> str:
    """A JSON object within the package metadata size limit; stored verbatim."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("skill_metadata must be JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("skill_metadata must be a JSON object")
    if len(text.encode("utf-8")) > MAX_SKILL_METADATA_BYTES:
        raise ValueError(f"skill_metadata exceeds {MAX_SKILL_METADATA_BYTES} bytes")
    return text


def _stored_tags(raw: str | None) -> list[str] | None:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, list) else None


def validate_resource_map(resources: dict[str, str]) -> dict[str, str]:
    """Validate a complete resource set with the same path/size rules as skill packages."""
    if len(resources) > MAX_RESOURCES_PER_SKILL:
        raise ValueError(f"At most {MAX_RESOURCES_PER_SKILL} resources per skill")
    normalized: dict[str, str] = {}
    total = 0
    for path, content in resources.items():
        clean_path = validate_resource_path(path)
        if clean_path in normalized:
            raise ValueError(f"Duplicate resource path after normalization: {path!r}")
        if not content.strip() or "\x00" in content:
            raise ValueError(f"Resource must be non-empty text without NUL: {clean_path}")
        total += validate_resource_content(content)
        normalized[clean_path] = content
    if total > MAX_TOTAL_RESOURCE_BYTES:
        raise ValueError(f"Resources exceed {MAX_TOTAL_RESOURCE_BYTES} bytes in total")
    return normalized


class SkillContentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    expected_description: str | None
    expected_instructions: str
    description: str = Field(min_length=1, max_length=1024)
    instructions: str = Field(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)
    # Exact current {path: content} of the skill's resources ({} = none); required with ``resources``.
    expected_resources: dict[str, str] | None = None
    # Complete new resource set: missing paths are deleted, others inserted or updated.
    resources: dict[str, str] | None = None
    # Current tags list / exact stored skill_metadata string; required with the new value.
    expected_tags: list[str] | None = None
    tags: list[str] | None = None
    expected_skill_metadata: str | None = None
    skill_metadata: str | None = None

    @model_validator(mode="after")
    def _new_values_require_snapshot(self) -> "SkillContentUpdate":
        if self.resources is not None:
            if self.expected_resources is None:
                raise ValueError("resources requires expected_resources (use {} when the skill has none)")
            self.resources = validate_resource_map(self.resources)
        if self.tags is not None and self.expected_tags is None:
            raise ValueError("tags requires expected_tags")
        if self.skill_metadata is not None:
            if self.expected_skill_metadata is None:
                raise ValueError("skill_metadata requires expected_skill_metadata")
            validate_skill_metadata(self.skill_metadata)
        return self


class SkillCreateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1024)
    instructions: str = Field(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)
    category: SkillCategory = "writing"
    tags: list[str] = Field(default_factory=list)
    skill_metadata: str = "{}"
    resources: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name_is_trimmed(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("name must not have leading or trailing whitespace")
        return value

    @field_validator("skill_metadata")
    @classmethod
    def _valid_metadata(cls, value: str) -> str:
        return validate_skill_metadata(value)

    @field_validator("resources")
    @classmethod
    def _valid_resources(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_resource_map(value)


def _resource_snapshot(session: Session, public_skill_id: str) -> dict[str, str]:
    return {row.path: row.content for row in list_skill_resources(session, public_skill_id=public_skill_id)}


def _sync_resources(session: Session, public_skill_id: str, resources: dict[str, str]) -> None:
    """Make the skill's SkillResource rows equal ``resources`` (already validated)."""
    existing = {row.path: row for row in list_skill_resources(session, public_skill_id=public_skill_id)}
    for path, row in existing.items():
        if path not in resources:
            session.delete(row)
    session.flush()
    now = utcnow()
    for path, content in resources.items():
        row = existing.get(path)
        if row is None:
            session.add(SkillResource(
                public_skill_id=public_skill_id, path=path, content=content,
                size=len(content.encode("utf-8")), created_at=now, updated_at=now,
            ))
        elif row.content != content:
            row.content = content
            row.size = len(content.encode("utf-8"))
            row.updated_at = now
            session.add(row)
    session.flush()


def apply_updates(session: Session, patches: list[SkillContentUpdate]) -> list[dict]:
    """Validate the complete snapshot, then CAS text (and resources when given); caller commits/rolls back."""
    if not patches or len({patch.id for patch in patches}) != len(patches):
        raise ValueError("Patch must contain distinct existing skill IDs")
    before = []
    for patch in patches:
        skill = session.exec(select(PublicSkill).where(PublicSkill.id == patch.id).with_for_update()).first()
        if not skill or (skill.source, skill.status, skill.name, skill.description, skill.instructions) != (
            "official", "approved", patch.name, patch.expected_description, patch.expected_instructions,
        ):
            raise ValueError(f"Official skill snapshot mismatch: {patch.id}")
        if patch.expected_tags is not None and _stored_tags(skill.tags) != patch.expected_tags:
            raise ValueError(f"Official skill tags snapshot mismatch: {patch.id}")
        if patch.expected_skill_metadata is not None and skill.skill_metadata != patch.expected_skill_metadata:
            raise ValueError(f"Official skill metadata snapshot mismatch: {patch.id}")
        resources = _resource_snapshot(session, skill.id)
        if patch.expected_resources is not None and resources != patch.expected_resources:
            raise ValueError(f"Official skill resource snapshot mismatch: {patch.id}")
        before.append({**skill.model_dump(mode="json"), "resources": resources})

    for patch, snapshot in zip(patches, before, strict=True):
        values = {"description": patch.description, "instructions": patch.instructions, "updated_at": utcnow()}
        if patch.tags is not None:
            values["tags"] = json.dumps(patch.tags, ensure_ascii=False)
        if patch.skill_metadata is not None:
            values["skill_metadata"] = patch.skill_metadata
        result = session.exec(
            update(PublicSkill).where(
                PublicSkill.id == patch.id,
                PublicSkill.source == "official",
                PublicSkill.status == "approved",
                PublicSkill.name == patch.name,
                PublicSkill.description == patch.expected_description,
                PublicSkill.instructions == patch.expected_instructions,
                PublicSkill.tags == snapshot["tags"],
                PublicSkill.skill_metadata == snapshot["skill_metadata"],
            ).values(**values)
        )
        if result.rowcount != 1:
            raise ValueError(f"Official skill changed during update: {patch.id}")
        if patch.resources is not None:
            _sync_resources(session, patch.id, patch.resources)
    return before


def create_official_skills(session: Session, specs: list[SkillCreateSpec]) -> list[dict]:
    """Insert new approved official skills with their resources; caller commits/rolls back.

    A name already used by any official row (any status) aborts the whole batch; community
    skills may share a name, as they already can with existing official skills.
    """
    if not specs or len({spec.name for spec in specs}) != len(specs):
        raise ValueError("Create spec must contain distinct skill names")
    for spec in specs:
        clash = session.exec(
            select(PublicSkill.id).where(PublicSkill.source == "official", PublicSkill.name == spec.name)
        ).first()
        if clash:
            raise ValueError(f"Official skill already exists: {spec.name}")

    created = []
    for spec in specs:
        now = utcnow()
        skill = PublicSkill(
            name=spec.name,
            description=spec.description,
            instructions=spec.instructions,
            category=spec.category,
            tags=json.dumps(spec.tags, ensure_ascii=False),
            skill_metadata=spec.skill_metadata,
            source="official",
            status="approved",
            created_at=now,
            updated_at=now,
        )
        session.add(skill)
        session.flush()
        _sync_resources(session, skill.id, spec.resources)
        created.append({**skill.model_dump(mode="json"), "resources": spec.resources})
    return created


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", type=Path, nargs="?", help="Reviewed JSON array of content updates")
    parser.add_argument("--create", type=Path, help="Reviewed JSON array of new official skills")
    parser.add_argument("--apply", action="store_true", help="Commit; otherwise validate and roll back")
    parser.add_argument("--backup", type=Path, help="Required for --apply; new private backup file")
    args = parser.parse_args()
    if (args.patch is None) == (args.create is None):
        parser.error("give exactly one of a patch file or --create <spec.json>")
    if args.apply and args.backup is None:
        parser.error("--apply requires --backup")
    if args.create is not None:
        specs = [SkillCreateSpec.model_validate(row) for row in json.loads(args.create.read_text())]
    else:
        patches = [SkillContentUpdate.model_validate(row) for row in json.loads(args.patch.read_text())]

    from database import sync_engine

    with Session(sync_engine) as session, session.begin():
        if args.create is not None:
            record = {"created": create_official_skills(session, specs)}
            summary = {
                "applied": args.apply,
                "created_skills": len(specs),
                "missing_translation": [spec.name for spec in specs if spec.name not in OFFICIAL_SKILL_EN],
            }
        else:
            record = apply_updates(session, patches)
            summary = {"applied": args.apply, "matched_skills": len(patches)}
        if not args.apply:
            session.rollback()
        else:
            fd = os.open(args.backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as backup:
                json.dump(record, backup, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
