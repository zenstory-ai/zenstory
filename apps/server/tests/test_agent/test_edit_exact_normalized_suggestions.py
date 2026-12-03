"""Exact-normalized (file not read in this request) misses still surface candidate snippets.

When edit_file runs in ``match_mode="exact_normalized"`` the matcher stays strict
(no fuzzy/approximate fallback), but the not-found error must carry the same
bounded ``suggest_similar_lines`` candidates as the fuzzy not-found path so the
model can re-quote the original text instead of guessing again.
"""

from __future__ import annotations

import pytest

from agent.tools.file_ops.edit import EDIT_ERROR_ANCHOR_NOT_FOUND, EditFileError, FileEditor

_CONTENT = (
    "　　清晨的雾气还没散开，码头上已经站满了等船的人。\n\n"
    "　　她把旧皮箱放在脚边，抬头看向远处缓缓靠岸的渡轮，心里默默数着船舷上的铆钉。\n\n"
    "　　汽笛响了三声，人群开始向前挪动。"
)
# Differs from the second paragraph only in punctuation and one character, so
# a fuzzy matcher would find it, but the strict exact_normalized mode must not.
_MISQUOTED = "她把旧皮箱放在脚边。抬头看向远处慢慢靠岸的渡轮，心里默默数着船舷上的铆钉"
_CANDIDATE_FRAGMENT = "她把旧皮箱放在脚边"


def _assert_not_found_with_candidates(exc: EditFileError) -> None:
    assert exc.error_type == EDIT_ERROR_ANCHOR_NOT_FOUND
    message = str(exc)
    assert "候选片段" in message
    assert _CANDIDATE_FRAGMENT in message


@pytest.mark.unit
def test_exact_normalized_replace_miss_lists_candidates_without_applying():
    editor = FileEditor(session=None)
    applied: list[dict] = []
    with pytest.raises(EditFileError) as exc_info:
        editor._apply_replace(
            _CONTENT,
            {"op": "replace", "old": _MISQUOTED, "new": "替换文本", "match_mode": "exact_normalized"},
            0,
            applied,
            [],
        )
    _assert_not_found_with_candidates(exc_info.value)
    assert applied == []


@pytest.mark.unit
def test_exact_normalized_delete_miss_lists_candidates_without_applying():
    editor = FileEditor(session=None)
    applied: list[dict] = []
    with pytest.raises(EditFileError) as exc_info:
        editor._apply_delete(
            _CONTENT,
            {"op": "delete", "old": _MISQUOTED, "match_mode": "exact_normalized"},
            0,
            applied,
            [],
        )
    _assert_not_found_with_candidates(exc_info.value)
    assert applied == []


@pytest.mark.unit
def test_exact_normalized_insert_anchor_miss_lists_candidates_without_applying():
    editor = FileEditor(session=None)
    applied: list[dict] = []
    with pytest.raises(EditFileError) as exc_info:
        editor._apply_insert(
            _CONTENT,
            {
                "op": "insert_after",
                "anchor": _MISQUOTED,
                "text": "\n\n　　新段落。",
                "match_mode": "exact_normalized",
            },
            0,
            applied,
            [],
            after=True,
        )
    _assert_not_found_with_candidates(exc_info.value)
    assert applied == []
