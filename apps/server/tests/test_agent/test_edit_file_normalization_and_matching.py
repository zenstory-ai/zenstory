"""Regression tests for edit_file argument normalization, >=200-char matching,
and multi-paragraph / large-file suggestion recovery.

Each test reproduces a failure class observed in 24h production traffic:
1. Top-level ``text``/``new`` sibling to a unique incomplete item in ``edits`` (1-item & N-item).
2. Misplaced top-level ``item`` / ambiguous multi-incomplete ``edits`` rejected with clear Chinese hint.
3. Orphan MiniMax XML-bridge ``{"$text": "..."}`` sibling element inside ``edits`` rejected cleanly
   (never silently folded as duplicate insert text).
4. ``SequenceMatcher(..., autojunk=False)`` in ``_full_approximate_scan``, ``_seeded_approximate_scan``,
   and ``_block_similarity`` so >=200-char Latin/multilingual passages no longer collapse below 0.75.
5. ``suggest_similar_lines`` recovery for multi-paragraph patterns, short anchors inside long
   paragraphs, Traditional<->Simplified Chinese drift, and ``[Pxx · start_char=N]`` locations
   on large (>10k) files — without breaking the BUG-21 short-heading guard.
"""

from __future__ import annotations

import pytest

from agent.tools.file_ops.edit import (
    EDIT_ERROR_ANCHOR_NOT_FOUND,
    EDIT_ERROR_INVALID_EDIT,
    EditFileError,
    FileEditor,
)
from agent.tools.file_ops.text_matching import (
    find_approximate_match,
    suggest_similar_lines,
)
from agent.tools.tool_inputs import EditFileInput, validate_tool_input


@pytest.mark.unit
def test_top_level_text_folds_into_unique_incomplete_insert_in_single_and_batch_edits():
    # Single-item edits missing text, with top-level text
    parsed_single, err_single = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "insert_after", "anchor": "第三章结尾。"}],
            "text": "\n\n　　新补的一段正文。",
        },
        tool_name="edit_file",
    )
    assert err_single is None and parsed_single is not None
    assert parsed_single.edits == [
        {"op": "insert_after", "anchor": "第三章结尾。", "text": "\n\n　　新补的一段正文。"}
    ]

    # 4-item batch where only edits[3] is missing text and top-level has text
    parsed_batch, err_batch = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [
                {"op": "replace", "old": "甲", "new": "乙"},
                {"op": "replace", "old": "丙", "new": "丁"},
                {"op": "insert_after", "anchor": "已有段落", "text": "已有新增"},
                {"op": "insert_after", "anchor": "目标锚点"},
            ],
            "text": "\n\n　　补写内容。",
        },
        tool_name="edit_file",
    )
    assert err_batch is None and parsed_batch is not None
    assert parsed_batch.edits[3]["text"] == "\n\n　　补写内容。"
    assert parsed_batch.edits[2]["text"] == "已有新增"


@pytest.mark.unit
def test_top_level_new_folds_into_unique_incomplete_replace_or_insert():
    # Unique replace missing new
    parsed_rep, err_rep = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "旧句子"}],
            "new": "新句子",
        },
        tool_name="edit_file",
    )
    assert err_rep is None and parsed_rep is not None
    assert parsed_rep.edits == [{"op": "replace", "old": "旧句子", "new": "新句子"}]

    # Unique insert_after missing text, with top-level new (and no incomplete replace)
    parsed_ins, err_ins = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "insert_after", "anchor": "锚点段落"}],
            "new": "\n\n　　插入新段。",
        },
        tool_name="edit_file",
    )
    assert err_ins is None and parsed_ins is not None
    assert parsed_ins.edits == [
        {"op": "insert_after", "anchor": "锚点段落", "text": "\n\n　　插入新段。"}
    ]


