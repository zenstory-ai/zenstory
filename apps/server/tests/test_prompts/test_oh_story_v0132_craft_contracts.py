"""Regression contracts for Layer A anti-telegraph & oh-story-claudecode v0.13.2 craft upgrade.

Covers symmetric ZH and EN prompt tracks across:
- agent/prompts/base.py (DIALOGUE_GUIDELINES[_EN], update_project preference hygiene)
- agent/prompts/__init__.py (_WEB_FICTION_VOICE, _SERIAL_CRAFT_VOICE_EN, GENRE_NORMS[_EN]["short"])
- agent/loop/prompts.py (LOOP_WORKING_RULES[_EN])
- agent/loop/engine.py (_BODY_SAVED_SELF_CHECK[_EN])
- agent/loop/ui_actions.py (DEFAULT_NATURAL_POLISH_METHOD_ZH / _EN)
"""

import pytest

from agent.context.assembler import PREVIOUS_CHAPTER_NOTE
from agent.core.author_facing_text import text_contains_cjk
from agent.loop import engine
from agent.loop.prompts import LOOP_WORKING_RULES, LOOP_WORKING_RULES_EN
from agent.loop.ui_actions import DEFAULT_NATURAL_POLISH_METHOD_EN, DEFAULT_NATURAL_POLISH_METHOD_ZH
from agent.prompts import (
    _SERIAL_CRAFT_VOICE_EN,
    _WEB_FICTION_VOICE,
    GENRE_NORMS,
    GENRE_NORMS_EN,
)
from agent.prompts.base import (
    DIALOGUE_GUIDELINES,
    DIALOGUE_GUIDELINES_EN,
    LOOP_TOOL_USAGE_PROTOCOL,
    LOOP_TOOL_USAGE_PROTOCOL_EN,
)

pytestmark = pytest.mark.unit


def test_dialogue_guidelines_resolve_ping_pong_contradiction_zh_and_en():
    # Old contradiction removed
    assert "避免整页连串无动作的台词乒乓" not in DIALOGUE_GUIDELINES
    assert "disembodied talking heads" not in DIALOGUE_GUIDELINES_EN

    # ZH: bare 3-6 turn dialogue, Q&A reveals, deadpan tic ban, preference hygiene
    assert "3–6 轮不加旁白的短对话" in DIALOGUE_GUIDELINES
    assert "50 字以上宣讲式长台词" in DIALOGUE_GUIDELINES
    assert "没抬头/声音不高/半拍/指节" in DIALOGUE_GUIDELINES
    assert "区分单次要求与长期习惯" in LOOP_TOOL_USAGE_PROTOCOL
    assert "替换旧规还是仅本次破例" in LOOP_TOOL_USAGE_PROTOCOL

    # EN: symmetric parity & zero CJK
    assert "3–6 turns of bare, punchy dialogue" in DIALOGUE_GUIDELINES_EN
    assert "Q&A thrusts" in DIALOGUE_GUIDELINES_EN
    assert "didn't look up" in DIALOGUE_GUIDELINES_EN
    assert "distinguish one-off requests from lasting habits" in LOOP_TOOL_USAGE_PROTOCOL_EN
    assert "replaces the old rule or overrides it once" in LOOP_TOOL_USAGE_PROTOCOL_EN
    assert not text_contains_cjk(DIALOGUE_GUIDELINES_EN)
    assert not text_contains_cjk(LOOP_TOOL_USAGE_PROTOCOL_EN)


