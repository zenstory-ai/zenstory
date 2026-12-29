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
  `^(?:${VOLUME_PREFIX}[^第]{0,20}?${WS}*)?([【《「『\\[])?第${WS}*(${NUM})${WS}*(?:[章节節話话場场巻]|回(?!合))([】》」』\\]])?${WS}*[:：、.．]?${WS}*(${ANY}*)$`,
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
// A title with a comma or full stop needs proof, see provenEpisodes.
const PART_PREFIX = `(?:第${NUM}[卷部篇]|卷${NUM})`;
const PART_ONLY_RE = new RegExp(
  `^${PART_PREFIX}(?:${WS}*[:：·\\-—]?${WS}*[^第。，,]{0,30})?$`,
  "u",
);
const EPISODE_RE = new RegExp(
  `^(?:${PART_PREFIX}[^第]{0,20}?${WS}*)?第${WS}*(${NUM})${WS}*集` +
    `(?=$|[${PY_WS_CHARS}:：、.．·\\-—（(【《「『\\[])(?!${ANY}*第${WS}*${NUM}${WS}*[集场場])` +
    `[${PY_WS_CHARS}:：、.．·\\-—]*(${ANY}{0,30})$`,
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

const CN_DIGITS = "零一二三四五六七八九";
const CN_UNITS: Record<string, number> = { 十: 10, 百: 100, 千: 1000, 万: 10000 };
const CN_INTEGER_RE = (() => {
  const digit = "[一二三四五六七八九]";
  const tens = `${digit}十${digit}?`;
  const to99 = `(?:${digit}?十${digit}?|${digit})`;
  const hundreds = `${digit}百(?:零${digit}|${tens})?`;
  const to999 = `(?:${hundreds}|${to99})`;
  const thousands = `${digit}千(?:零${to99}|${hundreds})?`;
  const to9999 = `(?:${thousands}|${to999})`;
  return new RegExp(`^(?:零|${to9999}万(?:零${to999}|${thousands})?|${to9999})$`, "u");
})();
// "一百二" is 120: the last digit counts in the unit below the one before it.
const CN_SPOKEN_RE = /^(?:[零一二三四五六七八九]{0,2}[十百千万])+[零一二三四五六七八九]$/u;

/**
 * Mirrors the server's chinese_num_to_int (cn2an). Only malformed mixtures of
 * several Arabic digits with Chinese units ("10万12") may come out differently.
 */
export function chineseNumber(token: string): number | null {
  const text = token
    .replace(/[０-９]/g, (digit) => String(digit.charCodeAt(0) - 0xff10))
    .replace(/[两兩]/g, "二")
    .replace(/〇/g, "零")
    .replace(/萬/g, "万");
  const arabic = /^(\d+)([十百千万]?)$/u.exec(text);
  if (arabic) return Number(arabic[1]) * (CN_UNITS[arabic[2]] ?? 1);

  let chinese = text
    .replace(/零(?=[十百])/g, "零一")
    .replace(/\d+/g, arabicToChinese)
    .replace(/万零(?=[零一二三四五六七八九]千)/g, "万")
    .replace(/万(?=[零一二三四五六七八九][十百])/g, "万零")
    .replace(/千(?=[零一二三四五六七八九]?十)/g, "千零")
    .replace(/百十/g, "百一十")
    .replace(/零十/g, "零一十");
  if (!CN_INTEGER_RE.test(chinese)) {
    if (/^[零一二三四五六七八九]+$/u.test(chinese)) {
      return Number([...chinese].map((char) => CN_DIGITS.indexOf(char)).join(""));
    }
    if (chinese.length < 3 || !CN_SPOKEN_RE.test(chinese)) return null;
    const unitBelow = { 百: "十", 千: "百", 万: "千" }[chinese[chinese.length - 2]];
    if (!unitBelow) return null;
    chinese += unitBelow;
  }

  let total = 0;
  let unit = 1;
  let myriad = 1;
  [...chinese].reverse().forEach((char, index) => {
    const digit = CN_DIGITS.indexOf(char);
    if (digit >= 0) {
      total += digit * unit;
      return;
    }
    unit = CN_UNITS[char];
    if (unit === 10000) {
      myriad *= unit;
      unit = myriad;
    }
    if (unit < myriad) unit *= myriad;
    if (index === chinese.length - 1) total += unit;
  });
  return total;
}

function arabicToChinese(digits: string): string {
  const chars = [...digits].map((digit) => CN_DIGITS[Number(digit)]);
  if (chars.length === 1 || chars[0] === "零") return chars.join("");
  if (chars.length > 4) return digits; // no numeral mixes five Arabic digits with Chinese ones
  return chars
    .map((char, index) => (char === "零" ? char : char + ["", "十", "百", "千"][chars.length - 1 - index]))
    .join("")
    .replace(/零+/g, "零")
    .replace(/零$/, "");
}

/** A "第N集" line; `proven` ones are episode lines, the others may be sentences. */
interface EpisodeLine {
  index: number;
  number: number | null;
  /** The episode named, however its number is written (1 / 01 / １ / 一). */
  key: number | string;
  title: string;
  proven: boolean;
  hasText: boolean;
}

function episodeLine(index: number, line: string): EpisodeLine | null {
  if (!line.includes("集") || countCharacters(line) > MAX_RAW_HEADING_LENGTH) return null;
  const normalized = normalizeHeadingLine(line);
  const match = countCharacters(normalized) <= MAX_HEADING_LENGTH ? EPISODE_RE.exec(normalized) : null;
  if (!match) return null;
  const number = chineseNumber(match[1]);
  const title = pyStrip(match[2]);
  const proven = headingCandidate(line) !== null && !/[。，,]/.test(title);
  return { index, number, key: number ?? match[1], title, proven, hasText: false };
}

function countsUp(lines: EpisodeLine[], first: number): boolean {
  return lines.every((line, offset) => line.number === first + offset);
}

/**
 * Mirrors the server's _proven_episodes: drops the lines with a comma or full
 * stop that may just as well be sentences. They are episodes when they supply
 * exactly the numbers missing between two episodes or before the first one;
 * after the last one only with another such title, or the same one earlier.
 */
function provenEpisodes(episodes: EpisodeLine[]): EpisodeLine[] {
  if (!episodes.some((episode) => episode.proven)) return [];
  let previous: number | null = 0;
  let inList = false; // The previous proven line has no text of its own.
  let unproven: EpisodeLine[] = [];
  let filled = false;
  for (const episode of episodes) {
    if (!episode.proven) {
      unproven.push(episode);
      continue;
    }
    const { number } = episode;
    if (number !== null && previous !== null && (number !== previous || inList)) {
      const first: number = number > previous ? previous + 1 : 1;
      // "第2集 完" with no text of its own may close the episode it names.
      for (const last of episode.hasText ? [number - 1] : [number, number - 1]) {
        const gap = unproven.filter((line) => line.number !== null && line.number >= first && line.number <= last);
        if (gap.length > 0 && gap.length === last - first + 1 && countsUp(gap, first)) {
          gap.forEach((line) => { line.proven = true; });
          filled = true;
          break;
        }
      }
    }
    previous = number;
    inList = !episode.hasText;
    unproven = [];
  }

  if (unproven.length > 0 && previous !== null && countsUp(unproven, previous + 1)) {
    const earlier = episodes.slice(0, -unproven.length);
    const named = unproven.some((line) => earlier.some((other) => other.key === line.key && other.title === line.title));
    if (filled || named) unproven.forEach((line) => { line.proven = true; });
  }

  const kept: EpisodeLine[] = [];
  for (const episode of episodes) {
    if (episode.proven) kept.push(episode);
    else if (kept.length > 0) kept[kept.length - 1].hasText = true;
  }
  return kept;
}

/** Mirrors the server's _episode_headings: screenplays whose only headings are episode lines. */
function episodeStartLines(lines: string[]): ChapterStarts | null {
  const candidates: EpisodeLine[] = [];
  const partLines = new Set<number>();
  lines.forEach((rawLine, index) => {
    const line = pyStrip(rawLine);
    if (!line) return;
    const episode = episodeLine(index, line);
    if (episode) {
      candidates.push(episode);
    } else if (PART_ONLY_RE.test(headingCandidate(line) ?? "")) {
      partLines.add(index);
    } else if (candidates.length > 0) {
      candidates[candidates.length - 1].hasText = true;
    }
  });
  const episodes = provenEpisodes(candidates);

  const headings = new Set<number>();
  let listed: Array<number | string> = [];
  episodes.forEach((episode, position) => {
    if (!episode.hasText) {
      listed.push(episode.key);
      return;
    }
    const following = episodes[position + 1]?.key;
    if (listed.includes(episode.key) || following === undefined || !listed.includes(following)) {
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
 * chapter begins (same rule as the server, which also hands the headings it
 * chose here to the worker, so the kept text splits into exactly these
 * chapters). Untitled front matter stays in the text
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