@pytest.mark.unit
def test_misplaced_top_level_item_or_ambiguous_multi_incomplete_returns_clear_error():
    # Top-level item + new + text alongside incomplete edits[0] (MiniMax XML-bridge bleed)
    parsed_item, err_item = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "insert_after", "anchor": "第一锚点"}],
            "item": {"op": "insert_after", "anchor": "第二锚点"},
            "new": "片段A",
            "text": "片段B",
        },
        tool_name="edit_file",
    )
    assert parsed_item is None and err_item is not None
    assert "edits" in err_item["error"] and "外层" in err_item["error"]

    # Two incomplete insert_after items + top-level text -> ambiguous, must NOT guess
    parsed_ambig, err_ambig = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [
                {"op": "insert_after", "anchor": "第一锚点"},
                {"op": "insert_after", "anchor": "第二锚点"},
            ],
            "text": "该插到哪一条？",
        },
        tool_name="edit_file",
    )
    assert parsed_ambig is None and err_ambig is not None
    assert "edits" in err_ambig["error"] and "外层" in err_ambig["error"]

    # Complete edits with stray extra top-level text stays accepted (no false rejection)
    parsed_ok, err_ok = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "insert_after", "anchor": "第一锚点", "text": "完整正文"}],
            "text": "冗余字段",
        },
        tool_name="edit_file",
    )
    assert err_ok is None and parsed_ok is not None
    assert parsed_ok.edits[0]["text"] == "完整正文"


@pytest.mark.unit
def test_orphan_dollar_text_item_reports_clear_invalid_edit_and_never_duplicates_anchor():
    editor = FileEditor(session=None)
    # Reproduce prod #3: edits[0] missing text, edits[1] is {"$text": "<copy of anchor>"}
    with pytest.raises(EditFileError) as exc_info:
        editor._run_single_edit_attempt(
            "“俺知道。”他低声道。",
            {"$text": "“俺知道。”他低声道。"},
            1,
            "",
            [],
            [],
            [],
            file_id="f-1",
            quote_style=None,
            active_spans=None,
            edit_hunks=[],
            replace_already_matched=[],
            allow_approx_with_marker_prefix=True,
        )
    assert exc_info.value.error_type == EDIT_ERROR_INVALID_EDIT
    assert "$text" in str(exc_info.value)


@pytest.mark.unit
def test_approximate_match_over_200_latin_chars_not_destroyed_by_autojunk():
    # Full scan (<= 5000 normalized chars)
    passage = (
        "She stood at the edge of the pier and watched the gray ferry slide through "
        "the morning fog toward the empty dock, counting the rusted rivets along the "
        "iron rail while the cold wind pulled at the hem of her coat and rattled the "
        "chains beneath the planks, and she never looked back at the empty road behind her."
    )
    content_small = "Opening paragraph before the dock.\n\n" + passage + "\n\nClosing paragraph."
    slipped = (
        passage.replace("gray", "grey")
        .replace("slide", "glide")
        .replace("fog", "mist")
        .replace("empty", "quiet")
        .replace("planks", "boards")
    )
    hit_small = find_approximate_match(content_small, slipped, max_error_rate=0.25, keep_line_breaks=True)
    assert hit_small is not None
    assert hit_small[2] >= 0.88

    # Seeded scan (> 5000 normalized chars)
    filler = " ".join(f"Paragraph {i} describes another quiet afternoon in town." for i in range(180))
    content_large = filler + "\n\n" + passage + "\n\n" + filler
    hit_large = find_approximate_match(content_large, slipped, max_error_rate=0.25, keep_line_breaks=True)
    assert hit_large is not None
    assert hit_large[2] >= 0.88


