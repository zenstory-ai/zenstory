from __future__ import annotations

import hashlib

import pytest
from jinja2 import TemplateNotFound

from prompts.prompt_loader import (
    PromptLoader,
    _get_cached_loader,
    create_character_mention_prompt,
    get_prompt,
)


@pytest.mark.parametrize("novel_type", ["invalid", "published"])
def test_prompt_loader_rejects_unknown_novel_type(novel_type: str):
    with pytest.raises(ValueError) as excinfo:
        PromptLoader(novel_type)

    assert "不支持的小说类型" in str(excinfo.value)


def test_prompt_loader_lists_available_prompts_for_web_long():
    loader = PromptLoader("web_long")

    available = loader.list_available_prompts()

    assert "character_mention" in available
    assert "chapter_summary" in available
    assert "plot_extraction" in available


def test_prompt_loader_missing_template_reports_available_choices():
    loader = PromptLoader("web_long")

    with pytest.raises(TemplateNotFound) as excinfo:
        loader.load("missing_template")

    message = str(excinfo.value)
    assert "missing_template" in message
    assert "character_mention" in message


def test_cached_loader_is_reused_and_get_prompt_renders_template():
    _get_cached_loader.cache_clear()

    first = _get_cached_loader("web_long")
    second = _get_cached_loader("web_long")
    rendered = get_prompt("plot_extraction", word_count=1200)

    assert first is second
    assert "10-15个" in rendered
    assert "1200" in rendered


def test_compatibility_function_matches_get_prompt_output():
    compat_prompt = create_character_mention_prompt(novel_type="web_short")
    direct_prompt = get_prompt("character_mention", novel_type="web_short")

    assert compat_prompt == direct_prompt
    assert "chapter_importance" in compat_prompt


