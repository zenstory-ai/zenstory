"""Static prompt budget locks: craft edits replace weak wording instead of growing the cached prefix.

Ceilings are the pre-v2 (2026-11-29) baseline lengths plus 5%. Raising one is a deliberate
decision: trim elsewhere first, and record the reason in the owning decision note.
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

from agent.loop.prompts import (
    COMPACT_PROMPT,
    COMPACT_PROMPT_EN,
    LOOP_WORKING_RULES,
    LOOP_WORKING_RULES_EN,
)
from agent.loop.ui_actions import DEFAULT_NATURAL_POLISH_METHOD_EN, DEFAULT_NATURAL_POLISH_METHOD_ZH
from agent.prompts import _SERIAL_CRAFT_VOICE_EN, _WEB_FICTION_VOICE, GENRE_NORMS, GENRE_NORMS_EN
from agent.tools.registry import LOOP_TOOL_NAMES, get_exposed_tools

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"

# name -> (text, ceiling in characters)
PROMPT_BUDGETS: dict[str, tuple[str, int]] = {
    "_WEB_FICTION_VOICE": (_WEB_FICTION_VOICE, 1092),
    "_SERIAL_CRAFT_VOICE_EN": (_SERIAL_CRAFT_VOICE_EN, 1618),
    "GENRE_NORMS.novel": (GENRE_NORMS["novel"], 1273),
    "GENRE_NORMS.short": (GENRE_NORMS["short"], 1400),
    "GENRE_NORMS.screenplay": (GENRE_NORMS["screenplay"], 1819),
    "GENRE_NORMS_EN.novel": (GENRE_NORMS_EN["novel"], 2077),
    "GENRE_NORMS_EN.short": (GENRE_NORMS_EN["short"], 2359),
    "GENRE_NORMS_EN.screenplay": (GENRE_NORMS_EN["screenplay"], 3528),
    "LOOP_WORKING_RULES": (LOOP_WORKING_RULES, 4204),
    "LOOP_WORKING_RULES_EN": (LOOP_WORKING_RULES_EN, 10151),
    "COMPACT_PROMPT": (COMPACT_PROMPT, 910),
    "COMPACT_PROMPT_EN": (COMPACT_PROMPT_EN, 2846),
    "DEFAULT_NATURAL_POLISH_METHOD_ZH": (DEFAULT_NATURAL_POLISH_METHOD_ZH, 890),
    "DEFAULT_NATURAL_POLISH_METHOD_EN": (DEFAULT_NATURAL_POLISH_METHOD_EN, 2550),
}

STALE_TOOL_NAMES = ("query_files", "request_clarification", "update_file", "get_project_overview")

# sha256(json.dumps(get_exposed_tools(), sort_keys=True, ensure_ascii=False)): the tool list actually sent
# and prefix-cached each request. A deliberate change detector: prompt-only batches must not move it;
# a tool batch updates it on purpose.
EXPOSED_TOOLS_SHA256 = "d66efe72ed654f6f21cbc223cede91ded7acde97ab9fcd216c4d3204fc69e7c8"


@pytest.mark.parametrize("name", list(PROMPT_BUDGETS))
def test_static_prompt_section_stays_within_budget(name):
    text, ceiling = PROMPT_BUDGETS[name]
    assert len(text) <= ceiling, f"{name} grew to {len(text)} chars (ceiling {ceiling}); trim instead of appending"


def _prompt_sources() -> list[Path]:
    return sorted((AGENT_DIR / "prompts").glob("*.py")) + [
        AGENT_DIR / "loop" / "prompts.py",
        AGENT_DIR / "loop" / "ui_actions.py",
    ]


@pytest.mark.parametrize("tool_name", STALE_TOOL_NAMES)
def test_prompts_do_not_mention_removed_tools(tool_name):
    pattern = re.compile(rf"\b{tool_name}\b")
    hits = [str(path.relative_to(AGENT_DIR)) for path in _prompt_sources() if pattern.search(path.read_text())]
    assert hits == []


def test_exposed_tools_unchanged():
    exposed = get_exposed_tools()
    digest = hashlib.sha256(json.dumps(exposed, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert [tool["name"] for tool in exposed] == LOOP_TOOL_NAMES
    assert len(exposed) == 11
    assert digest == EXPOSED_TOOLS_SHA256