@pytest.mark.unit
def test_suggest_similar_lines_recovers_multiline_short_anchor_and_traditional_drift():
    # 1) Multi-paragraph pattern where middle line drifted slightly (previously returned [])
    outline = (
        "第一卷 开端\n\n"
        "第31章：主角潜入旧档库，在残册里发现三年前的缺页。\n\n"
        "第32章：班头邢九成带人封锁县衙后院，陆沉顺着枯井旧道脱身。\n\n"
        "第33章：女县令谢临霜深夜召见陆沉，追问收移册上的三双手印。\n\n"
        "第34章：周三爷在醉月楼设局试探柳锦书。"
    )
    multi_pat = (
        "第31章：主角潜入旧档库，在残册里发现三年前的缺页。\n\n"
        "第32章：邢九成带人搜查县衙后院，陆沉从暗道逃走。\n\n"
        "第33章：谢临霜连夜审问陆沉，追查册子上的手印。"
    )
    multi_sugs = suggest_similar_lines(outline, multi_pat, max_items=3)
    assert multi_sugs
    assert any("第31章" in s or "第32章" in s for s in multi_sugs)

    # 2) Short anchor inside a long 450-char outline paragraph (previously returned [])
    long_para = (
        "【全书人物分工与卷轴推进总表】"
        + "背景铺垫与前期伏笔说明文字" * 18
        + "五、抽象不等于蠢：主角白天装弱必须有合理的官场自保逻辑，不能无脑降智。"
        + "后续反转节奏与钩子衔接说明文字" * 12
    )
    short_sugs = suggest_similar_lines("开篇摘要。\n\n" + long_para + "\n\n尾声。", "五、抽象不等于蠢：")
    assert short_sugs
    assert any("五、抽象不等于蠢" in s for s in short_sugs)

    # 3) Traditional Chinese anchor against Simplified Chinese file (prod ch94/95 case)
    simp_chapter = (
        "　　天色沉了下来。\n\n"
        "　　旧巡检道，从关口往西南下去，二十公里，路况烂，但是敞的。\n\n"
        "　　没有人接话。"
    )
    trad_pat = "舊巡檢道，從關口往西南下去，四十公里，路況爛，但是敞的。"
    trad_sugs = suggest_similar_lines(simp_chapter, trad_pat, max_items=3)
    assert trad_sugs
    assert any("旧巡检道" in s for s in trad_sugs)


@pytest.mark.unit
def test_large_file_not_found_includes_paragraph_and_char_location_hints():
    # Build >10,000-char file so edit_file attaches [Pxx · start_char=N] to suggestions
    filler_paras = [f"第{i}段常规铺垫内容，用于拉长正文长度以便测试超长文件定位提示。" * 3 for i in range(1, 130)]
    target_para = "第130段核心伏笔：谢临霜将残缺的收移册推到案前，指着第三行旁边的空圈问是谁裁走了名字。"
    content = "\n\n".join(filler_paras + [target_para])
    assert len(content) > 10_000

    editor = FileEditor(session=None)
    with pytest.raises(EditFileError) as exc_info:
        editor._apply_replace(
            content,
            {
                "op": "replace",
                "old": "第130段核心伏笔：谢临霜把收移册扔在地上，指着第五行问是谁撕掉了整页。",
                "new": "替换内容",
                "match_mode": "exact_normalized",
            },
            0,
            [],
            [],
        )
    assert exc_info.value.error_type == EDIT_ERROR_ANCHOR_NOT_FOUND
    msg = str(exc_info.value)
    assert "[P130" in msg
    assert "start_char=" in msg
    assert "谢临霜将残缺的收移册推到案前" in msg


