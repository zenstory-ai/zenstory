"""
Text matching utilities for fuzzy and approximate text matching.

This module provides robust text matching functions that handle:
- Punctuation and whitespace variations
- Case differences
- Approximate/fuzzy matching for slight word errors

These utilities are used by the file editing operations to reliably locate
text anchors in content even when there are minor differences.
"""

import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterator
from difflib import SequenceMatcher

from utils.text_metrics import count_words, has_cjk_or_kana, is_cjk_or_kana_char

# --- Approximate-match safety limits -------------------------------------
# Approximate (character-level fuzzy) matching is a best-effort *tertiary*
# fallback used only after exact and punctuation-insensitive fuzzy matching
# both fail. Its sliding-window + SequenceMatcher scan is O(windows × N × P),
# which on a full novel chapter can spin the CPU for seconds to minutes and,
# in the default SQLite deployment, block the asyncio event loop (stalling
# every other request served by the same process). Inputs above these limits use
# the seeded scan below instead of the full window scan.
MAX_APPROX_CONTENT_LEN = 5000  # normalized chars; full window scan only up to this
# 工作量上限：真实代价是「窗口尺寸种类数 × 内容长度 × pattern 长度」的字符级操作
# ——每个窗口都要做 norm_content[i:i+w] 切片、set(window) 构造、set_seq1() 与
# quick_ratio()，常数是 O(pattern_len) 而不是 O(1)。旧公式只算到
# window_count × len(norm_content)，整整漏掉了 pattern_len 这个因子（可达数百）：
# 实测 5000 归一化字 + 260 字 pattern 的估算值仍在「安全区」内，却要跑 39 秒，
# 把事件循环整段占死。这里按字符级操作数重新标定阈值。
MAX_APPROX_WORK = 5_000_000  # ceiling on window_count × len(norm_content) × pattern_len
# 兜底 wall-clock 上限：预过滤命中率随语料分布浮动（同样的工作量估算，实际耗时可
# 差数倍），静态估算不可能精确，所以扫描过程中再加一道硬超时。超时即放弃近似匹配，
# 调用方会走「请复制更长且唯一的原文」的错误分支——这比让整个进程停摆好得多。
MAX_APPROX_SECONDS = 1.0
# 超出上面两道静态工作量线的输入（长章节、长 old）不再跳过近似匹配，改走种子定位：
# 用 pattern 的 3 / 6 / 12 字片段在原文里投票找对齐位置，只在得票最多的几处做原来的相似度打分。
# 出现次数太多的片段（常用字组合）不投票，长片段在重复多的正文里仍然少见；候选处数有上限。
# 阈值、歧义间隔、跨段规则不变。
SEED_GRAM_LENS = (3, 6, 12)
SEED_MAX_POSTINGS = 64
SEED_MAX_CANDIDATES = 8

# Minimum score gap between the best window and the best *non-overlapping*
# runner-up. If a different, distant passage scores nearly as high, the match
# is ambiguous and we refuse to auto-apply it (which would silently overwrite
# the wrong passage). Mirrors find_unique_line_span's min_gap.
MIN_APPROX_GAP = 0.08

# 段落打分里「一方包含另一方即判满分」的捷径所需的最小长度比。
# 没有这道约束时，一个 3 字的章节标题段落「第三章」只要被整条锚点顺带包含，
# 就能拿到 0.999 分，稳稳压过真正语义相关但相似度只有 0.4~0.6 的长段落，
# 于是正文被插到章节开头。只有两段长度接近时，包含关系才说明它们指的是同一件事。
CONTAINMENT_MIN_LEN_RATIO = 0.6


# --- 引号/撇号/破折号等价精确匹配 + NFC 归一化 -------------------------------
# AI 写入正文时会把半角 " 规范化成全角引号（utils.cjk_quotes），外文稿件则常混用
# 弯直单引号/撇号（don't vs don’t, l'homme vs l’homme）、法式书名号（« »）与破折号
# （- / – / —）。这里做一字对一字的等价折叠，命中下标直接对应原文，其余字符仍须逐字一致。
DOUBLE_QUOTE_EQUIVALENT_CHARS = '"“”„＂「」«»'
SINGLE_QUOTE_EQUIVALENT_CHARS = "'‘’‚＇"
DASH_EQUIVALENT_CHARS = "-–—"
QUOTE_EQUIVALENT_CHARS = (
    DOUBLE_QUOTE_EQUIVALENT_CHARS
    + SINGLE_QUOTE_EQUIVALENT_CHARS
    + DASH_EQUIVALENT_CHARS
)
_QUOTE_FOLD_PLACEHOLDER = '"'
_QUOTE_FOLD_TABLE = str.maketrans(
    dict.fromkeys(DOUBLE_QUOTE_EQUIVALENT_CHARS, _QUOTE_FOLD_PLACEHOLDER)
)
_EQUIVALENT_PUNCT_FOLD_TABLE = str.maketrans(
    {
        **dict.fromkeys(DOUBLE_QUOTE_EQUIVALENT_CHARS, '"'),
        **dict.fromkeys(SINGLE_QUOTE_EQUIVALENT_CHARS, "'"),
        **dict.fromkeys(DASH_EQUIVALENT_CHARS, "-"),
    }
)


def has_quote_equivalent_chars(text: str) -> bool:
    """Whether ``text`` contains any mark that quote/apostrophe/dash folding would change."""
    return any(ch in QUOTE_EQUIVALENT_CHARS for ch in text)


def fold_double_quotes(text: str) -> str:
    """Map every ``"“”＂「」«»`` to one placeholder; length is unchanged."""
    return text.translate(_QUOTE_FOLD_TABLE)


def fold_equivalent_punctuation(text: str) -> str:
    """Map equivalent double quotes, single quotes/apostrophes, guillemets, and dashes 1-to-1."""
    return text.translate(_EQUIVALENT_PUNCT_FOLD_TABLE)


def _is_hangul_trailing_jamo(ch: str) -> bool:
    cp = ord(ch)
    return 0x1160 <= cp <= 0x11FF or 0xD7B0 <= cp <= 0xD7FF


def _is_attached_cluster_char(ch: str) -> bool:
    """Return True when ``ch`` attaches to the preceding base character in a grapheme/NFC cluster."""
    return (
        unicodedata.combining(ch) != 0
        or unicodedata.category(ch) in ("Mn", "Mc")
        or _is_hangul_trailing_jamo(ch)
    )


