/**
 * Unicode-aware word counting and text inspection utilities for multilingual manuscripts.
 */

/**
 * Scripts counted per character (Han ideographs and Japanese Hiragana/Katakana).
 * Korean Hangul is space-delimited (eojeol) and is therefore counted by word runs.
 */
export const CJK_CHAR_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/gu;

/**
 * Word runs for all non-CJK alphabetic/syllabic scripts (Latin including extended
 * diacritics for pl/vi/pt/es/fr/id/en, Cyrillic for ru, Arabic, Hangul for ko,
 * Greek, Devanagari, etc.), keeping combining marks attached to their base letter.
 */
export const NON_CJK_WORD_RE = /\p{L}[\p{L}\p{M}]*/gu;

function countWordsUnicodeFallback(content: string): number {
  const normalized = content.normalize('NFC');
  const cjkChars = (normalized.match(CJK_CHAR_RE) || []).length;
  const withoutCjk = normalized.replace(CJK_CHAR_RE, ' ');
  const nonCjkWords = (withoutCjk.match(NON_CJK_WORD_RE) || []).length;
  return cjkChars + nonCjkWords;
}

/**
 * Count words in a document across CJK and Unicode alphabetic scripts.
 *
 * Counting methodology:
 * - Han ideographs and Hiragana/Katakana: each character = 1 word
 * - All other alphabetic/syllabic scripts (en, id, pt, es, fr, pl, vi, ru, ar, ko, …):
 *   each contiguous letter/combining-mark run = 1 word (diacritics do not split words)
 * - Numbers and punctuation/symbols are not counted
 *
 * Uses a zero-allocation single-pass BMP fast path for common CJK + ASCII text
 * (verified bit-exact against the Unicode regex across all 63,488 BMP codepoints)
 * and falls back to exact NFC Unicode regex counting if any other script,
 * combining mark, or astral codepoint appears.
 *
 * @param content - Document content to count words in
 * @returns Total word count
 */
export function countWords(content: string): number {
  if (!content) return 0;

  let count = 0;
  let inAsciiWord = false;
  const len = content.length;

  for (let i = 0; i < len; i += 1) {
    const cp = content.charCodeAt(i);
    if (
      (cp >= 0x4E00 && cp <= 0x9FFF) ||
      (cp >= 0x3400 && cp <= 0x4DBF) ||
      (cp >= 0x3041 && cp <= 0x3096) ||
      (cp >= 0x309D && cp <= 0x309F) ||
      (cp >= 0x30A1 && cp <= 0x30FA) ||
      (cp >= 0x30FD && cp <= 0x30FF)
    ) {
      count += 1;
      inAsciiWord = false;
    } else if ((cp >= 0x41 && cp <= 0x5A) || (cp >= 0x61 && cp <= 0x7A)) {
      if (!inAsciiWord) {
        count += 1;
        inAsciiWord = true;
      }
    } else if (
      cp <= 0x40 ||
      (cp >= 0x5B && cp <= 0x60) ||
      (cp >= 0x7B && cp <= 0x7F) ||
      (cp >= 0x3000 && cp <= 0x3004) ||
      (cp >= 0x3008 && cp <= 0x3020) ||
      (cp >= 0xFF01 && cp <= 0xFF20) ||
      (cp >= 0xFF3B && cp <= 0xFF40) ||
      (cp >= 0xFF5B && cp <= 0xFF65)
    ) {
      inAsciiWord = false;
    } else {
      return countWordsUnicodeFallback(content);
    }
  }

  return count;
}

/**
 * Count non-empty lines (paragraphs) in a single zero-allocation pass.
 * Equivalent to `content.split('\n').filter((line) => line.trim()).length`.
 */
export function countParagraphs(content: string): number {
  if (!content) return 0;
  let count = 0;
  let lineHasNonWhitespace = false;
  const len = content.length;

  for (let i = 0; i < len; i += 1) {
    const cp = content.charCodeAt(i);
    if (cp === 0x0A) {
      if (lineHasNonWhitespace) {
        count += 1;
        lineHasNonWhitespace = false;
      }
    } else if (!lineHasNonWhitespace) {
      if (
        cp > 0x20 &&
        cp !== 0x00A0 &&
        cp !== 0x1680 &&
        (cp < 0x2000 || cp > 0x200A) &&
        cp !== 0x2028 &&
        cp !== 0x2029 &&
        cp !== 0x202F &&
        cp !== 0x205F &&
        cp !== 0x3000 &&
        cp !== 0xFEFF
      ) {
        lineHasNonWhitespace = true;
      }
    }
  }

  if (lineHasNonWhitespace) {
    count += 1;
  }
  return count;
}

/**
 * O(1) best-case check for whether `content` contains at least one non-whitespace
 * character without allocating a trimmed copy of a 50k-character manuscript.
 */
export function hasNonWhitespace(content: string): boolean {
  const len = content.length;
  for (let i = 0; i < len; i += 1) {
    const cp = content.charCodeAt(i);
    if (
      cp > 0x20 &&
      cp !== 0x00A0 &&
      cp !== 0x1680 &&
      (cp < 0x2000 || cp > 0x200A) &&
      cp !== 0x2028 &&
      cp !== 0x2029 &&
      cp !== 0x202F &&
      cp !== 0x205F &&
      cp !== 0x3000 &&
      cp !== 0xFEFF
    ) {
      return true;
    }
  }
  return false;
}
