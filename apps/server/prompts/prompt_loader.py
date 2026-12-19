"""Material-ingestion Jinja2 prompt template loader."""

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, TemplateNotFound


class PromptLoader:
    """Load Jinja2 material-ingestion prompt templates by novel type."""

    TEMPLATE_DIR = Path(__file__).parent / "templates"
    NOVEL_TYPES = ["web_short", "web_long"]

    def __init__(self, novel_type: str = "web_long"):
        if novel_type not in self.NOVEL_TYPES:
            raise ValueError(
                f"不支持的小说类型: {novel_type}\n"
                f"可选类型: {', '.join(self.NOVEL_TYPES)}"
            )

        self.novel_type = novel_type
        self.template_path = self.TEMPLATE_DIR / novel_type
        if not self.template_path.exists():
            raise FileNotFoundError(f"模板目录不存在: {self.template_path}")

        self.env = Environment(
            loader=FileSystemLoader(str(self.TEMPLATE_DIR)),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    def load(self, prompt_type: str, **kwargs: Any) -> str:
        template_name = f"{self.novel_type}/{prompt_type}.j2"
        try:
            template = self.env.get_template(template_name)
        except TemplateNotFound:
            available = self.list_available_prompts()
            raise TemplateNotFound(
                f"模板文件不存在: {template_name}\n"
                f"当前 {self.novel_type} 可用的模板: {', '.join(available)}"
            ) from None
        return template.render(**kwargs)

    def list_available_prompts(self) -> list[str]:
        if not self.template_path.exists():
            return []
        return sorted(f.stem for f in self.template_path.glob("*.j2"))


@lru_cache(maxsize=2)
def _get_cached_loader(novel_type: str) -> PromptLoader:
    return PromptLoader(novel_type)


def get_prompt(prompt_type: str, novel_type: str = "web_long", **kwargs: Any) -> str:
    return _get_cached_loader(novel_type).load(prompt_type, **kwargs)


def _create_compat_function(prompt_type: str) -> Callable[..., str]:
    def compat_func(novel_type: str = "web_long", **kwargs: Any) -> str:
        return get_prompt(prompt_type, novel_type=novel_type, **kwargs)

    compat_func.__name__ = f"create_{prompt_type}_prompt"
    compat_func.__doc__ = f"创建 {prompt_type} Prompt（兼容旧接口）"
    return compat_func


create_character_mention_prompt = _create_compat_function("character_mention")
create_plot_extraction_prompt = _create_compat_function("plot_extraction")
create_chapter_summary_prompt = _create_compat_function("chapter_summary")
create_relationship_extraction_prompt = _create_compat_function("relationship_extraction")
create_meta_extraction_prompt = _create_compat_function("meta_extraction")
create_novel_synopsis_prompt = _create_compat_function("novel_synopsis")
create_cross_chunk_merge_judgment_prompt = _create_compat_function("cross_chunk_merge")
create_intelligent_chunking_prompt = _create_compat_function("intelligent_chunking")
create_orphan_assignment_prompt = _create_compat_function("orphan_plots_assignment")
create_story_framework_identification_prompt = _create_compat_function("story_framework_identification")
create_plot_aggregation_prompt = _create_compat_function("plot_aggregation")
create_storyline_extraction_prompt = _create_compat_function("storyline_extraction")
create_novel_classification_prompt = _create_compat_function("novel_classification")
create_short_novel_core_prompt = _create_compat_function("short_novel_core")
create_short_novel_structure_prompt = _create_compat_function("short_novel_structure")


def create_character_consolidation_prompt(
    character_name: str | None = None,
    chapter_mentions: list | None = None,
    chapter_range: str | None = None,
    novel_type: str = "web_long",
    **kwargs: Any,
) -> str:
    """Return static system prompt when dynamic args are omitted (prefix-cache friendly)."""
    template_kwargs: dict[str, Any] = dict(kwargs)
    if character_name is not None:
        template_kwargs["character_name"] = character_name
    if chapter_mentions is not None:
        template_kwargs["chapter_mentions"] = chapter_mentions
    if chapter_range is not None:
        template_kwargs["chapter_range"] = chapter_range
    return get_prompt("character_consolidation", novel_type=novel_type, **template_kwargs)


def format_character_consolidation_user_message(
    character_name: str,
    chapter_mentions: list[dict[str, Any]],
    chapter_range: str,
) -> str:
    mention_lines = [
        f"- 第{mention.get('chapter_number', '')}章({mention.get('chapter_importance', 'minor')}): "
        f"{mention.get('chapter_description', '')}"
        for mention in chapter_mentions
    ]
    mentions_block = "\n".join(mention_lines)
    return (
        f"# 输入信息\n"
        f"**角色名**: {character_name}\n"
        f"**出现章节**: {chapter_range}\n\n"
        f"**各章节的局部描述**:\n"
        f"{mentions_block}\n\n"
        f"请根据上述信息生成完整的角色描述。"
    )


def format_cross_chunk_merge_user_message(
    story1_title: str,
    story1_range: str,
    story1_objective: str,
    story1_conflict: str,
    story1_synopsis: str,
    story2_title: str,
    story2_range: str,
    story2_objective: str,
    story2_conflict: str,
    story2_synopsis: str,
    novel_type: str = "web_long",
    **kwargs: Any,
) -> str:
    return get_prompt(
        "cross_chunk_merge_user",
        novel_type=novel_type,
        story1_title=story1_title,
        story1_range=story1_range,
        story1_objective=story1_objective,
        story1_conflict=story1_conflict,
        story1_synopsis=story1_synopsis,
        story2_title=story2_title,
        story2_range=story2_range,
        story2_objective=story2_objective,
        story2_conflict=story2_conflict,
        story2_synopsis=story2_synopsis,
        **kwargs,
    )


__all__ = [
    "PromptLoader",
    "get_prompt",
    "create_character_mention_prompt",
    "create_character_consolidation_prompt",
    "create_plot_extraction_prompt",
    "create_chapter_summary_prompt",
    "create_relationship_extraction_prompt",
    "create_meta_extraction_prompt",
    "create_novel_synopsis_prompt",
    "create_cross_chunk_merge_judgment_prompt",
    "create_intelligent_chunking_prompt",
    "create_orphan_assignment_prompt",
    "create_story_framework_identification_prompt",
    "create_plot_aggregation_prompt",
    "create_storyline_extraction_prompt",
    "create_novel_classification_prompt",
    "create_short_novel_core_prompt",
    "create_short_novel_structure_prompt",
    "format_character_consolidation_user_message",
    "format_cross_chunk_merge_user_message",
]
