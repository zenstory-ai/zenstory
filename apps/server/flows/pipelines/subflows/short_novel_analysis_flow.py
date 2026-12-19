"""Lossless 2-call full-text decomposition flow for commercial short stories.

Reads the entire short story verbatim (no chunking distortion) in two LLM calls:
1. Core: structured synopsis (story core, emotion curve, 5-act, overview),
   section summaries, and 10-25 key dramatic plots.
2. Structure & entities: 3-6 stories, 1-2 storylines, core characters, and
   optional golden_fingers / world_view (strictly empty when realistic).
"""
from __future__ import annotations

import json
import time
from typing import Any

from prefect import flow, get_run_logger
from sqlmodel import col, delete, select

from config.material_settings import (
    TRIAL_MAX_CHARACTER_ENTITIES,
    TRIAL_MERGED_OUTPUT_TOKENS,
)
from flows.database_session import get_db_session
from flows.utils import api_task, call_material_llm, get_material_llm_client
from flows.utils.helpers import (
    create_checkpoint_manager,
    create_performance_monitor,
    filter_character_data,
    merge_aliases,
    normalize_alias,
)
from flows.utils.helpers.exceptions import LLMOutputError
from prompts import create_short_novel_core_prompt, create_short_novel_structure_prompt

SHORT_MAX_CHARACTER_ENTITIES = 15
SHORT_DIRECT_ENABLED_STAGES: dict[str, bool] = {
    "chapter_summaries": True,
    "synopsis": True,
    "plots": True,
    "stories": True,
    "storylines": True,
    "characters": True,
    "relationships": False,
    "meta": True,
}

_VALID_PLOT_TYPES = frozenset(
    {"CONFLICT", "TURNING_POINT", "REVEAL", "ACTION", "DIALOGUE", "SETUP", "RESOLUTION", "OTHER"}
)
_VALID_STORY_TYPES = frozenset(
    {
        "main", "romance", "growth", "revenge", "treasure", "conflict",
        "mystery", "cultivation", "daily", "crisis", "battle", "exploration", "other",
    }
)
_VALID_ARCHETYPES = frozenset({"protagonist", "antagonist", "supporting", "minor"})


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _to_str_list(raw: Any, *, limit: int | None = None) -> list[str]:
    if not isinstance(raw, list):
        return []
    cleaned = [str(item).strip() for item in raw if str(item).strip()]
    return cleaned[:limit] if limit is not None else cleaned


def _format_manuscript(title: str, genre: str | None, chapters: list[dict[str, Any]]) -> str:
    header = [f"作品标题：{title}"]
    if genre:
        header.append(f"识别题材：{genre}")
    header.append(f"共 {len(chapters)} 节，总计 {sum(len(c['content']) for c in chapters)} 字")
    sections = [f"### 第{c['chapter_number']}节 {c['title']}\n{c['content']}" for c in chapters]
    return "\n".join(header) + "\n\n【完整正文】\n" + "\n\n".join(sections)


def _format_chapter_range(nums: list[int], total: int) -> str | None:
    clean = sorted({n for n in nums if isinstance(n, int) and not isinstance(n, bool)})
    if total == 1:
        return "全文"
    if not clean:
        return None
    return f"第{clean[0]}节" if len(clean) == 1 else f"第{clean[0]}节 - 第{clean[-1]}节"