def test_web_fiction_and_serial_craft_voice_anti_telegraph_and_craft_rules():
    # Old #1 telegraph trigger ban is removed in both ZH & EN
    assert "连刷「因为/毕竟/所以」解释句" not in _WEB_FICTION_VOICE
    assert 'chain "because / after all / so"' not in _SERIAL_CRAFT_VOICE_EN

    # ZH positive connectives + interiority + 4-beat + warmth/numbers + punctuation + anti-greasy + exemplars
    for needle in (
        "作者本轮要求>作品已有文风>项目设定>参考题材写法>默认",
        "内心盘算、利害算账与口语连接（可是/偏偏/干脆/哪知道/省得/结果/反正）",
        "这意味着/由此可见",
        "苗头/异常→初反应/误判→加压阻滞→掀牌与二次反应",
        "活人烟火",
        "每场实数限 1–2 个",
        "叙述默认句号",
        "指节泛白/喉结轻滚/眸色一暗/小女人",
        "护轻笑/低笑",
        "❌",
        "✅",
    ):
        assert needle in _WEB_FICTION_VOICE

    # EN symmetric parity + live-scene exemplar + zero CJK
    for needle in (
        "author's request > established voice > canon > genre craft > defaults",
        "interior calculation and spoken connectives",
        '"this meant", "clearly"',
        "4 beats: anomaly -> reaction/misread -> escalating block -> reveal & second reaction",
        "lived-in warmth/pain",
        "1–2/scene outside business genres",
        "Default narration to periods",
        "keep quiet laughs",
        "❌",
        "✅",
    ):
        assert needle in _SERIAL_CRAFT_VOICE_EN
    assert not text_contains_cjk(_SERIAL_CRAFT_VOICE_EN)


def test_short_story_genre_norms_upgrade_zh_and_en():
    for needle in (
        "不写景垫场",
        "严禁复述或倒带重演已写动作",
        "40–65 字完整段",
        "巧合团灭",
        "判决书",
        "鸡汤升华尾",
    ):
        assert needle in GENRE_NORMS["short"]

    for needle in (
        "no scenery warm-up",
        "never recap or rewind already-played action",
        "40–65 word paragraphs",
        "coincidence wipeout",
        "verdict wrap-up",
        "chicken-soup moral",
    ):
        assert needle in GENRE_NORMS_EN["short"]
    assert not text_contains_cjk(GENRE_NORMS_EN["short"])


def test_loop_working_rules_anti_telegraph_zero_rewind_and_style_anchor():
    # Old telegraph trigger ban removed; exact PREVIOUS_CHAPTER_NOTE string stays absent
    assert "不连刷「因为/毕竟/所以」解释句" not in LOOP_WORKING_RULES
    assert 'chain "because / after all / so"' not in LOOP_WORKING_RULES_EN
    assert PREVIOUS_CHAPTER_NOTE not in LOOP_WORKING_RULES

    for needle in (
        "口语因果连接与内心盘算",
        "这意味着/由此可见",
        "不是A。不是B。是C。",
        "没有X，没有Y，只有Z",
        "声音不大却…",
        "鸡汤升华尾",
        "叙述默认句号",
        "严禁复述或倒带重演前章尾 2–3 句",
        "时间线天数算术",
        "前章仅作情节承接，文风须锚定作者的 writing_style、样文与手改稿",
    ):
        assert needle in LOOP_WORKING_RULES

    for needle in (
        "spoken causal connectives and protagonist interior calculation",
        '"this meant", "clearly"',
        "Not A. Not B. It was C.",
        "no X, no Y, only Z",
        "voice low yet undeniable",
        "chicken-soup morals",
        "Default narration to periods",
        "never recap or replay its final 2–3 lines",
        "timeline day-math",
        "Prior chapters anchor plot continuity only",
    ):
        assert needle in LOOP_WORKING_RULES_EN
    assert not text_contains_cjk(LOOP_WORKING_RULES_EN)


def test_body_saved_self_check_hard_flaw_checklist_zh_and_en():
    assert len(engine._BODY_SAVED_SELF_CHECK) < 260
    for needle in (
        "时间天数算术",
        "前章道具账目衔接",
        "视角在场边界",
        "元词(本章/上章/伏笔/细纲)",
        "整段电报碎句/旁白——刷屏/卸力尾",
        "限单次 edit_file",
    ):
        assert needle in engine._BODY_SAVED_SELF_CHECK

    for needle in (
        "timeline day-math",
        "prior-chapter prop/ledger handoff",
        "POV/in-scene knowledge boundaries",
        "meta-words",
        "whole-passage telegraphic action fragments",
        "narration em-dash spam",
        "wind-down clichés",
    ):
        assert needle in engine._BODY_SAVED_SELF_CHECK_EN
    assert not text_contains_cjk(engine._BODY_SAVED_SELF_CHECK_EN)


