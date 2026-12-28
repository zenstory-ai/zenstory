/**
 * Chapter splitting for uploaded novels, ported from
 * apps/server/services/material/novel_text.py (split_novel_text /
 * truncate_novel_text). The server stays the source of truth (it splits and
 * cuts the uploaded file itself): the browser uses this only to pre-check the
 * characters a free trial covers and to tell the author how many chapters it
 * splits. Keep the heading rules in sync.
 *
 * Python's whitespace (str.strip, re \s) and "." differ from JavaScript's, so
 * the patterns below spell them out: PY_WS is str.isspace(), and "[^\n]"
 * stands for Python's "." (lines never contain "\n").
 */

// Chapters shorter than this are merged into a neighbour.
const MIN_CHAPTER_LENGTH = 100;
// Headingless short stories up to this length are accepted as a single piece.
export const SINGLE_PIECE_MAX_CHARACTERS = 30_000;
// A heading is a short line; allow a slightly wider raw budget for decorative wrappers.
const MAX_HEADING_LENGTH = 40;
const MAX_RAW_HEADING_LENGTH = 60;
const SENTENCE_ENDINGS = ["。", "，", ",", "；", ";"];

// Python str.isspace(): no U+FEFF (JS trim strips it), plus \x1c-\x1f and U+0085.
const PY_WS_CHARS =
  "\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const WS = `[${PY_WS_CHARS}]`;
const ANY = "[^\\n]";
const LEADING_WS_RE = new RegExp(`^${WS}+`, "u");
const TRAILING_WS_RE = new RegExp(`${WS}+$`, "u");

// Decorative markers/wrappers emitted by Chinese TXT/e-book exporters and Markdown.
// Intentionally excludes U+FEFF and dialogue quotes (“”‘’"').
const DECORATIVE_WRAPPER_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ["**", "**"],
  ["__", "__"],
  ["【", "】"],
  ["《", "》"],
  ["「", "」"],
  ["『", "』"],
  ["[", "]"],
];
const LEADING_DECORATIVE_RE = new RegExp(
  `^(?:§+|#+|[*☆★◆◇●○■□▲△▼▽▶▸※•·\\-—_=~>]+(?:[、.．])?)${WS}*`,
  "u",
);
const TRAILING_DECORATIVE_RE = new RegExp(
  `(?:${WS}*[§#*☆★◆◇●○■□▲△▼▽▶▸※•·\\-—_=~>]{2,}|${WS}+[§#*☆★◆◇●○■□▲△▼▽▶▸※•·=]+|${WS}*[§☆★◆◇●○■□▲△▼▽▶▸※•·]+)$`,
  "u",
);
const ZHENGWEN_PREFIX_RE = new RegExp(`^正文[${PY_WS_CHARS}:：、.．·\\-—]+`, "u");

/** Python's str.strip() / str.rstrip(). */
export function pyStrip(text: string): string {
  return text.replace(LEADING_WS_RE, "").replace(TRAILING_WS_RE, "");
}
function pyRstrip(text: string): string {
  return text.replace(TRAILING_WS_RE, "");
}

const NUM = "[零〇一二两兩三四五六七八九十百千万萬0-9０-９]+";
const VOLUME_PREFIX = `(?:第${NUM}[卷部集篇]|卷${NUM})`;

const BRACKET_PAIRS: Record<string, string> = {
  "【": "】",
  "《": "》",
  "「": "」",
  "『": "』",
  "[": "]",
};