@pytest.mark.unit
def test_mixed_incomplete_edits_or_conflicting_top_level_keys_are_rejected_and_aliases_preserved():
    # Mixed incomplete insert + replace with top-level text -> ambiguous, must reject
    parsed_mix, err_mix = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [
                {"op": "insert_after", "anchor": "A"},
                {"op": "replace", "old": "B"},
            ],
            "text": "X",
        },
        tool_name="edit_file",
    )
    assert parsed_mix is None and err_mix is not None
    assert "外层" in err_mix["error"]

    # Single incomplete edit with TWO conflicting top-level payload keys (text + new) -> must reject
    parsed_dup, err_dup = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "insert_after", "anchor": "A"}],
            "text": "X",
            "new": "Y",
        },
        tool_name="edit_file",
    )
    assert parsed_dup is None and err_dup is not None
    assert "外层" in err_dup["error"]

    # Empty edits with top-level item -> must reject (XML-bridge bleed)
    parsed_empty_item, err_empty_item = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [],
            "item": {"op": "insert_after", "anchor": "A", "text": "B"},
        },
        tool_name="edit_file",
    )
    assert parsed_empty_item is None and err_empty_item is not None
    assert "item" in err_empty_item["error"]

    # Valid edit using `content` (insert alias) or `to` (replace alias) must NOT be overwritten
    parsed_alias, err_alias = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [
                {"op": "insert_after", "anchor": "A", "content": "条目内正文"},
                {"op": "replace", "old": "旧", "to": "条目内新文"},
            ],
            "text": "外层冗余",
            "new": "外层冗余2",
        },
        tool_name="edit_file",
    )
    assert err_alias is None and parsed_alias is not None
    assert parsed_alias.edits[0].get("content") == "条目内正文"
    assert "text" not in parsed_alias.edits[0]
    assert parsed_alias.edits[1].get("to") == "条目内新文"
    assert "new" not in parsed_alias.edits[1]


@pytest.mark.unit
def test_large_english_file_suggest_and_unique_line_stay_fast():
    import time

    from agent.tools.file_ops.text_matching import find_unique_line_span

    # Reproduce reviewer's 108k-char English stress case (60 x 1,800-char paragraphs)
    base_sentence = (
        "The evening rain drummed steadily against the tall library windows while the "
        "archivist sorted ledger volumes by century and checked every wax seal twice. "
    )
    paras = [f"Section {i}: " + (base_sentence * 12) for i in range(60)]
    big_en = "\n\n".join(paras)
    assert len(big_en) > 100_000
    long_pat = ("Unrelated draft paragraph with plenty of common English words " * 10) + "\n\n" + (
        "Another distant narrative scene describing a coastal harbor at sunrise " * 8
    )

    t0 = time.monotonic()
    suggest_similar_lines(big_en, long_pat, include_locations=True)
    suggest_elapsed = time.monotonic() - t0
    assert suggest_elapsed < 0.8, f"suggest_similar_lines too slow: {suggest_elapsed:.3f}s"

    t1 = time.monotonic()
    assert find_unique_line_span(big_en, long_pat) is None
    unique_elapsed = time.monotonic() - t1
    assert unique_elapsed < 0.8, f"find_unique_line_span too slow: {unique_elapsed:.3f}s"


@pytest.mark.unit
def test_delete_large_file_location_hint_and_location_prefix_stripping():
    filler_paras = [f"第{i}段常规铺垫内容，用于拉长正文长度以便测试超长文件定位提示。" * 3 for i in range(1, 130)]
    target_para = "第130段核心伏笔：谢临霜将残缺的收移册推到案前，指着第三行旁边的空圈问是谁裁走了名字。"
    content = "\n\n".join(filler_paras + [target_para])
    editor = FileEditor(session=None)

    with pytest.raises(EditFileError) as exc_info:
        editor._apply_delete(
            content,
            {
                "op": "delete",
                "old": "第130段核心伏笔：谢临霜把收移册扔在地上，指着第五行问是谁撕掉了整页。",
                "match_mode": "auto",
            },
            0,
            [],
            [],
        )
    assert exc_info.value.error_type == EDIT_ERROR_ANCHOR_NOT_FOUND
    assert "[P130 · start_char=" in str(exc_info.value)

    # If the model copies `[P130 · start_char=...] ` from suggestions into old/new, strip cleanly
    stripped = editor._strip_edit_marker_prefixes(
        {
            "op": "replace",
            "old": f"[P130 · start_char=12345] {target_para}",
            "new": "[P130 · start_char=12345] 新正文。",
        },
        "replace",
    )
    assert stripped is not None
    assert stripped["old"] == target_para
    assert stripped["new"] == "新正文。"