def test_natural_polish_fallback_tier1_vs_tier2_discrimination_zh_and_en():
    for needle in (
        "Tier 1 真AI腔（必改）",
        "不是A。是B。",
        "没有X没有Y只有Z",
        "声音不大却…",
        "PPT 名词台词串烧",
        "骨瓷/紫檀/黄铜/玻璃幕墙/咖啡机嗡鸣",
        "指节泛白/喉结滚/眸色一暗",
        "Tier 2 有效网感（保护，勿误杀）",
        "可是/偏偏/哪知道",
        "轻笑/低笑",
        "第一人称吐槽审判",
        "围观反应",
    ):
        assert needle in DEFAULT_NATURAL_POLISH_METHOD_ZH

    for needle in (
        "Tier 1 real AI tone (must rewrite)",
        "Not A. It was B.",
        "no X, no Y, only Z",
        "voice low yet undeniable",
        "PPT-noun dialogue",
        "bone china, rosewood, brass, glass curtain wall, humming coffee machine",
        "white knuckles, bobbing Adam's apple, darkening gaze",
        "Tier 2 legitimate voice (protect — do NOT sanitize away)",
        '"yet", "still", "turns out"',
        "quiet/low laughs",
        "first-person roasts or judgment",
        "crowd reactions",
    ):
        assert needle in DEFAULT_NATURAL_POLISH_METHOD_EN
    assert not text_contains_cjk(DEFAULT_NATURAL_POLISH_METHOD_EN)


def test_draft_recency_anchor_only_applies_to_draft_writes():
    from agent.tools.mcp_tools import _awaiting_body_data

    zh_draft = _awaiting_body_data({"id": "f1", "file_type": "draft"}, "第1章", language="zh")
    assert "拒电报体" in zh_draft["next_step"]
    assert "四拍演透" in zh_draft["next_step"]

    en_draft = _awaiting_body_data({"id": "f2", "file_type": "draft"}, "Chapter 1", language="en")
    assert "Avoid telegraph fragments" in en_draft["next_step"]
    assert "Unfold key scenes in 4 beats" in en_draft["next_step"]

    for non_draft_type in ("outline", "character", "lore", "material", "script"):
        non_draft = _awaiting_body_data({"id": "f3", "file_type": non_draft_type}, "大纲", language="zh")
        assert "拒电报体" not in non_draft["next_step"]
        assert "Avoid telegraph fragments" not in non_draft["next_step"]


def test_natural_polish_turn_section_includes_tier1_recency_floor_for_non_script(monkeypatch):
    from agent.loop import ui_actions

    monkeypatch.setattr(ui_actions, "resolve_official_natural_polish_instructions", lambda _session: None)

    zh_lines = "\n".join(
        ui_actions.build_ui_action_turn_section(
            None,
            ui_action=ui_actions.UI_ACTION_NATURAL_POLISH,
            force_en=False,
            focus_file_id="f-1",
            focus_file_title="第1章",
            focus_file_type="draft",
            has_selected_text=False,
        )
    )
    assert "Tier 1 零残留底线" in zh_lines

    en_lines = "\n".join(
        ui_actions.build_ui_action_turn_section(
            None,
            ui_action=ui_actions.UI_ACTION_NATURAL_POLISH,
            force_en=True,
            focus_file_id="f-2",
            focus_file_title="Chapter 1",
            focus_file_type="draft",
            has_selected_text=False,
        )
    )
    assert "Tier 1 zero-residue floor" in en_lines
    tier1_line = next(line for line in en_lines.splitlines() if "Tier 1 zero-residue floor" in line)
    assert not text_contains_cjk(tier1_line)

    script_lines = "\n".join(
        ui_actions.build_ui_action_turn_section(
            None,
            ui_action=ui_actions.UI_ACTION_NATURAL_POLISH,
            force_en=False,
            focus_file_id="f-3",
            focus_file_title="第1集",
            focus_file_type="script",
            has_selected_text=False,
        )
    )
    assert "Tier 1 零残留底线" not in script_lines