const CHINESE_CHAPTER_RE = new RegExp(
  `^(?:${VOLUME_PREFIX}[^第]{0,20}?${WS}*)?([【《「『\\[])?第(${NUM})(?:[章节節話话場场巻]|回(?!合))([】》」』\\]])?${WS}*[:：、.．]?${WS}*(${ANY}*)$`,
  "u",
);
const KOREAN_CHAPTER_RE = new RegExp(
  `^제?${WS}*(\\p{Nd}{1,4})${WS}*(?:장|화|회)(?![\\p{L}\\p{N}_])${WS}*[:：.\\-—]?${WS}*(${ANY}*)$`,
  "u",
);
const VOLUME_ONLY_RE = new RegExp(
  `^${VOLUME_PREFIX}(?:${WS}*[:：·\\-—]?${WS}*[^第。，,]{0,30})?$`,
  "u",
);
// Episode lines of a screenplay: volumes, unless the text has no other heading.
const PART_PREFIX = `(?:第${NUM}[卷部篇]|卷${NUM})`;
const PART_ONLY_RE = new RegExp(
  `^${PART_PREFIX}(?:${WS}*[:：·\\-—]?${WS}*[^第。，,]{0,30})?$`,
  "u",
);
const EPISODE_RE = new RegExp(
  `^(?:${PART_PREFIX}[^第]{0,20}?${WS}*)?第${WS}*(${NUM})${WS}*集` +
    `(?=$|[${PY_WS_CHARS}:：、.．·\\-—（(【《「『\\[])(?!${ANY}*第${WS}*${NUM}${WS}*[集场場])` +
    `[${PY_WS_CHARS}:：、.．·\\-—]*[^。，,]{0,30}$`,
  "u",
);
const ENGLISH_NUMBER_WORDS = [
  "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
  "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
  "eighteen", "nineteen", "twenty",
];
// Multilingual chapter/episode headings synced with apps/server/services/material/novel_text.py.
const MULTILINGUAL_CHAPTER_KEYWORDS = [
  "chapter", "episode", "bab", "bagian", "cap[íi]tulo", "epis[óo]dio",
  "глава", "эпизод", "серия", "chương", "chuong", "t[ậa]p", "chapitre", "[ée]pisode",
  "kapitel", "capitolo", "rozdzia[łl]", "الفصل", "فصل", "الحلقة", "حلقة", "অধ্যায়", "পর্ব", "باب", "قسط",
];
// Python's \b and \d are Unicode-aware; spell that out for JavaScript.
const ENGLISH_CHAPTER_RE = new RegExp(
  `^(?:${MULTILINGUAL_CHAPTER_KEYWORDS.join("|")})${WS}+(\\p{Nd}{1,4}|[ivxlcdm]+|${ENGLISH_NUMBER_WORDS.join("|")})(?![\\p{L}\\p{N}_])` +
    `${WS}*[:：.\\-—]?${WS}*(${ANY}*)$`,
  "iu",
);
const NUMBERED_RE = new RegExp(`^(\\p{Nd}{1,4})[.、．]${WS}*([^\\p{Nd}.．]${ANY}*)?$`, "u");
const CN_NUMBERED_RE = new RegExp(
  `^((?:[一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九]))[、.．]${WS}*(${ANY}*)$`,
  "u",
);
const BARE_NUMERIC_RE = /^(\d{1,3})$/;
const POV_HEADER_RE = /^【[^】]{1,20}视角(?:[（(][^）)】]{1,16}[）)])?】$/u;
const SPECIAL_WORDS = [
  "楔子", "序章", "序言", "序幕", "引子", "引言", "前言", "序",
  "尾声", "尾聲", "后记", "後記", "终章", "終章", "番外",
];
const SPECIAL_RE = new RegExp(
  `^(${SPECIAL_WORDS.join("|")})(?:$|(?=[${PY_WS_CHARS}:：·\\-—篇零一二三四五六七八九十0-9]))${WS}*[:：·\\-—]?${WS}*(${ANY}*)$`,
  "u",
);

const SURROGATE_PAIR_RE = /[\uD800-\uDBFF][\uDC00-\uDFFF]/g;

/** Characters counted the way the server counts them (code points). */
export function countCharacters(text: string): number {
  const pairs = text.match(SURROGATE_PAIR_RE);
  return text.length - (pairs ? pairs.length : 0);
}

function endsWithSentenceEnding(line: string): boolean {
  return SENTENCE_ENDINGS.some((ending) => line.endsWith(ending));
}

function normalizeHeadingLine(line: string): string {
  let current = line;
  while (current) {
    let unwrapped = false;
    for (const [open, close] of DECORATIVE_WRAPPER_PAIRS) {
      if (
        current.startsWith(open) &&
        current.endsWith(close) &&
        current.length > open.length + close.length
      ) {
        const inner = current.slice(open.length, -close.length);
        if (!inner.includes(close)) {
          current = pyStrip(inner);
          unwrapped = true;
          break;
        }
      }
    }
    if (unwrapped) continue;

    const withoutLeading = pyStrip(current.replace(LEADING_DECORATIVE_RE, ""));
    if (withoutLeading !== current) {
      current = withoutLeading;
      continue;
    }

    const withoutTrailing = pyStrip(current.replace(TRAILING_DECORATIVE_RE, ""));
    if (withoutTrailing !== current) {
      current = withoutTrailing;
      continue;
    }

    const withoutZhengwen = pyStrip(current.replace(ZHENGWEN_PREFIX_RE, ""));
    if (withoutZhengwen !== current) {
      current = withoutZhengwen;
      continue;
    }

    break;
  }
  return current;
}

