"""LLM-based novel format and genre classification (web_short vs web_long).

Reads title, structural metadata (included & source counts, title samples) and
opening/closing excerpts to classify commercial short stories vs serialized long
novels without relying on a brittle word-count cutoff.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func
from sqlmodel import select

from config.material_settings import TRIAL_OUTPUT_TOKENS
from flows.database_session import get_db_session
from flows.utils import api_task, call_material_llm, get_material_llm_client
from flows.utils.helpers.exceptions import LLMOutputError
from models.material_models import Chapter
from prompts import create_novel_classification_prompt

VALID_NOVEL_TYPES = frozenset({"web_short", "web_long"})
OPENING_EXCERPT_CHARS = 3_000
CLOSING_EXCERPT_CHARS = 1_500
SHORT_DIRECT_MAX_CHARACTERS = 50_000


def _parse_source_meta(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _build_excerpts(chapters: list[dict[str, Any]]) -> tuple[str, str]:
    opening_parts: list[str] = []
    opening_len = 0
    for ch in chapters:
        content = (ch.get("content") or "").strip()
        if not content:
            continue
        remaining = OPENING_EXCERPT_CHARS - opening_len
        if remaining <= 0:
            break
        snippet = content[:remaining]
        opening_parts.append(f"【第{ch['chapter_number']}章 {ch['title']}】\n{snippet}")
        opening_len += len(snippet)

    opening = "\n\n".join(opening_parts)
    total_chars = sum(len(ch.get("content") or "") for ch in chapters)
    if total_chars <= OPENING_EXCERPT_CHARS + 500:
        return opening, ""

    closing_parts: list[str] = []
    closing_len = 0
    for ch in reversed(chapters):
        content = (ch.get("content") or "").strip()
        if not content:
            continue
        remaining = CLOSING_EXCERPT_CHARS - closing_len
        if remaining <= 0:
            break
        snippet = content[-remaining:]
        closing_parts.insert(0, f"【第{ch['chapter_number']}章 {ch['title']}（尾部片段）】\n{snippet}")
        closing_len += len(snippet)

    return opening, "\n\n".join(closing_parts)


def should_use_short_direct_pipeline(novel_type: str, included_chars: int) -> bool:
    """True when the classified short story fits safely inside the lossless direct pipeline."""
    return novel_type == "web_short" and 0 < included_chars <= SHORT_DIRECT_MAX_CHARACTERS


@api_task(name="classify_novel_format", retries=2)
def classify_novel_format_task(
    novel_id: int,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Classify a novel as ``web_short`` or ``web_long`` via LLM and persist to source_meta.

    Transient LLM errors propagate so Prefect can retry; ``StageExecutor`` handles
    exhausted non-fatal failures in-memory without poisoning ``Novel.source_meta``.
    """
    from services.material.chapters_service import ChaptersService
    from services.material.novels_service import NovelsService

    with get_db_session() as db:
        novel = NovelsService().get_by_id(db, novel_id)
        if not novel:
            raise ValueError(f"小说 {novel_id} 不存在")
        meta = _parse_source_meta(novel.source_meta)

        if not force and meta.get("novel_type") in VALID_NOVEL_TYPES:
            included_chars = int(
                db.exec(
                    select(func.coalesce(func.sum(func.length(Chapter.original_content)), 0)).where(
                        Chapter.novel_id == novel_id
                    )
                ).one()
                or 0
            )
            return {
                "novel_id": novel_id,
                "novel_type": meta["novel_type"],
                "genre": meta.get("detected_genre"),
                "confidence": meta.get("classification_confidence") or "high",
                "reason": meta.get("classification_reason") or "",
                "included_chars": included_chars,
                "cached": True,
            }

        chapters_orm = ChaptersService().list_by_novel_ordered(db, novel_id, include_content=True)
        chapters = [
            {
                "chapter_number": ch.chapter_number,
                "title": ch.title or f"第{ch.chapter_number}章",
                "content": ch.original_content or "",
            }
            for ch in chapters_orm
        ]
        novel_title = novel.title
        included_chars = sum(len(ch["content"]) for ch in chapters)

    if not chapters:
        return {
            "novel_id": novel_id,
            "novel_type": "web_long",
            "genre": None,
            "confidence": "low",
            "reason": "no_chapters",
            "included_chars": 0,
            "cached": False,
        }

    opening, closing = _build_excerpts(chapters)
    title_samples = [f"{ch['chapter_number']}. {ch['title']}" for ch in chapters[:10]]
    if len(chapters) > 10:
        title_samples.append("...")
        title_samples.extend(f"{ch['chapter_number']}. {ch['title']}" for ch in chapters[-3:])

    source_chapter_count = meta.get("source_chapter_count")
    source_char_count = meta.get("source_char_count")
    trial_limit = meta.get("trial_chapter_limit")
    # Neither upload-time count includes untitled front matter; the stored entries do.
    kept_chapter_count = meta.get("chapter_count") or len(chapters)
    meta_lines = [
        f"书名：{novel_title}",
        f"本次纳入分析：{len(chapters)} 章/节，共 {included_chars} 字",
    ]
    if source_chapter_count and source_chapter_count > kept_chapter_count:
        meta_lines.append(
            f"原书全本规模：共 {source_chapter_count} 章"
            + (f"，约 {source_char_count} 字" if source_char_count else "")
            + (f"（当前为免费试拆，仅截留前 {trial_limit} 章）" if trial_limit else "")
        )
    elif source_char_count and source_char_count > included_chars:
        meta_lines.append(f"原书全本字数：约 {source_char_count} 字")
    meta_lines.append("章节/分节标题样本：" + " | ".join(title_samples))

    user_message = (
        "\n".join(meta_lines)
        + f"\n\n【开篇片段】\n{opening}"
        + (f"\n\n【结尾片段】\n{closing}" if closing else "")
        + "\n\n请判断该作品是短篇（web_short）还是长篇（web_long），并输出严格 JSON。"
    )

    response = call_material_llm(
        messages=[{"role": "user", "content": user_message}],
        system_prompt=create_novel_classification_prompt(),
        usage_novel_id=novel_id,
        trial_output_tokens=min(TRIAL_OUTPUT_TOKENS, 512),
        reasoning_effort="low",
    )
    parsed = get_material_llm_client().extract_json_from_response(response)
    if not isinstance(parsed, dict):
        raise LLMOutputError("体裁识别返回非 JSON 对象")
    raw_type = str(parsed.get("novel_type") or "").strip().lower()
    if raw_type not in VALID_NOVEL_TYPES:
        raise LLMOutputError("体裁识别缺少有效的 novel_type 字段")

    novel_type = raw_type
    raw_genre = str(parsed.get("genre") or "").strip()
    detected_genre = raw_genre[:64] if raw_genre else None
    raw_conf = str(parsed.get("confidence") or "").strip().lower()
    confidence = raw_conf if raw_conf in {"high", "medium", "low"} else "medium"
    reason = str(parsed.get("reason") or "").strip()[:240]

    with get_db_session() as db:
        novel = NovelsService().get_by_id(db, novel_id)
        if novel:
            updated_meta = _parse_source_meta(novel.source_meta)
            updated_meta["novel_type"] = novel_type
            if detected_genre:
                updated_meta["detected_genre"] = detected_genre
            updated_meta["classification_confidence"] = confidence
            if reason:
                updated_meta["classification_reason"] = reason
            novel.source_meta = json.dumps(updated_meta, ensure_ascii=False)
            db.add(novel)

    return {
        "novel_id": novel_id,
        "novel_type": novel_type,
        "genre": detected_genre,
        "confidence": confidence,
        "reason": reason,
        "included_chars": included_chars,
        "cached": False,
    }


__all__ = [
    "SHORT_DIRECT_MAX_CHARACTERS",
    "VALID_NOVEL_TYPES",
    "classify_novel_format_task",
    "should_use_short_direct_pipeline",
]
