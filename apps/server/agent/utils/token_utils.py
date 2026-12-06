"""
Token estimation utilities.

Provides unified, zero-dependency token estimation for the agent system using a
language-aware character ratio (~2 chars/token for predominantly-Chinese text,
~4 for Latin).
"""

# Approximate characters per token for Latin text
CHARS_PER_TOKEN = 4


# ---------------------------------------------------------------------------
# CJK detection helpers
# ---------------------------------------------------------------------------

def _cjk_fraction(text: str) -> float:
    """Return the fraction of characters that are CJK codepoints."""
    if not text:
        return 0.0
    cjk_count = sum(
        1
        for ch in text
        if (
            "一" <= ch <= "鿿"  # CJK Unified Ideographs
            or "㐀" <= ch <= "䶿"  # CJK Extension A
            or "\U00020000" <= ch <= "\U0002A6DF"  # CJK Extension B
            or "　" <= ch <= "〿"  # CJK Symbols and Punctuation
            or "＀" <= ch <= "￯"  # Fullwidth / Halfwidth Forms
        )
    )
    return cjk_count / len(text)


def _chars_per_token_for(text: str) -> float:
    """Return the appropriate chars-per-token ratio for the given text."""
    fraction = _cjk_fraction(text)
    # Treat as predominantly Chinese when >40 % of chars are CJK
    if fraction > 0.4:
        return 2.0
    return float(CHARS_PER_TOKEN)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def estimate_text_tokens(text: str) -> int:
    """
    Estimate token count for plain text using a language-aware character ratio
    (~2 chars/token for Chinese-heavy text, ~4 chars/token for Latin text).

    Args:
        text: Text to estimate

    Returns:
        Estimated token count
    """
    if not text:
        return 0

    cpt = _chars_per_token_for(text)
    return max(1, int(len(text) / cpt))