function headingCandidate(line: string): string | null {
  if (!line || countCharacters(line) > MAX_RAW_HEADING_LENGTH || endsWithSentenceEnding(line)) {
    return null;
  }
  const normalized = normalizeHeadingLine(line);
  if (
    !normalized ||
    countCharacters(normalized) > MAX_HEADING_LENGTH ||
    endsWithSentenceEnding(normalized)
  ) {
    return null;
  }
  return normalized;
}

function matchesChineseChapter(candidate: string): boolean {
  const match = CHINESE_CHAPTER_RE.exec(candidate);
  if (!match) return false;
  const open = match[1];
  const close = match[3];
  if (!open && !close) return true;
  return Boolean(open && close && BRACKET_PAIRS[open] === close);
}

function isHeading(line: string, candidate: string | null): boolean {
  if (POV_HEADER_RE.test(line)) return true;
  if (candidate === null) return false;
  return (
    matchesChineseChapter(candidate) ||
    KOREAN_CHAPTER_RE.test(candidate) ||
    ENGLISH_CHAPTER_RE.test(candidate) ||
    NUMBERED_RE.test(candidate) ||
    CN_NUMBERED_RE.test(candidate) ||
    SPECIAL_RE.test(candidate)
  );
}

function isSequentialNumeric(numbers: number[]): boolean {
  if (numbers.length < 2) return false;
  if (numbers.length === 2) {
    return numbers[0] <= 2 && numbers[1] === numbers[0] + 1;
  }
  if (numbers[0] > 2) return false;
  let prev = numbers[0];
  let hits = 0;
  for (let i = 1; i < numbers.length; i += 1) {
    const num = numbers[i];
    if (num === prev + 1) {
      hits += 1;
      prev = num;
    } else if (num > prev && num <= prev + 2) {
      prev = num;
    }
  }
  return hits >= Math.max(2, Math.floor((numbers.length - 1) * 0.6));
}

function finalizeStartLines(rawChapters: RawChapter[], preamble: string[]): ChapterStarts {
  const preambleText = pyStrip(preamble.join("\n"));
  if (preambleText) {
    rawChapters.unshift({ titleLine: "", lines: [preambleText], startLine: 0 });
  }

  const starts: number[] = [];
  let firstIsUntitled = false;
  let carry = "";
  let carryStart: number | null = null;
  for (const raw of rawChapters) {
    let content = pyStrip(raw.lines.join("\n"));
    const startLine: number = carryStart ?? raw.startLine;
    if (carry) {
      content = pyStrip(`${carry}\n\n${content}`);
      carry = "";
      carryStart = null;
    }
    if (countCharacters(content) < MIN_CHAPTER_LENGTH) {
      // Merged into the previous chapter, or carried into the next one.
      if (starts.length === 0) {
        carry = [raw.titleLine, content].filter(Boolean).join("\n");
        carryStart = startLine;
      }
      continue;
    }
    if (starts.length === 0) firstIsUntitled = !raw.titleLine;
    starts.push(startLine);
  }
  // Without any headed entry the book is one piece, which counts as a chapter.
  return { starts, frontMatter: firstIsUntitled && starts.length > 1 ? 1 : 0 };
}

function bareNumericStartLines(lines: string[]): ChapterStarts | null {
  const candidates: Array<{ index: number; num: number }> = [];
  lines.forEach((rawLine, index) => {
    const line = pyStrip(rawLine);
    if (!line) return;
    const candidate = headingCandidate(line);
    if (candidate === null) return;
    const match = BARE_NUMERIC_RE.exec(candidate);
    if (match) {
      candidates.push({ index, num: Number(match[1]) });
    }
  });
  if (!isSequentialNumeric(candidates.map((c) => c.num))) return null;

  return startLinesAtHeadings(lines, new Set(candidates.map((c) => c.index)));
}