def _iter_nfc_clusters(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield ``(start, end, slice)`` clusters that NFC/combining marks never merge across boundaries."""
    length = len(text)
    if length == 0:
        return
    start = 0
    idx = 1
    while idx < length:
        if not _is_attached_cluster_char(text[idx]):
            yield start, idx, text[start:idx]
            start = idx
        idx += 1
    yield start, length, text[start:length]


def _extend_past_combining(content: str, end_orig: int) -> int:
    """Ensure an original-string end offset never splits trailing combining marks, Mc vowel signs, or Hangul Jamo."""
    length = len(content)
    while end_orig < length and (
        unicodedata.combining(content[end_orig]) != 0
        or unicodedata.category(content[end_orig]) in ("Mn", "Mc")
        or (
            end_orig > 0
            and (
                0x1100 <= ord(content[end_orig - 1]) <= 0x11FF
                or 0xAC00 <= ord(content[end_orig - 1]) <= 0xD7A3
            )
            and _is_hangul_trailing_jamo(content[end_orig])
        )
    ):
        end_orig += 1
    return end_orig


def normalize_nfc_with_spans(
    text: str, *, fold_punct: bool = False
) -> tuple[str, list[tuple[int, int]]]:
    """Return ``(normalized_text, orig_spans)`` where ``orig_spans[k]`` is ``(start, end)`` in ``text``."""
    # Only use the 1-codepoint fast path when guaranteed free of combining marks / Mc / Hangul Jamo.
    if text.isascii():
        norm = fold_equivalent_punctuation(text) if fold_punct else text
        return norm, [(i, i + 1) for i in range(len(text))]

    out_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    for c_start, c_end, cluster in _iter_nfc_clusters(text):
        norm_cluster = unicodedata.normalize("NFC", cluster)
        if fold_punct:
            norm_cluster = fold_equivalent_punctuation(norm_cluster)
        for ch in norm_cluster:
            out_chars.append(ch)
            spans.append((c_start, c_end))
    return "".join(out_chars), spans


def locate_nfc_equivalent_spans(
    content: str,
    pattern: str,
    *,
    fold_punct: bool = True,
    max_matches: int = 20,
) -> list[tuple[int, int]]:
    """Find spans in ``content`` matching ``pattern`` after NFC normalization (and optional quote/dash folding).

    Always returns valid ``(start, end)`` character offsets in the original ``content``.
    """
    if not pattern:
        return []
    norm_pattern = unicodedata.normalize("NFC", pattern)
    if fold_punct:
        norm_pattern = fold_equivalent_punctuation(norm_pattern)
    if not norm_pattern:
        return []

    norm_content, span_map = normalize_nfc_with_spans(content, fold_punct=fold_punct)
    spans: list[tuple[int, int]] = []
    pos = 0
    step = len(norm_pattern)
    while pos <= len(norm_content) - step:
        found = norm_content.find(norm_pattern, pos)
        if found < 0:
            break
        last = found + step - 1
        start_aligned = found == 0 or span_map[found] != span_map[found - 1]
        end_aligned = last + 1 >= len(span_map) or span_map[last] != span_map[last + 1]
        if start_aligned and end_aligned:
            spans.append((span_map[found][0], span_map[last][1]))
            if len(spans) >= max_matches:
                break
            pos = found + step
        else:
            pos = found + 1
    return spans


def locate_exact_or_quote_equivalent(
    content: str, pattern: str
) -> tuple[str, str, str] | None:
    """Find ``pattern`` exactly, or exactly modulo quote/apostrophe/dash style.

    Returns ``(match_mode, haystack, needle)`` where ``match_mode`` is
    ``"exact"`` or ``"quote_equivalent"``. Indices found by searching
    ``needle`` in ``haystack`` are valid in ``content`` (folding is one
    character for one character). ``None`` when neither matches.

    A pattern without foldable marks cannot gain a match from folding (any
    folded hit would cover only unchanged characters), so it is not folded.
    """
    if not pattern:
        return None
    if pattern in content:
        return "exact", content, pattern
    if not has_quote_equivalent_chars(pattern):
        return None
    folded_pattern = fold_equivalent_punctuation(pattern)
    folded_content = fold_equivalent_punctuation(content)
    if folded_pattern in folded_content:
        return "quote_equivalent", folded_content, folded_pattern
    return None


def _length_ratio_ok(a: str, b: str, min_ratio: float = CONTAINMENT_MIN_LEN_RATIO) -> bool:
    """两段文本的长度比是否达到 ``min_ratio``（短/长）。"""
    longer = max(len(a), len(b))
    if longer == 0:
        return False
    return min(len(a), len(b)) / longer >= min_ratio


def _block_similarity(norm_pattern: str, norm_block: str) -> float:
    """段落级相似度：带长度比约束的包含捷径 + SequenceMatcher 兜底。

    包含关系只有在两段长度接近时才视为「同一段」（0.999）；长度悬殊时退回
    SequenceMatcher（禁用 autojunk，避免 >=200 字符的外文/高频字文本被误判为垃圾字符），
    其比值天然会因长度差惩罚短块，短标题不会再冒充目标段落。
    """
    if (norm_pattern in norm_block or norm_block in norm_pattern) and _length_ratio_ok(
        norm_pattern, norm_block
    ):
        return 0.999
    return SequenceMatcher(None, norm_pattern, norm_block, autojunk=False).ratio()


def normalize_for_fuzzy_match(
    s: str,
    *,
    ignore_punct_whitespace: bool = True,
    casefold: bool = True,
) -> tuple[str, list[int]]:
    """Normalize text for fuzzy matching.

    This function preprocesses text to enable robust matching by:
    - Normalizing Unicode characters (NFKC)
    - Optionally casefolding for case-insensitive matching
    - Optionally removing whitespace and punctuation

    Args:
        s: Input string to normalize
        ignore_punct_whitespace: If True, remove whitespace and punctuation
        casefold: If True, apply casefolding for case-insensitive matching

    Returns:
        A tuple of:
            - normalized: The normalized string
            - index_map: Mapping from each normalized char position to original index
    """
    normalized_chars: list[str] = []
    index_map: list[int] = []

    if s.isascii():
        for idx, ch in enumerate(s):
            chunk = ch.casefold() if casefold else ch

            for out_ch in chunk:
                if ignore_punct_whitespace:
                    if out_ch.isspace():
                        continue
                    if unicodedata.category(out_ch).startswith("P"):
                        continue

                normalized_chars.append(out_ch)
                index_map.append(idx)
    else:
        for c_start, _c_end, cluster in _iter_nfc_clusters(s):
            chunk = unicodedata.normalize("NFKC", unicodedata.normalize("NFC", cluster))
            if casefold:
                chunk = chunk.casefold()

            for out_ch in chunk:
                if ignore_punct_whitespace:
                    if out_ch.isspace():
                        continue
                    if unicodedata.category(out_ch).startswith("P"):
                        continue

                normalized_chars.append(out_ch)
                index_map.append(c_start)

    return "".join(normalized_chars), index_map


def _is_word_script_char(ch: str) -> bool:
    """True for letters/digits/combining marks in space-delimited (non-CJK/kana) scripts."""
    if is_cjk_or_kana_char(ch):
        return False
    return ch.isalnum() or unicodedata.category(ch) in ("Mn", "Mc")


def _line_break_before(s: str, index_map: list[int]) -> list[bool]:
    """``flags[k]``：原文里第 k 个归一化字符与前一个之间是否隔着换行。

    归一化会把换行和其他空白一起去掉，段落分隔在比较时就看不见了。这里把它
    记下来，调用方据此判断一个命中是否跨过了原文的段落分隔。
    """
    flags = [False] * len(index_map)
    for k in range(1, len(index_map)):
        gap = s[index_map[k - 1] + 1 : index_map[k]]
        if "\n" in gap or "\r" in gap:
            flags[k] = True
    return flags


def find_fuzzy_spans(
    content: str,
    pattern: str,
    *,
    ignore_punct_whitespace: bool = True,
    casefold: bool = True,
    min_normalized_len: int = 6,
    max_matches: int = 20,
    stats: dict[str, int] | None = None,
    keep_line_breaks: bool = False,
) -> list[tuple[int, int]]:
    """Find match spans in original content, ignoring punctuation/whitespace.

    This function finds all occurrences of a pattern in content, using
    fuzzy matching that ignores punctuation and whitespace differences.

    Args:
        content: The text to search in
        pattern: The pattern to search for
        ignore_punct_whitespace: If True, ignore punctuation/whitespace differences
        casefold: If True, perform case-insensitive matching
        min_normalized_len: Minimum normalized pattern length to search
        max_matches: Maximum number of matches to return
        stats: Optional dict receiving match diagnostics; "boundary_rejected"
            counts candidates dropped because the span started/ended inside an
            NFKC-expanded original character; "paragraph_rejected" counts
            candidates dropped by ``keep_line_breaks``
        keep_line_breaks: replace/delete 用。忽略空白时换行也被忽略，单行的
            pattern 会和「上一段段尾 + 下一段段首」连成一处命中，整段替换后两段
            就并成一行。开启后，原文在命中范围内的每一处换行，pattern 在同一
            位置也必须有换行，否则这个候选作废。

    Returns:
        List of (start_index, end_index) tuples in the ORIGINAL content.
        Spans are non-overlapping and sorted by position.
    """
    if stats is not None:
        stats["boundary_rejected"] = 0
        stats["paragraph_rejected"] = 0
        stats["word_boundary_rejected"] = 0

    normalized_content, map_content = normalize_for_fuzzy_match(
        content,
        ignore_punct_whitespace=ignore_punct_whitespace,
        casefold=casefold,
    )
    normalized_pattern, map_pattern = normalize_for_fuzzy_match(
        pattern,
        ignore_punct_whitespace=ignore_punct_whitespace,
        casefold=casefold,
    )

    if not normalized_pattern:
        return []
    is_cjk_pattern = has_cjk_or_kana(pattern)
    if is_cjk_pattern:
        if len(normalized_pattern) < min_normalized_len:
            return []
    else:
        pattern_words = count_words(pattern)
        if pattern_words >= 2:
            # Multi-word non-CJK phrases (e.g. "he ran") stay matchable down to 5 chars
            # under the default floor (6), without weakening explicit caller floors > 6.
            min_multi_word_len = 5 if min_normalized_len == 6 else min_normalized_len
            if len(normalized_pattern) < min_multi_word_len:
                return []
        else:
            # Guard against 1-word non-CJK fragments fuzzy-matching unrelated prose.
            min_single_word_len = max(min_normalized_len * 2, 12) if min_normalized_len >= 6 else min_normalized_len
            if len(normalized_pattern) < min_single_word_len:
                return []

    content_breaks: list[bool] = []
    pattern_breaks: list[bool] = []
    if keep_line_breaks and ignore_punct_whitespace:
        content_breaks = _line_break_before(content, map_content)
        pattern_breaks = _line_break_before(pattern, map_pattern)

    spans: list[tuple[int, int]] = []
    boundary_rejected = 0
    paragraph_rejected = 0
    word_boundary_rejected = 0
    pos = 0
    while pos < len(normalized_content):
        found = normalized_content.find(normalized_pattern, pos)
        if found < 0:
            break

        last = found + len(normalized_pattern) - 1
        # NFKC can expand one original char into several normalized chars
        # (Ⅻ→xii, ﬁ→fi, ㎞→km); index_map maps all of them back to the same
        # original index. A span starting/ending inside such an expansion
        # would pull the WHOLE original char into the span and destroy its
        # unmatched remainder, so only accept spans whose normalized
        # boundaries align with original-char boundaries.
        start_aligned = found == 0 or map_content[found] != map_content[found - 1]
        end_aligned = (
            last + 1 >= len(map_content) or map_content[last] != map_content[last + 1]
        )
        if not (start_aligned and end_aligned):
            boundary_rejected += 1
            pos = found + 1
            continue

        if content_breaks and any(
            content_breaks[found + k] and not pattern_breaks[k]
            for k in range(1, len(normalized_pattern))
        ):
            paragraph_rejected += 1
            pos = found + 1
            continue

        start_orig = map_content[found]
        end_orig = _extend_past_combining(content, map_content[last] + 1)

        if ignore_punct_whitespace:
            start_mid_word = (
                start_orig > 0
                and _is_word_script_char(content[start_orig])
                and _is_word_script_char(content[start_orig - 1])
            )
            end_mid_word = (
                end_orig < len(content)
                and _is_word_script_char(content[end_orig - 1])
                and _is_word_script_char(content[end_orig])
            )
            if start_mid_word or end_mid_word:
                word_boundary_rejected += 1
                pos = found + 1
                continue

        spans.append((start_orig, end_orig))

        if len(spans) >= max_matches:
            break

        # Non-overlapping by default for stability
        pos = found + len(normalized_pattern)

    if stats is not None:
        stats["boundary_rejected"] = boundary_rejected
        stats["paragraph_rejected"] = paragraph_rejected
        stats["word_boundary_rejected"] = word_boundary_rejected
    return spans


def find_approximate_match(
    content: str,
    pattern: str,
    *,
    max_error_rate: float = 0.2,
    min_pattern_len: int = 10,
    keep_line_breaks: bool = False,
    stats: dict[str, int] | None = None,
) -> tuple[int, int, float, str] | None:
    """Find best approximate match using sliding window + similarity.

    This handles cases where the model has slight word errors (e.g. "发言" vs "声音").
    Uses a sliding window approach with SequenceMatcher for similarity scoring.

    Args:
        content: The text to search in
        pattern: The pattern to search for
        max_error_rate: Maximum allowed error rate (0.0 to 1.0)
        min_pattern_len: Minimum normalized pattern length to search
        keep_line_breaks: 同 find_fuzzy_spans。近似窗口没有逐字对齐，所以按数量
            约束：窗口内部跨过的原文换行不能多于 pattern 自己的换行。
        stats: 收到 "paragraph_rejected"（因跨段被丢弃的达标窗口数）和 "deadline_exceeded"
            （扫描超时且未完成）。跨段窗口里最好的一个不比段内最好的差时返回 None：
            段内窗口只是跨段那处的一部分。

    Returns:
        A tuple of (start, end, similarity, matched_text) if a good match is found,
        or None if no match meets the similarity threshold.
    """
    if stats is not None:
        stats["paragraph_rejected"] = 0
        stats["deadline_exceeded"] = 0
    # Normalize both for comparison
    norm_content, map_content = normalize_for_fuzzy_match(content)
    norm_pattern, map_pattern = normalize_for_fuzzy_match(pattern)

    if has_cjk_or_kana(pattern):
        effective_min_len = min_pattern_len
    else:
        effective_min_len = max(min_pattern_len, min_pattern_len * 2)
        min_words = max(3, min_pattern_len // 3)
        if count_words(pattern) < min_words:
            return None

    if len(norm_pattern) < effective_min_len:
        return None

    pattern_len = len(norm_pattern)

    # Sliding window with some tolerance for length variation
    window_min = max(effective_min_len, int(pattern_len * 0.7))
    window_max = int(pattern_len * 1.3)
    window_count = max(0, window_max - window_min + 1)

    # 静态估算之外再加一道 wall-clock 硬超时（见 MAX_APPROX_SECONDS）。
    deadline = time.monotonic() + MAX_APPROX_SECONDS
    min_similarity = 1.0 - max_error_rate

    # break_prefix[k] = 归一化位置 1..k-1 里有几个字符前面隔着换行；窗口 [i, i+w)
    # 内部的换行数 = break_prefix[i+w] - break_prefix[i+1]。
    break_prefix: list[int] = []
    allowed_breaks = 0
    if keep_line_breaks:
        content_breaks = _line_break_before(content, map_content)
        break_prefix = [0] * (len(content_breaks) + 1)
        for k, flag in enumerate(content_breaks):
            break_prefix[k + 1] = break_prefix[k] + (1 if flag and k > 0 else 0)
        allowed_breaks = sum(_line_break_before(pattern, map_pattern))

    # 小输入照旧逐窗口全扫；超出静态工作量线（长章节、长 old）时改用种子定位，
    # 不再整段跳过——跳过会让只差一两个字的长锚点必然失败。
    if (
        len(norm_content) > MAX_APPROX_CONTENT_LEN
        or window_count * len(norm_content) * pattern_len > MAX_APPROX_WORK
    ):
        scan = _seeded_approximate_scan(
            norm_content, norm_pattern, window_min, window_max, min_similarity,
            break_prefix, allowed_breaks, deadline,
        )
    else:
        scan = _full_approximate_scan(
            norm_content, norm_pattern, window_min, window_max, min_similarity,
            break_prefix, allowed_breaks, deadline,
        )
    if scan is None:
        # 扫描不完整就无法判定歧义（可能漏掉真正的最佳窗口或它的竞争者），
        # 因此超时一律放弃匹配，绝不返回「半程最佳」。
        if stats is not None:
            stats["deadline_exceeded"] = 1
        return None
    candidates, paragraph_rejected, best_rejected_score = scan
    if stats is not None:
        stats["paragraph_rejected"] = paragraph_rejected
    return _unique_approximate_span(content, map_content, candidates, best_rejected_score)


_ApproxScan = tuple[list[tuple[tuple[int, int], float]], int, float]


def _full_approximate_scan(
    norm_content: str,
    norm_pattern: str,
    window_min: int,
    window_max: int,
    min_similarity: float,
    break_prefix: list[int],
    allowed_breaks: int,
    deadline: float,
) -> _ApproxScan | None:
    """Score every window of every allowed size; None when the deadline passes."""
    pattern_char_set = set(norm_pattern)
    min_common = len(pattern_char_set) * 0.5

    # Reuse a single SequenceMatcher with a fixed second sequence so its b2j index is
    # built once instead of per-window, disable autojunk (on >=200-char Latin/multilingual
    # normalized passages autojunk marks nearly the entire alphabet as junk and collapses
    # ratio() below 0.3), and gate ratio() behind real_quick_ratio()/quick_ratio().
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(norm_pattern)

    # Collect every window at/above the similarity threshold, then decide the best
    # window and its best NON-OVERLAPPING runner-up AFTER the scan. The gate must
    # prune only below-threshold windows (not below the running best) — otherwise a
    # genuine near-tie runner-up would be gated out and the ambiguity guard would
    # never see it. Deciding after the scan also makes the runner-up order-
    # independent (a shifted window of the true match no longer inflates it).
    candidates: list[tuple[tuple[int, int], float]] = []  # ((start, end), score)
    paragraph_rejected = 0
    best_rejected_score = 0.0

    for window_size in range(window_min, window_max + 1):
        if time.monotonic() > deadline:
            return None
        for i in range(len(norm_content) - window_size + 1):
            # 单个 window_size 的内层循环本身也可能很长（通过预过滤的窗口还要跑
            # 一次 O(N×P) 的 ratio()），所以内层每 64 个窗口也检查一次超时。
            if (i & 0x3F) == 0 and time.monotonic() > deadline:
                return None
            window = norm_content[i:i + window_size]

            # Quick pre-filter: check if at least some characters overlap
            if len(pattern_char_set & set(window)) < min_common:
                continue

            matcher.set_seq1(window)
            # Cheap upper bounds first: skip windows that cannot even reach the
            # similarity threshold (quick_ratio/real_quick_ratio are upper bounds).
            if (
                matcher.real_quick_ratio() < min_similarity
                or matcher.quick_ratio() < min_similarity
            ):
                continue

            score = matcher.ratio()
            if score >= min_similarity:
                if (
                    break_prefix
                    and break_prefix[i + window_size] - break_prefix[i + 1] > allowed_breaks
                ):
                    paragraph_rejected += 1
                    best_rejected_score = max(best_rejected_score, score)
                    continue
                candidates.append(((i, i + window_size), score))
    return candidates, paragraph_rejected, best_rejected_score


def _seeded_approximate_scan(
    norm_content: str,
    norm_pattern: str,
    window_min: int,
    window_max: int,
    min_similarity: float,
    break_prefix: list[int],
    allowed_breaks: int,
    deadline: float,
) -> _ApproxScan | None:
    """Score windows only where the pattern's 3/6/12-char pieces line up with the content.

    Each piece of the pattern found in the content votes for the offset it implies
    (content position minus pattern position). A passage within the error budget keeps
    most of its pieces, so it collects a band of votes around one offset; the best
    distinct bands become candidates, and each is aligned and scored with the same
    ratio as the full scan. Distant look-alike passages form their own bands, so the
    ambiguity gap still sees them. None when the deadline passes.
    """
    pattern_len = len(norm_pattern)
    grams = [g for g in SEED_GRAM_LENS if pattern_len >= 2 * g] or [1]
    gram = max(grams)
    votes: Counter[int] = Counter()
    for size in grams:
        positions: dict[str, list[int]] = defaultdict(list)
        for i in range(len(norm_content) - size + 1):
            positions[norm_content[i:i + size]].append(i)
        for j in range(pattern_len - size + 1):
            hits = positions.get(norm_pattern[j:j + size])
            if not hits or len(hits) > SEED_MAX_POSTINGS:
                continue
            for p in hits:
                votes[p - j] += 1
        if time.monotonic() > deadline:
            return None

    # Votes summed over a band of offsets: insertions and deletions inside the passage
    # shift its pieces to neighbouring offsets.
    band = int(pattern_len * (1.0 - min_similarity)) + gram
    offsets = sorted(votes)
    band_votes: list[tuple[int, int]] = []
    lo = 0
    running = 0
    hi = 0
    for offset in offsets:
        while hi < len(offsets) and offsets[hi] <= offset + band:
            running += votes[offsets[hi]]
            hi += 1
        while offsets[lo] < offset - band:
            running -= votes[offsets[lo]]
            lo += 1
        band_votes.append((running, offset))
    band_votes.sort(reverse=True)

    chosen: list[int] = []
    for support, offset in band_votes:
        if len(chosen) >= SEED_MAX_CANDIDATES or support < 2:
            break
        if all(abs(offset - other) >= pattern_len for other in chosen):
            chosen.append(offset)

    candidates: list[tuple[tuple[int, int], float]] = []
    paragraph_rejected = 0
    best_rejected_score = 0.0
    slack = band + gram
    for offset in chosen:
        if time.monotonic() > deadline:
            return None
        region_start = max(0, offset - slack)
        region_end = min(len(norm_content), offset + pattern_len + slack)
        region = norm_content[region_start:region_end]
        # Alignment without autojunk: in a pattern over 200 chars, autojunk drops every common
        # character, and the passage barely aligns. Scoring below stays as in the full scan.
        blocks = [
            b for b in SequenceMatcher(None, region, norm_pattern, autojunk=False).get_matching_blocks() if b.size
        ]
        if not blocks:
            continue
        first, last = blocks[0], blocks[-1]
        tail = pattern_len - (last.b + last.size)
        spans = {
            # The matched stretch itself, and the stretch padded by the unmatched pattern edges.
            (region_start + first.a, region_start + last.a + last.size),
            (
                region_start + max(0, first.a - first.b),
                region_start + min(len(region), last.a + last.size + tail),
            ),
        }
        best_here: tuple[tuple[int, int], float] | None = None
        rejected_here = 0.0
        for start, end in spans:
            if not window_min <= end - start <= window_max:
                continue
            score = SequenceMatcher(None, norm_content[start:end], norm_pattern, autojunk=False).ratio()
            if score < min_similarity:
                continue
            if break_prefix and break_prefix[end] - break_prefix[start + 1] > allowed_breaks:
                rejected_here = max(rejected_here, score)
                continue
            if best_here is None or score > best_here[1]:
                best_here = ((start, end), score)
        if rejected_here:
            paragraph_rejected += 1
            best_rejected_score = max(best_rejected_score, rejected_here)
        if best_here is not None:
            candidates.append(best_here)
    return candidates, paragraph_rejected, best_rejected_score


def _unique_approximate_span(
    content: str,
    map_content: list[int],
    candidates: list[tuple[tuple[int, int], float]],
    best_rejected_score: float,
) -> tuple[int, int, float, str] | None:
    """The best window mapped back to the original text, or None if it is not unique."""
    if not candidates:
        return None

    best_span, best_score = max(candidates, key=lambda c: c[1])

    # 跨段的窗口比段内最好的窗口还像（或一样像）：old 本来对应的就是跨段那一处，
    # 段内窗口只是它的一部分。用段内窗口去替换，会把 new 里属于另一段的内容再写
    # 一遍（「嗡嗡作响。\n\n　　嗡嗡作响。林舟……」），所以和全部被排除一样放弃，
    # 由调用方按 paragraph_rejected 报「缺换行」。
    if best_rejected_score >= best_score:
        return None

    # Best score among windows that do NOT overlap the chosen best window.
    def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
        return a[0] < b[1] and b[0] < a[1]

    second_best_score = 0.0
    for span, score in candidates:
        if span == best_span:
            continue
        if not _overlaps(span, best_span):
            second_best_score = max(second_best_score, score)

    # Refuse ambiguous matches: if a different, distant passage scores nearly as
    # high, auto-applying would risk silently overwriting the wrong text.
    if (best_score - second_best_score) < MIN_APPROX_GAP:
        return None

    start_i, end_i = best_span
    end_i = min(end_i, len(map_content))
    # Snap the window to original-char boundaries: a boundary landing inside
    # an NFKC expansion (Ⅻ→xii etc.) would otherwise swallow the whole
    # original char including its unmatched remainder, so shrink the span to
    # exclude partially-covered chars instead.
    while start_i < end_i and start_i > 0 and map_content[start_i] == map_content[start_i - 1]:
        start_i += 1
    while end_i > start_i and end_i < len(map_content) and map_content[end_i - 1] == map_content[end_i]:
        end_i -= 1
    if start_i >= end_i:
        return None
    start_orig = map_content[start_i]
    end_orig = _extend_past_combining(content, map_content[end_i - 1] + 1)
    matched_text = content[start_orig:end_orig]
    return (start_orig, end_orig, best_score, matched_text)


# --- 模糊命中后的边缘标点 -------------------------------------------------
# 模糊/近似匹配在归一化空间里比较（去掉了全部标点与空白），映射回原文的 span
# 只覆盖首尾两个「非标点」字符，原文边缘的引号、句号落在 span 外面。模型的
# old 以引号开头、以句号结尾（new 同样带着），替换后原文的边缘标点就残留下来：
# 「“"有事？"他声音很冷。。」，删除则留下孤立的「“。」。这里按「同类标点」把
# span 向两侧扩展，只吞掉与参照串边缘逐个同类的原文标点，不跨越参照串没有的换行。
_QUOTE_CHARS = frozenset("\"'“”„‘’‚「」『』«»‹›〝〞〟＂＇")
_SENTENCE_END_CHARS = frozenset("。.！!？?…｡")
_PAUSE_CHARS = frozenset("，,、；;：:")
# 能确定是开引号的字符；直引号分不出开闭，按可闭合处理。
_OPENING_QUOTE_CHARS = frozenset("“„‘‚「『«‹〝")
_DASH_CHARS = frozenset("—–-")
_BRACKET_CHARS = frozenset("（）()【】[]《》〈〉{}〔〕")


def _edge_punct_class(ch: str) -> str | None:
    """边缘标点的「同类」判定；非标点非空白返回 None。

    只认 normalize_for_fuzzy_match 会去掉的字符（空白与 Unicode P* 标点），
    这样参与扩展的正好是模糊匹配时被忽略、因而落在 span 外的那些字符。
    同类即可互相抵消：直引号与弯引号、问号的全角与半角、句号与感叹号都视为
    同一个位置上的标点（模型记错的通常就是这一类差异）。换行单独成类，参照串
    没有换行时不会把段落分隔吞进替换范围。
    """
    if ch in "\r\n":
        return "newline"
    if ch.isspace():
        return "space"
    folded = unicodedata.normalize("NFKC", ch)
    if not any(unicodedata.category(c).startswith("P") for c in folded or ch):
        return None
    for candidate in (ch, folded):
        if candidate in _QUOTE_CHARS:
            return "quote"
        if candidate in _SENTENCE_END_CHARS:
            return "end"
        if candidate in _PAUSE_CHARS:
            return "pause"
        if candidate in _DASH_CHARS:
            return "dash"
        if candidate in _BRACKET_CHARS:
            return "bracket"
    if unicodedata.category(ch).startswith("P"):
        return f"punct:{folded}"
    return None


def edge_punct_run(text: str, *, leading: bool) -> str:
    """``text`` 开头（leading=True）或结尾的标点/空白连续串。"""
    if leading:
        end = 0
        while end < len(text) and _edge_punct_class(text[end]) is not None:
            end += 1
        return text[:end]
    start = len(text)
    while start > 0 and _edge_punct_class(text[start - 1]) is not None:
        start -= 1
    return text[start:]


def extend_span_over_edge_punct(
    content: str,
    start: int,
    end: int,
    *,
    leading_ref: str,
    trailing_ref: str,
) -> tuple[int, int]:
    """把模糊命中的 span 向两侧扩展到与参照串边缘同类的原文标点。

    ``leading_ref`` 是参照串开头的标点串（从紧贴 span 的那一个往外逐个配对），
    ``trailing_ref`` 是结尾的标点串（同样从内往外）。原文字符与参照字符同类
    才吞进去，遇到第一个不同类或非标点字符即停。唯一的例外在结尾一侧：参照字符
    是闭引号、原文先是同一行内的句末/停顿标点再接闭引号时（「很好”」对「很好。”」），
    这串标点和闭引号一起吞进去。
    """
    new_start = start
    ref_index = len(leading_ref) - 1
    while ref_index >= 0 and new_start > 0:
        orig_class = _edge_punct_class(content[new_start - 1])
        if orig_class is None or orig_class != _edge_punct_class(leading_ref[ref_index]):
            break
        new_start -= 1
        ref_index -= 1

    new_end = end
    ref_index = 0
    while ref_index < len(trailing_ref) and new_end < len(content):
        ref_char = trailing_ref[ref_index]
        ref_class = _edge_punct_class(ref_char)
        orig_class = _edge_punct_class(content[new_end])
        if orig_class is not None and orig_class == ref_class:
            new_end += 1
            ref_index += 1
            continue
        if ref_class == "quote" and ref_char not in _OPENING_QUOTE_CHARS:
            # 参照串在这里是闭引号，原文却先有「。」「，」再闭引号（模型漏抄了引号里的
            # 句末标点）：连同这串标点一起吞到闭引号，否则 new 自带的闭引号会再写一遍。
            quote_at = _closing_quote_after_inner_punct(content, new_end)
            if quote_at is not None:
                new_end = quote_at + 1
                ref_index += 1
                continue
        break
    return new_start, new_end


def _closing_quote_after_inner_punct(content: str, pos: int) -> int | None:
    """``pos`` 起是一串句末/停顿标点、紧跟一个闭引号时，返回该闭引号的下标。

    只跨这两类标点（不跨换行、空白和文字），找到的引号不能是开引号——那是下一句
    对白的开头，不属于这一处命中。
    """
    i = pos
    while i < len(content) and _edge_punct_class(content[i]) in ("end", "pause"):
        i += 1
    if i == pos or i >= len(content):
        return None
    if _edge_punct_class(content[i]) != "quote" or content[i] in _OPENING_QUOTE_CHARS:
        return None
    return i


def build_span_previews(
    content: str,
    spans: list[tuple[int, int]],
    *,
    window: int = 40,
    max_items: int = 3,
) -> list[str]:
    """Build short previews around spans for debugging/hints.

    Args:
        content: The original content
        spans: List of (start, end) tuples
        window: Number of characters to include on each side
        max_items: Maximum number of previews to generate

    Returns:
        List of preview strings around each span
    """
    previews: list[str] = []
    for start, end in spans[:max_items]:
        left = max(0, start - window)
        right = min(len(content), end + window)
        snippet = content[left:right]
        previews.append(snippet)
    return previews


# 段落按任意连续换行切分：只用单个换行分段的文件（网文常见）也要逐段比较，
# 不能整篇当成一段。
_PARAGRAPH_BREAKS = re.compile(r"\n+")
_PARAGRAPH_SPAN_RE = re.compile(r"[^\n]+")
# 候选片段的相似度下限：低于它的段落与 old/anchor 无关，列出来只会误导模型。
_SUGGEST_MIN_SCORE = 0.3
# 短锚点落在大段落内部时的最小归一化长度（仅用于只读候选提示，绝不自动套用）。
_SUGGEST_SUBSTRING_MIN_LEN = 6
# 候选检索与唯一段落兜底的墙钟超时与单次 SequenceMatcher 比较长度上限，
# 避免在超长多语种文本上因 autojunk=False 的 O(N*P) 退化阻塞事件循环。
_SUGGEST_MAX_SECONDS = 0.25
_SUGGEST_MAX_COMPARE_CHARS = 320
_UNIQUE_LINE_MAX_SECONDS = 0.35

# 轻量零依赖繁体→简体常用字折叠表（每项严格为 2 字「繁简」对，避免错位）：
# 仅用于只读候选片段检索（suggest_similar_lines），绝不改变精确/模糊写入匹配，
# 防止误改作者有意的繁简替换。
_TRAD_TO_SIMP_TOKENS = (
    "萬万 與与 醜丑 專专 業业 叢丛 東东 絲丝 丟丢 兩两 嚴严 喪丧 個个 臨临 為为 麗丽 舉举 義义 "
    "烏乌 樂乐 喬乔 習习 鄉乡 書书 買买 亂乱 爭争 於于 虧亏 雲云 亞亚 產产 畝亩 親亲 億亿 僅仅 "
    "從从 倉仓 儀仪 們们 價价 眾众 優优 夥伙 會会 傘伞 偉伟 傳传 傷伤 倫伦 偽伪 體体 餘余 來来 "
    "俠侠 侶侣 側侧 偵侦 償偿 儲储 兒儿 兌兑 黨党 蘭兰 關关 興兴 養养 內内 岡冈 冊册 寫写 軍军 "
    "農农 沖冲 決决 況况 凍冻 淨净 準准 減减 湊凑 幾几 鳳凤 憑凭 凱凯 擊击 劃划 劉刘 則则 剛刚 "
    "創创 刪删 別别 劑剂 劍剑 剝剥 劇剧 勸劝 辦办 務务 動动 勵励 勁劲 勞劳 勢势 勳勋 匯汇 區区 "
    "醫医 華华 協协 單单 賣卖 衛卫 卻却 廠厂 廳厅 歷历 厲厉 壓压 厭厌 廁厕 廂厢 廈厦 廚厨 縣县 "
    "參参 雙双 發发 變变 敘叙 疊叠 葉叶 號号 嘆叹 嚇吓 呂吕 嗎吗 噸吨 聽听 啟启 吳吴 吶呐 嘔呕 "
    "員员 嗆呛 嗚呜 喚唤 啞哑 問问 團团 園园 國国 圍围 圖图 圓圆 聖圣 場场 塊块 堅坚 壇坛 壩坝 "
    "墳坟 墜坠 墮堕 牆墙 壘垒 壞坏 壟垄 壯壮 聲声 處处 備备 復复 夠够 頭头 誇夸 夾夹 奪夺 奮奋 "
    "獎奖 奧奥 妝妆 婦妇 媽妈 娛娱 嬌娇 學学 寧宁 寶宝 實实 審审 寬宽 寵宠 將将 尊尊 尋寻 對对 "
    "導导 層层 屆届 屬属 歲岁 豈岂 崗岗 島岛 峽峡 嶽岳 嶺岭 嶼屿 巔巅 鞏巩 幣币 帥帅 師师 帳帐 "
    "帶带 幫帮 幹干 並并 廣广 莊庄 慶庆 廬庐 庫库 應应 廟庙 龐庞 廢废 開开 異异 棄弃 張张 彌弥 "
    "彎弯 彈弹 強强 歸归 當当 錄录 彥彦 徹彻 徑径 憶忆 憂忧 態态 慘惨 慚惭 慣惯 慮虑 憲宪 憾憾 "
    "懶懒 懷怀 懸悬 懼惧 戀恋 戲戏 戰战 戶户 執执 擴扩 掃扫 揚扬 擾扰 撫抚 拋抛 擬拟 擁拥 攔拦 "
    "擰拧 撥拨 擇择 掛挂 挾挟 捆捆 損损 撿捡 換换 據据 捲卷 撐撑 撤撤 撲扑 擋挡 擠挤 擺摆 攜携 "
    "攝摄 攢攒 攤摊 數数 敵敌 齋斋 斷断 舊旧 時时 晉晋 曬晒 曉晓 暫暂 暢畅 曆历 曇昙 曠旷 術术 "
    "殺杀 雜杂 權权 條条 楊杨 傑杰 極极 構构 槍枪 楓枫 標标 棧栈 棟栋 欄栏 樹树 樣样 檔档 橋桥 "
    "槳桨 樁桩 夢梦 檢检 棲栖 業业 榮荣 樓楼 樞枢 橫横 櫃柜 檻槛 歡欢 歐欧 歎叹 殘残 殼壳 毀毁 "
    "氣气 漢汉 湯汤 溝沟 淚泪 淺浅 測测 濟济 渾浑 濃浓 淨净 淪沦 淵渊 漸渐 漁渔 滲渗 溫温 湧涌 "
    "濕湿 滅灭 滾滚 滯滞 滿满 濾滤 濫滥 濱滨 灘滩 漲涨 潔洁 潛潜 潤润 潰溃 澀涩 澆浇 澤泽 濁浊 "
    "濤涛 濺溅 瀉泻 灑洒 灣湾 燈灯 靈灵 災灾 燦灿 爐炉 點点 煩烦 燒烧 熱热 煙烟 燙烫 營营 燭烛 "
    "爛烂 爭争 愛爱 爺爷 犧牺 狀状 獨独 狹狭 豬猪 貓猫 獻献 猶犹 獄狱 獅狮 獲获 獵猎 獸兽 環环 "
    "現现 瑣琐 瑤瑶 瑪玛 瓊琼 產产 電电 畫画 異异 療疗 瘋疯 癱瘫 皺皱 盡尽 監监 盤盘 盧卢 著着 "
    "睜睁 瞞瞒 瞭了 礦矿 碼码 磚砖 確确 碩硕 礎础 礙碍 禮礼 禦御 稅税 種种 稱称 穀谷 積积 穩稳 "
    "窮穷 窯窑 窺窥 竄窜 競竞 筆笔 簽签 簡简 築筑 節节 範范 篤笃 篩筛 籠笼 籌筹 籃篮 類类 糧粮 "
    "糾纠 紅红 約约 級级 紀纪 純纯 紙纸 紛纷 緊紧 細细 紳绅 紹绍 終终 組组 結结 絕绝 絞绞 絡络 "
    "給给 統统 經经 綁绑 綜综 綠绿 維维 綱纲 網网 綿绵 緒绪 線线 緣缘 編编 緩缓 緬缅 緯纬 練练 "
    "縛缚 縮缩 縱纵 總总 績绩 繁繁 織织 繞绕 繪绘 繳缴 繼继 續续 纏缠 纖纤 纜缆 羅罗 罰罚 罵骂 "
    "罷罢 義义 聯联 聰聪 職职 脫脱 臉脸 臘腊 腦脑 腫肿 腳脚 腸肠 騰腾 膚肤 膠胶 膩腻 膽胆 臥卧 "
    "臺台 艦舰 艱艰 豔艳 藝艺 蒼苍 蘇苏 藥药 莊庄 萊莱 蓮莲 瑩莹 華华 落落 葉叶 葬葬 蔥葱 蔣蒋 "
    "藍蓝 藏藏 蘊蕴 虛虚 蟲虫 雖虽 蝦虾 蝕蚀 衛卫 衝冲 裝装 裡里 補补 製制 複复 褲裤 覆覆 見见 "
    "觀观 規规 視视 覽览 覺觉 觸触 訂订 計计 訊讯 討讨 訓训 託托 記记 訛讹 訝讶 訟讼 訣诀 訪访 "
    "設设 許许 訴诉 診诊 註注 證证 評评 詛诅 詞词 詠咏 詢询 試试 詩诗 話话 該该 詳详 誇夸 誌志 "
    "認认 誕诞 誘诱 語语 誠诚 誡诫 誣诬 誤误 說说 誰谁 課课 誼谊 調调 談谈 請请 諒谅 論论 諸诸 "
    "諺谚 諾诺 謀谋 謂谓 謎谜 講讲 謝谢 謠谣 謹谨 識识 譜谱 警警 譯译 議议 護护 譽誉 讀读 讓让 "
    "讚赞 豐丰 貝贝 貞贞 負负 財财 貢贡 貧贫 貨货 販贩 貪贪 貫贯 責责 貴贵 買买 貸贷 費费 貼贴 "
    "貿贸 賀贺 資资 賈贾 賊贼 賓宾 賜赐 賞赏 賠赔 賢贤 賤贱 賦赋 質质 賬账 賭赌 賴赖 賺赚 購购 "
    "賽赛 贊赞 贈赠 贏赢 趕赶 趙赵 趨趋 跡迹 蹤踪 躍跃 軌轨 軒轩 軟软 較较 載载 輔辅 輕轻 輛辆 "
    "輝辉 輩辈 輪轮 輯辑 輸输 轉转 轟轰 辭辞 辯辩 邊边 遼辽 達达 遷迁 過过 邁迈 運运 還还 "
    "這这 進进 遠远 違违 連连 遲迟 適适 遺遗 遙遥 遜逊 遞递 鄰邻 鄭郑 鄉乡 釀酿 釋释 針针 釘钉 "
    "釣钓 鈍钝 鈔钞 鈕钮 鉤钩 鈴铃 銀银 銅铜 銘铭 銳锐 銷销 鎖锁 鍋锅 鋒锋 錯错 錢钱 錦锦 錫锡 "
    "鍵键 鍾钟 鎮镇 鏡镜 鏈链 鐵铁 鑑鉴 長长 門门 閃闪 閉闭 閒闲 間间 悶闷 閘闸 鬧闹 聞闻 閩闽 "
    "閣阁 閥阀 閱阅 閹阉 閻阎 闆板 闊阔 闡阐 闢辟 陽阳 陰阴 陣阵 階阶 際际 陸陆 陳陈 險险 隊队 "
    "隨随 隱隐 隸隶 隻只 雞鸡 離离 難难 霧雾 靂雳 靜静 鞏巩 韋韦 韓韩 韻韵 響响 頁页 頂顶 頃顷 "
    "項项 順顺 須须 預预 頑顽 頓顿 頒颁 頌颂 領领 頗颇 頸颈 頻频 題题 額额 顏颜 願愿 顛颠 顧顾 "
    "顯显 風风 飄飘 飛飞 飢饥 飯饭 飲饮 飽饱 飾饰 餅饼 館馆 馬马 馮冯 馳驰 馴驯 駁驳 駐驻 駒驹 "
    "駕驾 駛驶 駝驼 驕骄 駱骆 駭骇 驗验 駿骏 騎骑 騙骗 騷骚 驅驱 騾骡 驀蓦 驚惊 驛驿 驟骤 髮发 "
    "鬆松 鬍胡 鬥斗 鬱郁 魅魅 魚鱼 魯鲁 鮮鲜 鳥鸟 鳴鸣 鴉鸦 鴨鸭 鴻鸿 鵝鹅 鶴鹤 鷹鹰 麥麦 麵面 "
    "麼么 黃黄 齊齐 齒齿 齡龄 龍龙 龜龟"
)
_TRAD_TO_SIMP_MAP: dict[str, str] = {
    tok[0]: tok[1]
    for tok in _TRAD_TO_SIMP_TOKENS.split()
    if len(tok) == 2 and tok[0] != tok[1]
}
_TRAD_TO_SIMP_TABLE = str.maketrans(_TRAD_TO_SIMP_MAP)


def _fold_trad_to_simp(text: str) -> str:
    return text.translate(_TRAD_TO_SIMP_TABLE)


def _paragraph_blocks(content: str) -> list[str]:
    return [b for b in _PARAGRAPH_BREAKS.split(content) if b.strip()]


def _paragraph_spans(content: str) -> list[tuple[int, int, str]]:
    """Return ``[(para_num_1based, char_start, stripped_text), ...]`` for non-empty paragraphs."""
    result: list[tuple[int, int, str]] = []
    para_num = 0
    for match in _PARAGRAPH_SPAN_RE.finditer(content):
        raw = match.group(0)
        stripped = raw.strip()
        if not stripped:
            continue
        para_num += 1
        leading_ws = len(raw) - len(raw.lstrip())
        result.append((para_num, match.start() + leading_ws, stripped))
    return result


def _centered_snippet(snippet: str, norm_index: int, norm_len: int, map_b: list[int], max_len: int = 160) -> str:
    """Return a <=max_len window of ``snippet`` centered around a normalized match."""
    if len(snippet) <= max_len:
        return snippet
    if not map_b or norm_index < 0 or norm_index >= len(map_b):
        return snippet[:max_len] + "..."
    hit_start = map_b[norm_index]
    end_idx = min(norm_index + max(norm_len, 1) - 1, len(map_b) - 1)
    hit_end = map_b[end_idx] + 1
    center = (hit_start + hit_end) // 2
    left = max(0, center - max_len // 2)
    right = min(len(snippet), left + max_len)
    if right - left < max_len:
        left = max(0, right - max_len)
    prefix = "..." if left > 0 else ""
    suffix = "..." if right < len(snippet) else ""
    return f"{prefix}{snippet[left:right]}{suffix}"


def _fast_block_similarity(
    norm_pattern: str,
    norm_block: str,
    min_score: float,
    *,
    matcher: SequenceMatcher | None = None,
    max_compare_chars: int = _SUGGEST_MAX_COMPARE_CHARS,
) -> float:
    """``_block_similarity`` with cheap ``quick_ratio`` pruning & bounded comparison length."""
    if (norm_pattern in norm_block or norm_block in norm_pattern) and _length_ratio_ok(
        norm_pattern, norm_block
    ):
        return 0.999
    pat_cmp = norm_pattern[:max_compare_chars] if len(norm_pattern) > max_compare_chars else norm_pattern
    blk_cmp = norm_block[:max_compare_chars] if len(norm_block) > max_compare_chars else norm_block
    if matcher is not None:
        matcher.set_seq1(blk_cmp)
        m = matcher
    else:
        m = SequenceMatcher(None, blk_cmp, pat_cmp, autojunk=False)
    if m.real_quick_ratio() < min_score or m.quick_ratio() < min_score:
        return 0.0
    return m.ratio()


def _format_suggestion(snippet: str, para_num: int, char_start: int, include_locations: bool) -> str:
    if not include_locations:
        return snippet
    return f"[P{para_num} · start_char={char_start}] {snippet}"


def suggest_similar_lines(
    content: str,
    pattern: str,
    *,
    ignore_punct_whitespace: bool = True,
    max_items: int = 3,
    include_locations: bool = False,
) -> list[str]:
    """Suggest similar lines/paragraphs when direct match fails.

    Handles single-paragraph patterns, multi-paragraph patterns (comparing first/last
    lines and adjacent paragraph windows), short anchors inside long outline paragraphs,
    and read-only Traditional<->Simplified Chinese drift. Bounded by a wall-clock deadline
    (``_SUGGEST_MAX_SECONDS``) and comparison length cap (``_SUGGEST_MAX_COMPARE_CHARS``)
    so huge multilingual files never stall the event loop. When ``include_locations=True``
    (used by ``edit_file`` on large files), prefixes each candidate with
    ``[P{idx} · start_char={offset}]`` so the model can locate or jump directly.
    """
    norm_pat, _ = normalize_for_fuzzy_match(
        pattern,
        ignore_punct_whitespace=ignore_punct_whitespace,
    )
    if not norm_pat:
        return []

    deadline = time.monotonic() + _SUGGEST_MAX_SECONDS
    para_entries: list[tuple[int, int, str, str, list[int]]] = []
    for para_num, char_start, snippet in _paragraph_spans(content):
        norm_b, map_b = normalize_for_fuzzy_match(
            snippet,
            ignore_punct_whitespace=ignore_punct_whitespace,
        )
        if norm_b:
            para_entries.append((para_num, char_start, snippet, norm_b, map_b))
    if not para_entries:
        return []

    # Key by para_num so each paragraph keeps its best score & snippet.
    best_by_para: dict[int, tuple[float, int, str]] = {}

    def _record(para_num: int, char_start: int, score: float, text: str) -> None:
        if score < _SUGGEST_MIN_SCORE:
            return
        prev = best_by_para.get(para_num)
        if prev is None or score > prev[0]:
            best_by_para[para_num] = (score, char_start, text)

    pat_cmp = norm_pat[:_SUGGEST_MAX_COMPARE_CHARS]
    pat_matcher = SequenceMatcher(None, autojunk=False)
    pat_matcher.set_seq2(pat_cmp)

    # Pass 1: Standard single-paragraph comparison + short-anchor-inside-long-paragraph substring.
    for idx, (para_num, char_start, snippet, norm_b, map_b) in enumerate(para_entries):
        if (idx & 0x1F) == 0 and time.monotonic() > deadline:
            break
        score = _fast_block_similarity(norm_pat, norm_b, _SUGGEST_MIN_SCORE, matcher=pat_matcher)
        if score >= _SUGGEST_MIN_SCORE:
            preview = snippet[:160] + ("..." if len(snippet) > 160 else "")
            _record(para_num, char_start, score, preview)
        # Only boost when the pattern itself is contained inside a longer paragraph
        # (never boost a tiny heading contained inside a long pattern — preserves BUG-21).
        if len(norm_pat) >= _SUGGEST_SUBSTRING_MIN_LEN and len(norm_b) > len(norm_pat):
            sub_idx = norm_b.find(norm_pat)
            if sub_idx >= 0:
                window = _centered_snippet(snippet, sub_idx, len(norm_pat), map_b, max_len=160)
                _record(para_num, char_start, 0.85, window)

    # Pass 2: Multi-paragraph patterns — match first/last lines and short consecutive windows.
    pat_lines = [ln.strip() for ln in pattern.splitlines() if ln.strip()]
    if len(pat_lines) >= 2 and time.monotonic() <= deadline:
        edge_matchers: list[tuple[str, SequenceMatcher]] = []
        seen_edges: set[str] = set()
        for edge_line in (pat_lines[0], pat_lines[-1]):
            norm_edge, _ = normalize_for_fuzzy_match(
                edge_line, ignore_punct_whitespace=ignore_punct_whitespace
            )
            if len(norm_edge) >= 4 and norm_edge not in seen_edges:
                seen_edges.add(norm_edge)
                em = SequenceMatcher(None, autojunk=False)
                em.set_seq2(norm_edge[:_SUGGEST_MAX_COMPARE_CHARS])
                edge_matchers.append((norm_edge, em))

        edge_hits: list[tuple[float, int]] = []
        for idx, (para_num, char_start, snippet, norm_b, _map_b) in enumerate(para_entries):
            if (idx & 0x1F) == 0 and time.monotonic() > deadline:
                break
            best_edge = 0.0
            for norm_edge, em in edge_matchers:
                es = _fast_block_similarity(norm_edge, norm_b, _SUGGEST_MIN_SCORE, matcher=em)
                if es > best_edge:
                    best_edge = es
                if (
                    len(norm_edge) >= _SUGGEST_SUBSTRING_MIN_LEN
                    and len(norm_b) > len(norm_edge)
                    and norm_edge in norm_b
                ):
                    best_edge = max(best_edge, 0.82)
            if best_edge >= _SUGGEST_MIN_SCORE:
                edge_hits.append((best_edge, idx))
                preview = snippet[:160] + ("..." if len(snippet) > 160 else "")
                _record(para_num, char_start, best_edge * 0.92, preview)

        # Also score multi-paragraph windows anchored at the top edge-line hits.
        window_paras = min(len(pat_lines), 4)
        edge_hits.sort(reverse=True)
        seen_starts: set[int] = set()
        for _, hit_idx in edge_hits[:6]:
            if time.monotonic() > deadline:
                break
            for start_idx in (hit_idx, max(0, hit_idx - window_paras + 1)):
                if start_idx in seen_starts:
                    continue
                seen_starts.add(start_idx)
                end_idx = min(len(para_entries), start_idx + window_paras)
                if end_idx - start_idx < 2:
                    continue
                win_norm = "".join(e[3] for e in para_entries[start_idx:end_idx])
                win_score = _fast_block_similarity(
                    norm_pat, win_norm, _SUGGEST_MIN_SCORE, matcher=pat_matcher
                )
                if win_score >= _SUGGEST_MIN_SCORE:
                    p_num, c_start, _, _, _ = para_entries[start_idx]
                    joined = "\n".join(e[2] for e in para_entries[start_idx:end_idx])
                    preview = joined[:180] + ("..." if len(joined) > 180 else "")
                    _record(p_num, c_start, win_score * 0.98, preview)

    # Pass 3: Read-only Traditional<->Simplified Chinese fallback when standard passes are sparse.
    top_score = max((v[0] for v in best_by_para.values()), default=0.0)
    if (len(best_by_para) < max_items or top_score < 0.75) and time.monotonic() <= deadline:
        simp_pat = _fold_trad_to_simp(norm_pat)
        pat_changed = simp_pat != norm_pat
        simp_matcher = SequenceMatcher(None, autojunk=False)
        simp_matcher.set_seq2(simp_pat[:_SUGGEST_MAX_COMPARE_CHARS])
        for idx, (para_num, char_start, snippet, norm_b, map_b) in enumerate(para_entries):
            if (idx & 0x1F) == 0 and time.monotonic() > deadline:
                break
            simp_b = _fold_trad_to_simp(norm_b)
            if not pat_changed and simp_b == norm_b:
                continue
            s_score = _fast_block_similarity(simp_pat, simp_b, _SUGGEST_MIN_SCORE, matcher=simp_matcher)
            if s_score >= _SUGGEST_MIN_SCORE:
                preview = snippet[:160] + ("..." if len(snippet) > 160 else "")
                _record(para_num, char_start, s_score * 0.95, preview)
            if len(simp_pat) >= _SUGGEST_SUBSTRING_MIN_LEN and len(simp_b) > len(simp_pat):
                sub_idx = simp_b.find(simp_pat)
                if sub_idx >= 0:
                    window = _centered_snippet(snippet, sub_idx, len(simp_pat), map_b, max_len=160)
                    _record(para_num, char_start, 0.80, window)

    ranked = sorted(best_by_para.items(), key=lambda kv: kv[1][0], reverse=True)
    return [
        _format_suggestion(text, para_num, char_start, include_locations)
        for para_num, (_score, char_start, text) in ranked[:max_items]
    ]


def find_unique_line_span(
    content: str,
    anchor: str,
    *,
    ignore_punct_whitespace: bool = True,
    min_score: float = 0.9,
    min_gap: float = 0.08,
) -> tuple[int, int, float] | None:
    """Find a unique best-matching paragraph span for anchor.

    This function finds a single, unique paragraph that best matches the anchor,
    with confidence scoring to ensure it's not ambiguous.

    这是 insert_after/insert_before 在 exact/fuzzy/approximate 全部失败后的
    第三级兜底，命中的是「最像的整段」而非逐字原文，因此把置信度一并返回，
    让调用方把兜底性质写进 applied_edits，模型才能判断要不要换更精确的锚点。

    Args:
        content: The content to search
        anchor: The anchor text to match
        ignore_punct_whitespace: If True, ignore punctuation/whitespace
        min_score: Minimum similarity score required
        min_gap: Minimum gap between best and second-best scores

    Returns:
        (start, end, score) tuple in original content if confident, otherwise None
    """
    norm_anchor, _ = normalize_for_fuzzy_match(
        anchor,
        ignore_punct_whitespace=ignore_punct_whitespace,
    )
    if not norm_anchor:
        return None

    blocks = _paragraph_blocks(content)
    if not blocks:
        return None

    # Any block scoring strictly below (min_score - min_gap) can neither qualify as best
    # (>= min_score) nor disqualify a qualifying best via ambiguity gap (best - second < min_gap).
    gate = max(0.0, min_score - min_gap)
    deadline = time.monotonic() + _UNIQUE_LINE_MAX_SECONDS
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(norm_anchor)

    scored: list[tuple[float, str]] = []
    for idx, b in enumerate(blocks):
        if (idx & 0xF) == 0 and time.monotonic() > deadline:
            return None
        norm_b, _ = normalize_for_fuzzy_match(
            b,
            ignore_punct_whitespace=ignore_punct_whitespace,
        )
        if not norm_b:
            continue
        if (norm_anchor in norm_b or norm_b in norm_anchor) and _length_ratio_ok(
            norm_anchor, norm_b
        ):
            score = 0.999
        else:
            matcher.set_seq1(norm_b)
            if matcher.real_quick_ratio() < gate or matcher.quick_ratio() < gate:
                continue
            score = matcher.ratio()
            if score < gate:
                continue
        scored.append((score, b))

    if not scored:
        return None

    scored.sort(key=lambda x: x[0], reverse=True)
    best_score, best_block = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    if best_score < min_score:
        return None
    if (best_score - second_score) < min_gap:
        return None

    # Ensure it maps to a single occurrence
    idx = content.find(best_block)
    if idx < 0:
        return None
    if content.find(best_block, idx + 1) >= 0:
        return None

    return idx, idx + len(best_block), best_score


__all__ = [
    "DOUBLE_QUOTE_EQUIVALENT_CHARS",
    "SINGLE_QUOTE_EQUIVALENT_CHARS",
    "DASH_EQUIVALENT_CHARS",
    "QUOTE_EQUIVALENT_CHARS",
    "fold_double_quotes",
    "fold_equivalent_punctuation",
    "has_quote_equivalent_chars",
    "normalize_nfc_with_spans",
    "locate_nfc_equivalent_spans",
    "locate_exact_or_quote_equivalent",
    "normalize_for_fuzzy_match",
    "find_fuzzy_spans",
    "find_approximate_match",
    "build_span_previews",
    "edge_punct_run",
    "extend_span_over_edge_punct",
    "suggest_similar_lines",
    "find_unique_line_span",
]