_RENDERED_TEMPLATE_PARITY_SHA256: dict[str, str] = {
    "web_long/chapter_summary": "4eb62c33aeec36a64e6943b092838fd87b8a8d9c179d4bd5d9e1bc8f053ae12c",
    "web_long/character_consolidation": "6d77ac7a8f26206b256b6e50491a48baebe98465aa435d69498154fb4da366d8",
    "web_long/character_mention": "ddb087a1d0285197c0dd6a0dc6f5bfba4329ea6d20f8065bef5507c0d4021f07",
    "web_long/cross_chunk_merge": "f81dc465886ac1c4a9e7191d6a4e8f360cdb19ce0efb1907ae2cbcc785a77820",
    "web_long/cross_chunk_merge_user": "bdafea3f4b9b4529d9dd3b15af67b7200de55703c33939d62471debab33f4361",
    "web_long/intelligent_chunking": "04b3c52e71552cd3c5d0f1a35f4447f77844dab74d7c2d1adb3c7c0d431b2ba3",
    "web_long/meta_extraction": "0a56169cee4fbb37693181371fd92dcccc5a64a1ae16eaa43434ec0a66dffc1d",
    "web_long/novel_classification": "a0ea39f0fc90f420a4ee05ae3c28c1fb699845f273892b0b184a8e3d9744d14b",
    "web_long/novel_synopsis": "9c9af24f40acd8b571719aba16ee83f8eb4ed43cbb66a26c0cfa81d63549b607",
    "web_long/orphan_plots_assignment": "a82b8bbc01a46672802d4a1805efc4ef9405a73251fdf6496503f0ed67c79f03",
    "web_long/plot_aggregation": "5c64dc74075404634cd42bbfccbb7d486bea0a7b82f8ece95c69ea0b80b2e112",
    "web_long/plot_extraction": "26a1ce05f23a32a2dde15b4807091662cd66955e56407338d82177f286bece02",
    "web_long/relationship_extraction": "2485d76fc5ccaf3eb33da3a1bebb217b227ea938aa7b06b386ed06862128acba",
    "web_long/short_novel_core": "1f0779e47a46121ca81723739d3dbe15c3a184269e9cdce0d1f0a7c194363fbd",
    "web_long/short_novel_structure": "3e4210440079edbdd59900144199f148b1686ebdb809fe5225e11e5be44e5146",
    "web_long/story_framework_identification": "bddec9486fde9d055d7381fc2f5eeaf6c897aa22b879a3edca5238453e589ff7",
    "web_long/storyline_extraction": "93033a3d551d54c32f8541756d32dfd38a464fc39e7476860332f721c73cb10b",
    "web_short/chapter_summary": "2d1d82a86d599f4e6982b981d35c332fe1715c6d4e3d58e7d44777514f4c9309",
    "web_short/character_consolidation": "86a7e56a242a6ecf569847f1513367d4f6701d74d844a4cc03c83b523e72a17a",
    "web_short/character_mention": "3e5bd274145dc883f741f1cf8231dc36a39b006de3f9c6f3e5f4f5b40828e768",
    "web_short/cross_chunk_merge": "96a54063521da1ed48e4c10f526d480e209ff3bab9b8da15806fb7aeaab15b02",
    "web_short/cross_chunk_merge_user": "bdafea3f4b9b4529d9dd3b15af67b7200de55703c33939d62471debab33f4361",
    "web_short/intelligent_chunking": "b1115a0978590d67e30517aac197a3fd8602c9445f4522289c6068d4e2c95513",
    "web_short/meta_extraction": "8fd0d4c77b9144b58d810bb669f6c6c78d370732d4667fb5e1a53fbe2ac9c0ee",
    "web_short/novel_classification": "a0ea39f0fc90f420a4ee05ae3c28c1fb699845f273892b0b184a8e3d9744d14b",
    "web_short/novel_synopsis": "41242c1670f15c9b4c309dbe37d7b0352a31e0c3e56352dd72eef807ed5f44ed",
    "web_short/orphan_plots_assignment": "0d95fceb17a9caba29b049a1c64d3f43e1a2a2bbc388a5097435f09d0ba6b619",
    "web_short/plot_aggregation": "3de8849ddc17e06672343ac2eaa556729fbc3a520562279834e438b6a1fc4541",
    "web_short/plot_extraction": "6f14e88eccc2d8cd2efdafa5607a20f3afbacdf532875e04f35a9d2b0028da2c",
    "web_short/relationship_extraction": "df86bb88f5f8677d0ea81b84ea559a95dbd87166b02f8c1edcbd929de1e45ed7",
    "web_short/short_novel_core": "1f0779e47a46121ca81723739d3dbe15c3a184269e9cdce0d1f0a7c194363fbd",
    "web_short/short_novel_structure": "3e4210440079edbdd59900144199f148b1686ebdb809fe5225e11e5be44e5146",
    "web_short/story_framework_identification": "55fd9b8ba203ca15c97e1ec8d5492166651eba6e23d76de7ca55a971c4a369e7",
    "web_short/storyline_extraction": "62d02b848311dff11d36021984e87e1a14a68e2d5bcee177b31e6cebff5f619f",
}

_MERGE_USER_KWARGS = {
    "story1_title": "S1",
    "story1_range": "1-5",
    "story1_objective": "O1",
    "story1_conflict": "C1",
    "story1_synopsis": "A" * 500,
    "story2_title": "S2",
    "story2_range": "6-10",
    "story2_objective": "O2",
    "story2_conflict": "C2",
    "story2_synopsis": "B" * 500,
}


@pytest.mark.parametrize("novel_type", ["web_long", "web_short"])
def test_all_material_templates_match_baseline_rendered_hashes(novel_type: str):
    loader = PromptLoader(novel_type)
    available = loader.list_available_prompts()
    assert len(available) == 17
    for name in available:
        kwargs = _MERGE_USER_KWARGS if name == "cross_chunk_merge_user" else {}
        rendered = get_prompt(name, novel_type=novel_type, **kwargs)
        digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
        assert digest == _RENDERED_TEMPLATE_PARITY_SHA256[f"{novel_type}/{name}"], name