@pytest.mark.unit
def test_complete_top_level_item_is_safely_folded_into_non_empty_complete_edits():
    # Exact MiniMax XML-to-JSON bridge bleed shape (47% of prod invalid_edit):
    # edits closed early after item 1, sibling top-level `item` carries complete item 2.
    parsed_dict, err_dict = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "原文一", "new": "新文一"}],
            "item": {"op": "replace", "old": "原文二", "new": "新文二"},
        },
        tool_name="edit_file",
    )
    assert err_dict is None and parsed_dict is not None
    assert parsed_dict.edits == [
        {"op": "replace", "old": "原文一", "new": "新文一"},
        {"op": "replace", "old": "原文二", "new": "新文二"},
    ]
    assert parsed_dict.continue_on_error is True

    # Multiple spilled items as a list of complete dicts (including camelCase alias + insert_after)
    parsed_list, err_list = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "甲", "new": "乙"}],
            "item": [
                {"op": "replace", "oldText": "丙", "newText": "丁"},
                {"op": "insert_after", "anchor": "锚点", "text": "\n新段落"},
            ],
        },
        tool_name="edit_file",
    )
    assert err_list is None and parsed_list is not None
    assert len(parsed_list.edits) == 3
    assert parsed_list.edits[1]["old"] == "丙" and parsed_list.edits[1]["new"] == "丁"
    assert parsed_list.edits[2] == {"op": "insert_after", "anchor": "锚点", "text": "\n新段落"}

    # Coupled move split across edits (delete via replace new="") and item (insert_after)
    # must fold AND keep continue_on_error=False so a half-applied move rolls back cleanly.
    parsed_move, err_move = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "要搬走的段落", "new": ""}],
            "item": {"op": "insert_after", "anchor": "目标锚点", "text": "\n要搬走的段落"},
        },
        tool_name="edit_file",
    )
    assert err_move is None and parsed_move is not None
    assert len(parsed_move.edits) == 2
    assert parsed_move.continue_on_error is False

    # Incomplete top-level item (missing `new` or `anchor`) must NOT fold -> structural error
    for bad_item in (
        {"op": "replace", "old": "原文二"},
        {"op": "insert_after", "text": "缺少锚点"},
        {"op": "insert_after", "anchor": "缺少正文"},
        {"text": "缺少操作类型"},
        [],
        "not-a-dict",
    ):
        parsed_bad, err_bad = validate_tool_input(
            EditFileInput,
            {
                "id": "f-1",
                "edits": [{"op": "replace", "old": "原文一", "new": "新文一"}],
                "item": bad_item,
            },
            tool_name="edit_file",
        )
        assert parsed_bad is None and err_bad is not None
        assert "item" in err_bad["error"]

    # Incomplete existing edit alongside complete item must NOT fold -> structural error
    parsed_inc, err_inc = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "缺new的原文"}],
            "item": {"op": "replace", "old": "原文二", "new": "新文二"},
        },
        tool_name="edit_file",
    )
    assert parsed_inc is None and err_inc is not None
    assert "item" in err_inc["error"]

    # Conflicting top-level text/new alongside complete edits + complete item must NOT fold
    parsed_conflict, err_conflict = validate_tool_input(
        EditFileInput,
        {
            "id": "f-1",
            "edits": [{"op": "replace", "old": "原文一", "new": "新文一"}],
            "item": {"op": "replace", "old": "原文二", "new": "新文二"},
            "text": "外层残留文本",
        },
        tool_name="edit_file",
    )
    assert parsed_conflict is None and err_conflict is not None
    assert "item" in err_conflict["error"]


