"""Consolidated SQLModel repositories for material-library domain entities."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, or_
from sqlalchemy.orm import defer
from sqlmodel import Session, func, select

from models.material_models import (
    Chapter,
    Character,
    CharacterMention,
    CharacterRelationship,
    GoldenFinger,
    Novel,
    Plot,
    Story,
    StoryLine,
    StoryPlotLink,
    WorldView,
)

from .serialization import serialize_optional_json


def _merge_non_empty(
    obj: Any,
    data: dict[str, Any],
    fields: tuple[str, ...],
    json_fields: tuple[str, ...] = (),
) -> None:
    for field in fields:
        val = data.get(field)
        if val:
            setattr(obj, field, val)
    for field in json_fields:
        val = serialize_optional_json(data.get(field))
        if val:
            setattr(obj, field, val)


def _persist(session: Session, obj: Any) -> Any:
    session.add(obj)
    session.flush()
    return obj


class CharactersService:
    def list_by_novel(self, session: Session, novel_id: int) -> list[Character]:
        return list(session.exec(select(Character).where(Character.novel_id == novel_id)).all())


class StatsService:
    def count_stage1(self, session: Session, novel_id: int) -> dict[str, int]:
        summaries_count = session.exec(
            select(func.count(Chapter.id))
            .where(Chapter.novel_id == novel_id)
            .where(Chapter.summary.isnot(None))
        ).one()
        plots_count = session.exec(
            select(func.count(Plot.id))
            .join(Chapter, Plot.chapter_id == Chapter.id)
            .where(Chapter.novel_id == novel_id)
        ).one()
        return {"summaries_count": summaries_count, "plots_count": plots_count}


class StoryPlotsService:
    def link_plot_to_story(
        self,
        session: Session,
        story_id: int,
        plot_id: int,
        order_index: int | None = None,
        role: str | None = None,
    ) -> StoryPlotLink:
        return _persist(
            session,
            StoryPlotLink(
                story_id=story_id,
                plot_id=plot_id,
                order_index=order_index,
                role=role,
            ),
        )


class WorldViewService:
    def get_by_novel(self, session: Session, novel_id: int) -> WorldView | None:
        return session.exec(select(WorldView).where(WorldView.novel_id == novel_id)).first()

    def upsert(self, session: Session, novel_id: int, data: dict[str, Any]) -> str:
        existing = self.get_by_novel(session, novel_id)
        if existing:
            _merge_non_empty(
                existing,
                data,
                ("power_system", "world_structure"),
                json_fields=("key_factions", "special_rules"),
            )
            _persist(session, existing)
            return "updated"
        _persist(
            session,
            WorldView(
                novel_id=novel_id,
                power_system=data.get("power_system"),
                world_structure=data.get("world_structure"),
                key_factions=serialize_optional_json(data.get("key_factions")),
                special_rules=serialize_optional_json(data.get("special_rules")),
            ),
        )
        return "created"


class NovelsService:
    def get_by_id(self, session: Session, novel_id: int) -> Novel | None:
        return session.get(Novel, novel_id)

    def get_by_content_hash(
        self, session: Session, content_hash: str, user_id: str | None = None
    ) -> Novel | None:
        statement = (
            select(Novel)
            .where(Novel.source_meta.is_not(None))
            .where(Novel.source_meta.contains(f'"md5_checksum": "{content_hash}"'))
        )
        if user_id:
            statement = statement.where(Novel.user_id == user_id)
        return session.exec(statement).first()

    def list_chapter_ids(self, session: Session, novel_id: int) -> list[int]:
        return list(session.exec(select(Chapter.id).where(Chapter.novel_id == novel_id)).all())

    def create_novel(self, session: Session, data: dict[str, Any]) -> Novel:
        if "source_meta" in data and isinstance(data["source_meta"], dict):
            data["source_meta"] = json.dumps(data["source_meta"])
        return _persist(session, Novel(**data))

    def update_synopsis(self, session: Session, novel_id: int, synopsis: str) -> None:
        novel = session.get(Novel, novel_id)
        if not novel:
            raise ValueError(f"小说不存在: {novel_id}")
        novel.synopsis = synopsis
        _persist(session, novel)


class GoldenFingerService:
    def get_by_name(self, session: Session, novel_id: int, name: str) -> GoldenFinger | None:
        return session.exec(
            select(GoldenFinger).where(
                GoldenFinger.novel_id == novel_id, GoldenFinger.name == name
            )
        ).first()

    def upsert(self, session: Session, novel_id: int, data: dict[str, Any]) -> str:
        name = data.get("name")
        if not name:
            raise ValueError("Golden finger name is required")
        existing = self.get_by_name(session, novel_id, name)
        if existing:
            _merge_non_empty(
                existing,
                data,
                ("type", "description", "first_appearance_chapter_id"),
                json_fields=("evolution_history",),
            )
            _persist(session, existing)
            return "updated"
        _persist(
            session,
            GoldenFinger(
                novel_id=novel_id,
                name=name,
                type=data.get("type"),
                description=data.get("description"),
                first_appearance_chapter_id=data.get("first_appearance_chapter_id"),
                evolution_history=serialize_optional_json(data.get("evolution_history")),
            ),
        )
        return "created"


class PlotsService:
    def bulk_insert(
        self, session: Session, _novel_id: int | None = None, plots: Iterable[dict] = ()
    ) -> int:
        created = 0
        for p in plots:
            characters = p.get("data", {}).get("characters") or p.get("characters")
            if characters and isinstance(characters, list):
                characters = json.dumps(characters, ensure_ascii=False)
            session.add(
                Plot(
                    chapter_id=p["chapter_id"],
                    index=p.get("index", 0),
                    plot_type=p.get("type", "OTHER"),
                    description=p.get("description", ""),
                    characters=characters,
                )
            )
            created += 1
        session.flush()
        return created

    def list_by_novel(self, session: Session, novel_id: int) -> list[Plot]:
        return list(
            session.exec(
                select(Plot)
                .join(Chapter, Plot.chapter_id == Chapter.id)
                .where(Chapter.novel_id == novel_id)
                .order_by(Chapter.chapter_number, Plot.index)
            ).all()
        )

    def list_by_chapter_ids(self, session: Session, chapter_ids: list[int]) -> list[Plot]:
        if not chapter_ids:
            return []
        return list(
            session.exec(
                select(Plot)
                .where(Plot.chapter_id.in_(chapter_ids))
                .order_by(Plot.chapter_id, Plot.index)
            ).all()
        )


class ChaptersService:
    def get_by_id(self, session: Session, chapter_id: int) -> Chapter | None:
        return session.get(Chapter, chapter_id)

    def list_by_novel_ordered(
        self,
        session: Session,
        novel_id: int,
        chapter_ids: list[int] | None = None,
        *,
        include_content: bool = True,
    ) -> list[Chapter]:
        statement = select(Chapter).where(Chapter.novel_id == novel_id)
        if not include_content:
            statement = statement.options(defer(Chapter.original_content))
        if chapter_ids:
            statement = statement.where(Chapter.id.in_(chapter_ids))
        return list(session.exec(statement.order_by(Chapter.chapter_number)).all())

    def get_chapter_core_fields(self, session: Session, chapter_id: int) -> dict[str, Any] | None:
        chapter = session.get(Chapter, chapter_id)
        if not chapter:
            return None
        return {
            "novel_id": chapter.novel_id,
            "title": chapter.title or "",
            "number": chapter.chapter_number or 0,
            "content": chapter.original_content or "",
        }

    def create_chapters(
        self, session: Session, novel: Novel, chapters_data: Iterable[dict]
    ) -> list[int]:
        chapter_ids: list[int] = []
        for data in chapters_data:
            chapter = _persist(
                session,
                Chapter(
                    novel_id=novel.id,
                    chapter_number=data["chapter_number"],
                    title=data.get("title"),
                    original_content=data.get("content"),
                ),
            )
            chapter_ids.append(chapter.id)
        return chapter_ids

    def save_summary(self, session: Session, chapter_id: int, summary: str) -> None:
        chapter = session.get(Chapter, chapter_id)
        if chapter:
            chapter.summary = summary
            _persist(session, chapter)


class RelationshipsService:
    def get_relationship(
        self, session: Session, novel_id: int, character_a_id: int, character_b_id: int
    ) -> CharacterRelationship | None:
        return session.exec(
            select(CharacterRelationship).where(
                CharacterRelationship.novel_id == novel_id,
                (
                    (
                        (CharacterRelationship.character_a_id == character_a_id)
                        & (CharacterRelationship.character_b_id == character_b_id)
                    )
                    | (
                        (CharacterRelationship.character_a_id == character_b_id)
                        & (CharacterRelationship.character_b_id == character_a_id)
                    )
                ),
            )
        ).first()

    def upsert_relationships(
        self, session: Session, novel_id: int, items: Iterable[dict[str, Any]]
    ) -> tuple[int, int]:
        created = 0
        updated = 0
        for data in items:
            char_a_id = data.get("character_a_id")
            char_b_id = data.get("character_b_id")
            if not char_a_id or not char_b_id:
                continue
            existing = self.get_relationship(session, novel_id, char_a_id, char_b_id)
            if existing:
                _merge_non_empty(
                    existing,
                    data,
                    ("relationship_type", "sentiment", "description", "established_at_plot_id"),
                )
                session.add(existing)
                updated += 1
            else:
                session.add(
                    CharacterRelationship(
                        novel_id=novel_id,
                        character_a_id=char_a_id,
                        character_b_id=char_b_id,
                        relationship_type=data.get("relationship_type", "unknown"),
                        sentiment=data.get("sentiment"),
                        description=data.get("description"),
                        established_at_plot_id=data.get("established_at_plot_id"),
                    )
                )
                created += 1
        session.flush()
        return created, updated


class CharacterMentionsService:
    def get_by_novel(self, session: Session, novel_id: int) -> list[CharacterMention]:
        return list(
            session.exec(
                select(CharacterMention).where(CharacterMention.novel_id == novel_id)
            ).all()
        )

    def get_by_character_name_or_alias(
        self, session: Session, novel_id: int, name: str
    ) -> list[CharacterMention]:
        return [
            mention
            for mention in self.get_by_novel(session, novel_id)
            if mention.character_name == name or self._alias_matches(mention.aliases, name)
        ]

    def upsert_mention(
        self,
        session: Session,
        novel_id: int,
        chapter_id: int,
        character_name: str,
        data: dict,
    ) -> CharacterMention:
        existing = session.exec(
            select(CharacterMention).where(
                CharacterMention.novel_id == novel_id,
                CharacterMention.chapter_id == chapter_id,
                CharacterMention.character_name == character_name,
            )
        ).first()
        if existing:
            for key, value in data.items():
                if hasattr(existing, key):
                    setattr(existing, key, value)
            return _persist(session, existing)
        return _persist(
            session,
            CharacterMention(
                novel_id=novel_id,
                chapter_id=chapter_id,
                character_name=character_name,
                **data,
            ),
        )

    @staticmethod
    def _alias_matches(raw_aliases: str | None, name: str) -> bool:
        if not raw_aliases:
            return False
        try:
            parsed = json.loads(raw_aliases)
        except json.JSONDecodeError:
            parsed = raw_aliases
        if isinstance(parsed, list):
            return name in {str(alias).strip() for alias in parsed if str(alias).strip()}
        if isinstance(parsed, str):
            return name == parsed.strip()
        return False


def story_in_novel(novel_id: int):
    """SQL condition: the story belongs to ``novel_id`` (with storyline fallback)."""
    return or_(
        Story.novel_id == novel_id,
        and_(
            Story.novel_id.is_(None),
            Story.story_line_id.in_(select(StoryLine.id).where(StoryLine.novel_id == novel_id)),
        ),
    )


class StoriesService:
    def upsert_story(self, session: Session, novel_id: int, story_data: dict) -> int:
        title = story_data.get("title")
        synopsis = story_data.get("synopsis")
        existing = session.exec(
            select(Story).where(
                Story.novel_id == novel_id,
                Story.title == title,
                Story.synopsis == synopsis,
            )
        ).first()
        if existing:
            _merge_non_empty(
                existing,
                story_data,
                ("core_objective", "core_conflict", "story_type", "chapter_range"),
                json_fields=("themes",),
            )
            _persist(session, existing)
            return existing.id
        new_story = _persist(
            session,
            Story(
                novel_id=novel_id,
                title=title,
                synopsis=synopsis,
                core_objective=story_data.get("core_objective"),
                core_conflict=story_data.get("core_conflict"),
                story_type=story_data.get("story_type"),
                chapter_range=story_data.get("chapter_range"),
                themes=serialize_optional_json(story_data.get("themes")),
            ),
        )
        return new_story.id

    def attach_plots_to_story(
        self, session: Session, story_id: int, plot_ids: list[int]
    ) -> int:
        story = session.get(Story, story_id)
        if not story:
            return 0
        linked = set(
            session.exec(
                select(StoryPlotLink.plot_id).where(StoryPlotLink.story_id == story_id)
            ).all()
        )
        count = 0
        for order_index, raw_plot_id in enumerate(plot_ids):
            try:
                plot_id = int(raw_plot_id)
            except (TypeError, ValueError):
                continue
            if plot_id in linked:
                continue
            plot = session.get(Plot, plot_id)
            if not plot:
                continue
            if story.novel_id is not None:
                chapter = session.get(Chapter, plot.chapter_id)
                if not chapter or chapter.novel_id != story.novel_id:
                    continue
            linked.add(plot_id)
            session.add(
                StoryPlotLink(
                    story_id=story_id,
                    plot_id=plot_id,
                    order_index=order_index,
                    role="MAIN",
                )
            )
            count += 1
        session.flush()
        return count

    def create_storyline(self, session: Session, novel_id: int, data: dict) -> int:
        storyline = _persist(
            session,
            StoryLine(
                novel_id=novel_id,
                title=data.get("title"),
                description=data.get("description"),
                main_characters=serialize_optional_json(data.get("main_characters")),
                themes=serialize_optional_json(data.get("themes")),
            ),
        )
        return storyline.id

    def attach_stories_to_storyline(
        self, session: Session, storyline_id: int, story_ids: list[int]
    ) -> int:
        storyline = session.get(StoryLine, storyline_id)
        if not storyline:
            return 0
        updated = 0
        for sid in story_ids:
            story = session.get(Story, sid)
            if story and story.novel_id == storyline.novel_id:
                story.story_line_id = storyline_id
                session.add(story)
                updated += 1
        session.flush()
        return updated