def _clean_world_view(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    factions = [
        item for item in (raw.get("key_factions") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    cleaned = {
        "power_system": str(raw.get("power_system") or "").strip() or None,
        "world_structure": str(raw.get("world_structure") or "").strip() or None,
        "key_factions": factions or None,
        "special_rules": str(raw.get("special_rules") or "").strip() or None,
    }
    return cleaned if any(cleaned.values()) else None


def _filter_short_characters(raw_chars: list[dict[str, Any]], max_characters: int, logger: Any) -> list[dict[str, Any]]:
    """Apply character noise filtering while preserving first-person nameless protagonist '我'."""
    narrator: dict[str, Any] | None = None
    rest: list[dict[str, Any]] = []
    for item in raw_chars:
        name = str(item.get("name") or "").strip()
        archetype = str(item.get("archetype") or "").strip().lower()
        if name == "我" and archetype == "protagonist" and narrator is None:
            narrator = dict(item)
        else:
            rest.append(item)

    filtered = filter_character_data(rest, logger=logger)
    if narrator is not None:
        filtered = [narrator, *filtered]
    return filtered[:max_characters]


def _call_short_llm(novel_id: int, system_prompt: str, user_message: str) -> dict[str, Any]:
    response = call_material_llm(
        messages=[{"role": "user", "content": user_message}],
        system_prompt=system_prompt,
        usage_novel_id=novel_id,
        trial_output_tokens=TRIAL_MERGED_OUTPUT_TOKENS,
        reasoning_effort="low",
    )
    data = get_material_llm_client().extract_json_from_response(response)
    if not isinstance(data, dict):
        raise LLMOutputError("短篇拆解返回非 JSON 对象")
    return data


@api_task(name="analyze_short_novel_core", retries=3)
def analyze_short_novel_core_task(
    novel_id: int,
    manuscript_block: str,
    chapter_numbers: list[int],
) -> dict[str, Any]:
    """Call 1: extract short-story synopsis, section summaries, and key plots."""
    user_message = (
        f"{manuscript_block}\n\n【本次提取任务】\n"
        f"可用节号列表：{chapter_numbers}\n"
        "请输出 synopsis（故事核/情绪走法/五段结构/完整梗概）、section_summaries 与 "
        "plots（10-25条高信号关键节点，单节短文可酌减），输出严格 JSON。"
    )
    return _call_short_llm(
        novel_id, create_short_novel_core_prompt(novel_type="web_short"), user_message
    )


@api_task(name="analyze_short_novel_structure", retries=3)
def analyze_short_novel_structure_task(
    novel_id: int,
    manuscript_block: str,
    chapter_numbers: list[int],
    *,
    max_characters: int = SHORT_MAX_CHARACTER_ENTITIES,
) -> dict[str, Any]:
    """Call 2: extract stories, storylines, characters, and optional mechanics/worldview."""
    user_message = (
        f"{manuscript_block}\n\n【本次提取任务】\n"
        f"可用节号列表：{chapter_numbers}\n"
        f"请输出 stories（3-6个独立剧情段，短片段1-3个）、storylines（1-2条）、"
        f"characters（最多 {max_characters} 个核心人物），以及 golden_fingers 与 world_view"
        "（仅当原文确实存在特殊机制/设定时输出，否则必须返回 [] 和 null），输出严格 JSON。"
    )
    return _call_short_llm(
        novel_id, create_short_novel_structure_prompt(novel_type="web_short"), user_message
    )


def _persist_core(
    db: Any,
    novel_id: int,
    chapters: list[dict[str, Any]],
    ch_id_by_num: dict[int, int],
    core_data: dict[str, Any],
) -> tuple[bool, int, int]:
    from models.material_models import Plot, StoryPlotLink
    from services.material.chapters_service import ChaptersService
    from services.material.novels_service import NovelsService
    from services.material.plots_service import PlotsService

    first_ch_id = chapters[0]["id"]
    synopsis_text = str(core_data.get("synopsis") or "").strip()
    synopsis_ok = bool(synopsis_text)

    ch_svc = ChaptersService()
    parsed_summaries: list[tuple[int, str]] = []
    seen_ch: set[int] = set()
    for item in core_data.get("section_summaries") or []:
        if not isinstance(item, dict):
            continue
        summary = str(item.get("summary") or "").strip()
        target_id = ch_id_by_num.get(_to_int(item.get("chapter_number")))
        if target_id is None and len(chapters) == 1:
            target_id = first_ch_id
        if summary and target_id is not None and target_id not in seen_ch:
            parsed_summaries.append((target_id, summary))
            seen_ch.add(target_id)
    if not parsed_summaries and len(chapters) == 1 and synopsis_ok:
        parsed_summaries.append((first_ch_id, synopsis_text[:300]))

    plots_payload: list[dict[str, Any]] = []
    for idx, item in enumerate(core_data.get("plots") or [], start=1):
        if not isinstance(item, dict):
            continue
        desc = str(item.get("description") or "").strip()
        if not desc:
            continue
        raw_type = str(item.get("plot_type") or "OTHER").strip().upper()
        seq = _to_int(item.get("sequence"))
        plots_payload.append(
            {
                "chapter_id": ch_id_by_num.get(_to_int(item.get("chapter_number")), first_ch_id),
                "index": seq if seq is not None and seq >= 1 else idx,
                "description": desc,
                "type": raw_type if raw_type in _VALID_PLOT_TYPES else "OTHER",
                "characters": _to_str_list(item.get("characters")),
            }
        )

    if not synopsis_ok and not parsed_summaries and not plots_payload:
        raise LLMOutputError("短篇核心拆解返回空结果")

    if synopsis_ok:
        NovelsService().update_synopsis(db, novel_id, synopsis_text)
    for target_id, summary in parsed_summaries:
        ch_svc.save_summary(db, target_id, summary)

    plots_count = 0
    if plots_payload:
        target_ch_ids = [c["id"] for c in chapters]
        old_plot_ids = list(
            db.exec(select(Plot.id).where(col(Plot.chapter_id).in_(target_ch_ids))).all()
        )
        if old_plot_ids:
            db.exec(delete(StoryPlotLink).where(col(StoryPlotLink.plot_id).in_(old_plot_ids)))
            db.exec(delete(Plot).where(col(Plot.id).in_(old_plot_ids)))
            db.flush()
        plots_count = PlotsService().bulk_insert(db, novel_id, plots_payload)

    return synopsis_ok, len(parsed_summaries), plots_count


def _persist_structure(
    db: Any,
    novel_id: int,
    chapters: list[dict[str, Any]],
    ch_id_by_num: dict[int, int],
    struct_data: dict[str, Any],
    max_characters: int,
    logger: Any,
) -> tuple[int, int, int, int]:
    from models.material_models import Character, Story, StoryLine, StoryPlotLink
    from services.material.characters_service import CharactersService
    from services.material.golden_finger_service import GoldenFingerService
    from services.material.plots_service import PlotsService
    from services.material.stories_service import StoriesService
    from services.material.world_view_service import WorldViewService

    first_ch_id = chapters[0]["id"]
    chapter_nums = [c["chapter_number"] for c in chapters]

    parsed_stories: list[tuple[dict[str, Any], list[int]]] = []
    for item in struct_data.get("stories") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        synopsis = str(item.get("synopsis") or "").strip()
        if not title or not synopsis:
            continue
        raw_type = str(item.get("story_type") or "main").strip().lower()
        raw_nums = item.get("chapter_numbers")
        valid_nums = (
            [n for raw in raw_nums if (n := _to_int(raw)) in ch_id_by_num]
            if isinstance(raw_nums, list)
            else []
        ) or chapter_nums
        parsed_stories.append(
            (
                {
                    "title": title[:500],
                    "synopsis": synopsis,
                    "core_objective": str(item.get("core_objective") or "").strip() or None,
                    "core_conflict": str(item.get("core_conflict") or "").strip() or None,
                    "story_type": raw_type if raw_type in _VALID_STORY_TYPES else "other",
                    "themes": _to_str_list(item.get("themes"), limit=3),
                    "chapter_range": _format_chapter_range(valid_nums, len(chapters)),
                },
                valid_nums,
            )
        )

    raw_chars = [c for c in (struct_data.get("characters") or []) if isinstance(c, dict)]
    filtered_chars = _filter_short_characters(raw_chars, max_characters, logger)

    if not parsed_stories and not filtered_chars:
        raise LLMOutputError("短篇结构拆解返回空结果")

    stories_svc, plots_svc = StoriesService(), PlotsService()
    story_id_by_title: dict[str, int] = {}
    saved_story_ids: list[int] = []
    if parsed_stories:
        # Replace stories & storylines idempotently on retry within this transaction
        old_story_ids = list(
            db.exec(select(Story.id).where(Story.novel_id == novel_id)).all()
        )
        if old_story_ids:
            db.exec(delete(StoryPlotLink).where(col(StoryPlotLink.story_id).in_(old_story_ids)))
            db.exec(delete(Story).where(col(Story.id).in_(old_story_ids)))
        db.exec(delete(StoryLine).where(StoryLine.novel_id == novel_id))
        db.flush()

        for payload, valid_nums in parsed_stories:
            story_id = stories_svc.upsert_story(db, novel_id, payload)
            if len(chapters) > 1 or len(parsed_stories) == 1:
                ch_plots = plots_svc.list_by_chapter_ids(db, [ch_id_by_num[n] for n in valid_nums])
                if ch_plots:
                    stories_svc.attach_plots_to_story(
                        db, story_id, [p.id for p in ch_plots if p.id is not None]
                    )
            story_id_by_title[payload["title"]] = story_id
            saved_story_ids.append(story_id)

    storylines_count = 0
    raw_storylines = [s for s in (struct_data.get("storylines") or []) if isinstance(s, dict)]
    if saved_story_ids:
        for item in raw_storylines:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            matched = [
                story_id_by_title[t]
                for t in _to_str_list(item.get("story_titles"))
                if t in story_id_by_title
            ]
            if not matched and len(raw_storylines) == 1:
                matched = list(saved_story_ids)
            sl_id = stories_svc.create_storyline(
                db,
                novel_id,
                {
                    "title": title[:500],
                    "description": str(item.get("description") or "").strip() or None,
                    "main_characters": _to_str_list(item.get("main_characters")),
                    "themes": _to_str_list(item.get("themes"), limit=3),
                },
            )
            if matched:
                stories_svc.attach_stories_to_storyline(db, sl_id, matched)
            storylines_count += 1

    created, updated = 0, 0
    existing_by_norm = {normalize_alias(c.name): c for c in CharactersService().list_by_novel(db, novel_id)}
    for item in filtered_chars:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        aliases = [a for a in _to_str_list(item.get("aliases")) if a != name]
        raw_arch = str(item.get("archetype") or "supporting").strip().lower()
        archetype = raw_arch if raw_arch in _VALID_ARCHETYPES else "supporting"
        desc = str(item.get("description") or "").strip() or None
        norm = normalize_alias(name)
        existing = existing_by_norm.get(norm)
        if existing is not None:
            try:
                old_a = json.loads(existing.aliases) if existing.aliases else []
            except (json.JSONDecodeError, TypeError):
                old_a = []
            merged = merge_aliases(old_a if isinstance(old_a, list) else [], aliases)
            existing.aliases = json.dumps(merged, ensure_ascii=False) if merged else None
            if desc:
                existing.description = desc
            existing.archetype = archetype
            db.add(existing)
            updated += 1
        else:
            new_char = Character(
                novel_id=novel_id,
                name=name[:200],
                aliases=json.dumps(aliases, ensure_ascii=False) if aliases else None,
                description=desc,
                archetype=archetype,
                first_appearance_chapter_id=ch_id_by_num.get(
                    _to_int(item.get("first_appearance_chapter")), first_ch_id
                ),
            )
            db.add(new_char)
            existing_by_norm[norm] = new_char
            created += 1
    db.flush()

    gf_svc = GoldenFingerService()
    for gf in struct_data.get("golden_fingers") or []:
        if isinstance(gf, dict) and str(gf.get("name") or "").strip():
            gf_svc.upsert(
                db,
                novel_id,
                {
                    "name": str(gf["name"]).strip()[:200],
                    "type": str(gf.get("type") or "other").strip()[:50],
                    "description": str(gf.get("description") or "").strip() or None,
                    "first_appearance_chapter_id": first_ch_id,
                },
            )
    clean_wv = _clean_world_view(struct_data.get("world_view"))
    if clean_wv is not None:
        WorldViewService().upsert(db, novel_id, clean_wv)

    return len(saved_story_ids), storylines_count, created, updated


@flow(name="short_novel_analysis_flow", retries=0, persist_result=False)
def short_novel_analysis_flow(
    novel_id: int,
    chapter_ids: list[int],
    job_id: int | None = None,
    detected_genre: str | None = None,
) -> dict[str, Any]:
    """Run lossless 2-call full-text analysis for a short story and persist all entities."""
    logger = get_run_logger()
    flow_start = time.perf_counter()
    monitor = create_performance_monitor("short_novel_analysis_flow")
    checkpoint = create_checkpoint_manager(novel_id, job_id=job_id)

    from services.material.chapters_service import ChaptersService
    from services.material.ingestion_jobs_service import executing_trial_job
    from services.material.novels_service import NovelsService

    with get_db_session() as db:
        novel = NovelsService().get_by_id(db, novel_id)
        if not novel:
            raise ValueError(f"小说 {novel_id} 不存在")
        novel_title = novel.title
        trial_job = executing_trial_job(db, novel_id) is not None
        chapters = [
            {
                "id": ch.id,
                "chapter_number": ch.chapter_number,
                "title": ch.title or f"第{ch.chapter_number}节",
                "content": ch.original_content or "",
            }
            for ch in ChaptersService().list_by_novel_ordered(
                db, novel_id, chapter_ids=chapter_ids, include_content=True
            )
        ]

    if not chapters:
        raise ValueError(f"短篇小说 {novel_id} 无可分析章节")

    ch_id_by_num = {c["chapter_number"]: c["id"] for c in chapters}
    chapter_nums = [c["chapter_number"] for c in chapters]
    manuscript_block = _format_manuscript(novel_title, detected_genre, chapters)
    max_chars = TRIAL_MAX_CHARACTER_ENTITIES if trial_job else SHORT_MAX_CHARACTER_ENTITIES

    with monitor.measure("short_novel_core"):
        core_data = analyze_short_novel_core_task(
            novel_id=novel_id, manuscript_block=manuscript_block, chapter_numbers=chapter_nums
        )
    with get_db_session() as db:
        synopsis_ok, summaries_count, plots_count = _persist_core(
            db, novel_id, chapters, ch_id_by_num, core_data
        )

    with monitor.measure("short_novel_structure"):
        struct_data = analyze_short_novel_structure_task(
            novel_id=novel_id,
            manuscript_block=manuscript_block,
            chapter_numbers=chapter_nums,
            max_characters=max_chars,
        )
    with get_db_session() as db:
        stories_count, storylines_count, created, updated = _persist_structure(
            db, novel_id, chapters, ch_id_by_num, struct_data, max_chars, logger
        )

    elapsed = int((time.perf_counter() - flow_start) * 1000)
    sorted_ids = sorted(chapter_ids)
    stage1_result = {
        "novel_id": novel_id,
        "summaries_count": summaries_count,
        "plots_count": plots_count,
        "mentions_extracted": True,
        "failed_chapters": [],
        "failed_mention_chapters": [],
        "chapter_failures": [],
        "failed_count": 0,
        "processed_chapters": len(chapter_ids),
        "completed_chapter_ids": sorted_ids,
        "failed_chapter_ids": [],
        "completed_plot_chapter_ids": sorted_ids,
        "failed_plot_chapter_ids": [],
        "completed_mention_chapter_ids": sorted_ids,
        "failed_mention_chapter_ids": [],
        "meta_extraction": {
            "executed": True, "succeeded": True, "error": None,
            "error_code": None, "retry_available": False,
        },
        "status": "completed",
        "elapsed_ms": elapsed,
        "short_direct": True,
    }
    story_result = {
        "novel_id": novel_id,
        "synopsis_generated": synopsis_ok,
        "stories_count": stories_count,
        "orphan_handled": 0,
        "storylines_count": storylines_count,
        "failed_stories": [],
        "story_failure_reasons": {},
        "status": "completed",
        "elapsed_ms": elapsed,
        "executed_capabilities": ["synopsis", "stories", "storylines"],
        "_executed": True,
    }
    character_entity_result = {
        "novel_id": novel_id,
        "total_characters": created + updated,
        "selected_characters": created + updated,
        "created_count": created,
        "updated_count": updated,
        "skipped_count": 0,
        "failed_count": 0,
        "failed_characters": [],
        "character_failure_reasons": {},
        "total_count": created + updated,
        "status": "completed",
        "elapsed_ms": elapsed,
        "executed_capabilities": ["characters"],
        "_executed": True,
    }
    relationship_result = {
        "novel_id": novel_id,
        "relationships_count": 0,
        "status": "skipped",
        "elapsed_ms": 0,
        "executed_capabilities": [],
        "_executed": False,
    }
    checkpoint.mark_stage_completed("stage1", stage1_result)
    checkpoint.mark_stage_completed("stage2a", story_result)
    checkpoint.mark_stage_completed("stage2c", character_entity_result)
    monitor.print_summary()
    return {
        "stage1_result": stage1_result,
        "story_result": story_result,
        "character_entity_result": character_entity_result,
        "relationship_result": relationship_result,
    }


__all__ = [
    "SHORT_DIRECT_ENABLED_STAGES",
    "SHORT_MAX_CHARACTER_ENTITIES",
    "short_novel_analysis_flow",
]