/** Mirrors the server's _split_by_episodes: screenplays whose only headings are episode lines. */
function episodeStartLines(lines: string[]): ChapterStarts | null {
  const episodes: Array<{ index: number; token: string; hasText: boolean }> = [];
  const partLines = new Set<number>();
  lines.forEach((rawLine, index) => {
    const line = pyStrip(rawLine);
    if (!line) return;
    const candidate = headingCandidate(line) ?? "";
    const match = EPISODE_RE.exec(candidate);
    if (match) {
      episodes.push({ index, token: match[1], hasText: false });
    } else if (PART_ONLY_RE.test(candidate)) {
      partLines.add(index);
    } else if (episodes.length > 0) {
      episodes[episodes.length - 1].hasText = true;
    }
  });

  const headings = new Set<number>();
  let listed: string[] = [];
  episodes.forEach((episode, position) => {
    if (!episode.hasText) {
      listed.push(episode.token);
      return;
    }
    const following = episodes[position + 1]?.token;
    if (listed.includes(episode.token) || following === undefined || !listed.includes(following)) {
      headings.add(episode.index);
    }
    listed = [];
  });

  return headings.size > 0 ? startLinesAtHeadings(lines, headings, partLines) : null;
}

function startLinesAtHeadings(
  lines: string[],
  headings: ReadonlySet<number>,
  separators: ReadonlySet<number> = new Set(),
): ChapterStarts {
  const preamble: string[] = [];
  const rawChapters: RawChapter[] = [];
  let current: RawChapter | null = null;

  lines.forEach((rawLine, index) => {
    const line = pyStrip(rawLine);
    if (!line) {
      const target = current ? current.lines : preamble;
      if (target.length > 0) target.push("");
      return;
    }
    if (separators.has(index)) return;
    if (headings.has(index)) {
      current = { titleLine: line, lines: [], startLine: index };
      rawChapters.push(current);
      return;
    }
    (current ? current.lines : preamble).push(line);
  });

  return finalizeStartLines(rawChapters, preamble);
}

interface RawChapter {
  titleLine: string;
  lines: string[];
  startLine: number;
}

interface ChapterStarts {
  /** Start line (index into the normalized lines) of every entry of the split. */
  starts: number[];
  /**
   * Leading entries holding only the text before the first heading (title,
   * author, blurb): kept in the split, not counted as chapters. Mirrors the
   * server's front_matter_entries.
   */
  frontMatter: number;
}

function chapterStartLines(lines: string[]): ChapterStarts {
  const preamble: string[] = [];
  const rawChapters: RawChapter[] = [];
  let current: RawChapter | null = null;

  lines.forEach((rawLine, index) => {
    const line = pyStrip(rawLine);
    if (!line) {
      const target = current ? current.lines : preamble;
      if (target.length > 0) target.push("");
      return;
    }
    const candidate = headingCandidate(line);
    if (candidate !== null && VOLUME_ONLY_RE.test(candidate)) {
      return;
    }
    if (!isHeading(line, candidate)) {
      (current ? current.lines : preamble).push(line);
      return;
    }
    current = { titleLine: line, lines: [], startLine: index };
    rawChapters.push(current);
  });

  if (rawChapters.length === 0) {
    const bareStarts = bareNumericStartLines(lines);
    if (bareStarts && bareStarts.starts.length > 0) return bareStarts;
    const episodeStarts = episodeStartLines(lines);
    if (episodeStarts && episodeStarts.starts.length > 0) return episodeStarts;
    const wholeText = pyStrip(preamble.join("\n"));
    const wholeLen = countCharacters(wholeText);
    if (wholeLen >= MIN_CHAPTER_LENGTH && wholeLen <= SINGLE_PIECE_MAX_CHARACTERS) {
      return { starts: [0], frontMatter: 0 };
    }
    return { starts: [], frontMatter: 0 };
  }

  return finalizeStartLines(rawChapters, preamble);
}

function normalizedLines(text: string): string[] {
  return text.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
}

export interface NovelTruncation {
  text: string;
  totalChapters: number;
  keptChapters: number;
  truncated: boolean;
}

/**
 * Keep only the first `maxChapters` chapters, cut on the line where the next
 * chapter begins (same rule as the server, so the server splits the kept
 * text into exactly these chapters). Untitled front matter stays in the text
 * and is left out of both counts.
 */
export function truncateNovelText(text: string, maxChapters: number): NovelTruncation {
  const lines = normalizedLines(text);
  const { starts, frontMatter } = chapterStartLines(lines);
  const total = starts.length - frontMatter;
  if (maxChapters < 1 || total <= maxChapters) {
    return { text: pyRstrip(lines.join("\n")), totalChapters: total, keptChapters: total, truncated: false };
  }
  const keptText = pyRstrip(lines.slice(0, starts[frontMatter + maxChapters]).join("\n"));
  return { text: keptText, totalChapters: total, keptChapters: maxChapters, truncated: true };
}
