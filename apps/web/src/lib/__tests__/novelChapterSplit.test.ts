import { describe, expect, it } from "vitest";
import { chineseNumber, countCharacters, SINGLE_PIECE_MAX_CHARACTERS, truncateNovelText } from "../novelChapterSplit";

// Same fixtures as apps/server/tests/test_services/test_novel_text.py: the
// browser must cut a book where the server's splitter would.
const BODY = "他推开门，院子里的雪已经积了半尺深，远处传来钟声。".repeat(6);

function chapterCount(text: string): number {
  return truncateNovelText(text, Number.MAX_SAFE_INTEGER).totalChapters;
}

describe("truncateNovelText", () => {
  it("cuts on the heading of the next chapter, keeping short chapters merged into the last kept one", () => {
    const text = [
      BODY, // front matter: becomes 序章, not counted
      "第一卷 风起",
      "第一章 开始",
      BODY,
      "第二章 请假条",
      "今天停更一天", // short: merged into 第一章
      "第三章 继续",
      BODY,
      "第四章 远行",
      BODY,
      "第二卷 云涌", // volume line right before the cut
      "第五章 归来",
      BODY,
    ].join("\r\n");

    const kept = truncateNovelText(text, 3);

    expect(kept).toMatchObject({ totalChapters: 4, keptChapters: 3, truncated: true });
    expect(kept.text).toContain("第四章 远行");
    expect(kept.text).toContain("今天停更一天");
    expect(kept.text).not.toContain("第五章");
    expect(chapterCount(kept.text)).toBe(3);
  });

  // Same cases as FRONT_MATTER_CASES in the server's test_novel_text.py.
  const three = `第一章 甲\n${BODY}\n第二章 乙\n${BODY}\n第三章 丙\n${BODY}`;
  it.each([
    ["front matter", `${BODY}\n${three}\n第四章 丁\n${BODY}`, 4, 3, "第四章"],
    ["front matter and exactly three chapters", `${BODY}\n${three}`, 3, 3, null],
    ["front matter and a shorter book", `${BODY}\n第一章 甲\n${BODY}`, 1, 1, null],
    ["short front matter merging forward", `书名\n作者\n${three}\n第四章 丁\n${BODY}`, 4, 3, "第四章"],
    ["a written prologue", `序章\n${BODY}\n${three}`, 4, 3, "第三章"],
    ["an unrecognised heading", `Prologue\n${BODY}\nChapter 1\n${BODY}\nChapter 2\n${BODY}`, 2, 2, null],
    ["front matter before a written prologue", `${BODY}\n楔子\n${BODY}\n${three}`, 4, 3, "第三章"],
    ["bare numeric headings", `${BODY}\n1\n${BODY}\n2\n${BODY}\n3\n${BODY}\n4\n${BODY}`, 4, 3, "\n4"],
    ["no headings", BODY, 1, 1, null],
    ["only front matter long enough", `${BODY}\n第一章 请假条\n今天停更一天`, 1, 1, null],
  ])("does not count untitled front matter as a chapter: %s", (_name, text, total, keptCount, firstCut) => {
    const kept = truncateNovelText(text, 3);

    expect(kept).toMatchObject({ totalChapters: total, keptChapters: keptCount, truncated: firstCut !== null });
    expect(kept.text).toBe(firstCut === null ? text : text.slice(0, text.lastIndexOf(firstCut)).trimEnd());
    expect(chapterCount(kept.text)).toBe(keptCount);
  });

  // Same cases as EPISODE_CASES in the server's test_novel_text.py.
  const cast = "人物小传：林晚，二十五岁，外冷内热，回城只为查清当年的真相。".repeat(5);
  const episodes = `第1集 重逢\n${BODY}\n第2集 真相\n${BODY}\n第3集 远行\n${BODY}\n第4集 归来\n${BODY}`;
  const contents = "第1集 重逢\n第2集 真相\n第3集 远行\n第4集 归来";
  it.each<[string, string, number, string | null]>([
    ["titled", episodes, 4, "第4集"],
    ["spaced and decorated", `第 1 集\n${BODY}\n第\u3000二\u3000集：真相\n${BODY}\n【第3集】\n${BODY}\n### 第４集（上）\n${BODY}`, 4, "### 第４集"],
    ["spaced chapters", `第 1 章 重逢\n${BODY}\n第\u3000二\u3000章：真相\n${BODY}`, 2, null],
    ["title starting with an ordinal", `第1集 第一次见面\n${BODY}\n第2集 第二天\n${BODY}`, 2, null],
    ["front matter", `${cast}\n${episodes}`, 4, "第4集"],
    ["short episode merges", `第1集 重逢\n${BODY}\n第2集 预告\n下集更精彩\n第3集 远行\n${BODY}`, 2, null],
    ["end marks", `第1集 重逢\n${BODY}\n第1集 完\n第2集 真相\n${BODY}\n第2集完\n第3集 远行\n${BODY}`, 3, null],
    ["parts stay volumes", `第一部 旧城\n第1集 重逢\n${BODY}\n第一卷\n第2集 真相\n${BODY}\n第二部 第3集 远行\n${BODY}`, 3, null],
    ["repeated number", `第1集 重逢\n${BODY}\n第1集 重逢\n${BODY}\n第2集 真相\n${BODY}`, 3, null],
    ["contents", `目录\n${contents}\n\n${episodes}`, 4, "第4集"],
    ["contents then cast", `${contents}\n${cast}\n${episodes}`, 4, "第4集"],
    ["contents with other numerals", `第一集 重逢\n第０２集 真相\n第３集 远行\n第四集 归来\n${cast}\n${episodes}`, 4, "第4集"],
    ["comma titles", `第1集 重逢\n${BODY}\n第二集 风起，云涌\n${BODY}\n第3集：她走了。\n${BODY}\n第4集 归来\n${BODY}`, 4, "第4集"],
    ["comma in the first title", `第1集 雾港，旧信\n${BODY}\n第2集 真相\n${BODY}`, 2, null],
    ["comma in the last title, like another", `第1集 雾港，旧信\n${BODY}\n第2集 真相\n${BODY}\n第3集 远行，归来\n${BODY}`, 3, null],
    ["comma titles with contents", `第1集 雾港，旧信\n第2集 真相\n第3集 远行，归来\n\n第1集 雾港，旧信\n${BODY}\n第2集 真相\n${BODY}\n第3集 远行，归来\n${BODY}`, 3, null],
    ["comma in the last title, named by the contents", `第1集 重逢\n第2集 真相\n第3集 远行，归来\n\n第1集 重逢\n${BODY}\n第2集 真相\n${BODY}\n第3集 远行，归来\n${BODY}`, 3, null],
    ["comma title with end mark", `第1集 重逢\n${BODY}\n第2集 风起，云涌\n${BODY}\n第2集 完\n第3集 远行\n${BODY}`, 3, null],
    ...["第一集 他看完了，没有说话", "第2集 他看完了，没有说话", "第3集 他看完了，没有说话。"].map(
      (line): [string, string, number, null] => [
        `between episodes: ${line}`, `第1集 重逢\n${BODY}\n${line}\n${BODY}\n第2集 真相\n${BODY}\n第4集 归来\n${BODY}`, 3, null,
      ],
    ),
    ["two lines for one gap", `第1集 重逢\n${BODY}\n第2集 他看完了，没有说话\n${BODY}\n第2集 风起，云涌\n${BODY}\n第3集 远行\n${BODY}`, 2, null],
    ["nothing proves the last one", `第1集 重逢\n${BODY}\n第2集 真相\n${BODY}\n第3集 他看完了，没有说话\n${BODY}`, 2, null],
    ["only comma titles", `第1集 雾港，旧信\n${BODY}\n第2集 风起，云涌\n${BODY}`, 1, null],
    ["chapters win", `第1集 旧城\n第一章 重逢\n${BODY}\n第二章 真相\n${BODY}\n第2集 新城\n第三章 远行\n${BODY}`, 3, null],
    ["bare numeric wins", `第1集\n1\n${BODY}\n2\n${BODY}\n第2集\n3\n${BODY}`, 3, null],
    ["volumes only", `第一卷 旧城\n${BODY}\n第二部 新城\n${BODY}`, 1, null],
    ...[
      "第三集团军连夜出发", "第一集里他始终没有露面", "第一集、第二集他都看过", "第1集-第3集 剧情梗概",
      "第一集 他看完了，没有说话", "“第一集”", "第一集？",
    ].map((line): [string, string, number, null] => [line, `${BODY}\n${line}\n${BODY}`, 1, null]),
  ])("counts episode lines as chapters only without other headings: %s", (_name, text, total, firstCut) => {
    const kept = truncateNovelText(text, 3);

    expect(kept).toMatchObject({ totalChapters: total, keptChapters: Math.min(total, 3) });
    expect(kept.text).toBe(firstCut === null ? text : text.slice(0, text.lastIndexOf(firstCut)).trimEnd());
  });

  // The first three episodes alone would pass for scenes 1, 2, 3; the server
  // hands the headings chosen here to the worker with the kept text.
  it("counts episodes when the scene numbers restart in each of them", () => {
    const scenes = [3, 1, 1, 1, 1].map(
      (count, index) =>
        `第${index + 1}集\n${Array.from({ length: count }, (_unused, scene) => `${scene + 1}\n${BODY}`).join("\n")}`,
    );

    expect(truncateNovelText(scenes.join("\n"), 3)).toEqual({
      text: scenes.slice(0, 3).join("\n"), totalChapters: 5, keptChapters: 3, truncated: true,
    });
  });

  it.each<[string, number | null]>([
    ["0１", 1], ["〇", 0], ["十", 10], ["十二", 12], ["二十", 20], ["一百零五", 105], ["一百二", 120], ["两千三百", 2300],
    ["三萬零一十", 30010], ["二〇一", 201], ["1十2", 12], ["一百05", 105], ["十百", null], ["百二", null],
  ])("reads the numeral %s like the server", (token, value) => {
    expect(chineseNumber(token)).toBe(value);
  });

  it("leaves books within the limit untouched", () => {
    const text = `第一章 开始\n${BODY}\n第二章 继续\n${BODY}`;

    expect(truncateNovelText(text, 20)).toEqual({
      text,
      totalChapters: 2,
      keptChapters: 2,
      truncated: false,
    });
    expect(truncateNovelText(BODY, 20).totalChapters).toBe(1);
    expect(truncateNovelText("太短了", 20).totalChapters).toBe(0);
    const oversizedPlain = "正文内容。".repeat(Math.floor(SINGLE_PIECE_MAX_CHARACTERS / 5) + 10);
    expect(truncateNovelText(oversizedPlain, 3).totalChapters).toBe(0);
  });

  it("supports short-story chinese numeral, sequential bare numeric, and POV headings", () => {
    expect(chapterCount(`一、开局\n${BODY}\n二、反转\n${BODY}\n【男主视角】\n${BODY}`)).toBe(3);
    expect(chapterCount(`1\n${BODY}\n2\n${BODY}\n3\n${BODY}`)).toBe(3);
    expect(chapterCount(`${BODY}\n2026\n${BODY}\n500\n${BODY}`)).toBe(1);
  });

  it.each([
    ["第十回 风雪山神庙"],
    ["第二卷风起 第十二章 归来"],
    ["【第五章】标题"],
    ["《第一章》标题"],
    ["「第一章」标题"],
    ["『第一章』标题"],
    ["[第一章] 标题"],
    ["§§§第一章 标题"],
    ["§§§第一章 标题§§§"],
    ["### 第一章 标题"],
    ["### Chapter 1: The Gate ###"],
    ["☆、第一章 标题"],
    ["◆ 第一章 标题"],
    ["*** 第一章 标题 ***"],
    ["**第一章 标题**"],
    ["__第一章 标题__"],
    ["正文 第一章 标题"],
    ["正文：第12章 归来"],
    ["《第一章 标题》"],
    ["§§§ 正文 第一章 标题 ***"],
    ["Chapter 12: The Gate"],
    ["Chapter One"],
    ["12. 新的开始"],
    ["楔子"],
  ])("recognises the heading %s", (heading) => {
    expect(chapterCount(`${heading}\n${BODY}`)).toBe(1);
  });

  it.each([
    ["3.5亿年前，这片大陆还是一片汪洋"],
    ["2023.10.01 晴"],
    ["第一回合他就输了"],
    ["前言不搭后语"],
    ["第三章的内容他早就背熟了，可是考官偏偏问到了最后一节。"],
    ["“第一章很好看”"],
    ["‘第一章很好看’"],
    ['"Chapter 1 was great"'],
    ["'Chapter 1'"],
    ["【第一章》错配括号"],
    ["【第一章 未闭合"],
    ["*** 第一章的内容他早就背熟了。 ***"],
    ["§§§ " + "第1章 " + "长".repeat(40)],
    ["=".repeat(30) + " 第一章 " + "=".repeat(30)],
  ])("treats %s as body text", (line) => {
    expect(chapterCount(`第一章 开始\n${BODY}\n${line}\n${BODY}`)).toBe(1);
  });

  it("cuts decorative-prefixed chapters and decorative volume separators at the exact boundary", () => {
    const text = [
      "*** 第一卷 风起 ***",
      "§§§第一章 开始",
      BODY,
      "§§§第二章 继续",
      BODY,
      "### 第二卷 云涌 ###",
      "§§§第三章 远行",
      BODY,
      "§§§第四章 归来",
      BODY,
    ].join("\n");

    const kept = truncateNovelText(text, 2);

    expect(kept).toMatchObject({ totalChapters: 4, keptChapters: 2, truncated: true });
    expect(kept.text).toContain("§§§第二章 继续");
    expect(kept.text).not.toContain("§§§第三章 远行");
    expect(chapterCount(kept.text)).toBe(2);
  });

  it("does not sub-split oversized chapters during free-trial truncation", () => {
    const hugeBody = "风雪夜归人，灯火映长街。".repeat(2_000); // 24,000 chars (> 20,000)
    const text = `§§§第一章 巨章\n${hugeBody}\n§§§第二章 后续\n${BODY}`;

    const kept = truncateNovelText(text, 1);

    expect(kept).toMatchObject({ totalChapters: 2, keptChapters: 1, truncated: true });
    expect(countCharacters(kept.text)).toBeGreaterThan(20_000);
    expect(kept.text).not.toContain("§§§第二章 后续");
  });
});

// Same cases as test_heading_whitespace_parity_cases in
// apps/server/tests/test_services/test_novel_text.py: Python's str.strip and
// "." differ from JavaScript's trim and ".".
describe("Python whitespace parity", () => {
  it.each([
    ["﻿第二章 继续", 1],
    ["﻿§§§第二章 继续", 1],
    ["第二章 标 题", 2],
    ["2. 标 题", 2],
    ["\x1c第二章 继续\x1f", 2],
    ["\x1c§§§第二章 继续\x1f", 2],
    ["\x85第二章 继续", 2],
    ["第二章\x85继续", 2],
  ])("splits %j like the server", (middle, expected) => {
    expect(chapterCount(`第一章 开始\n${BODY}\n${middle}\n${BODY}`)).toBe(expected);
  });

  it("does not count stripped control characters toward chapter length", () => {
    const text = `第一章 开始\n${BODY}\n第二章 继续\n${"字".repeat(99)}\x1c\n第三章 末\n${BODY}`;

    expect(chapterCount(text)).toBe(2);
  });

  it("matches server rejection of invalid Chinese numerals and fullwidth bare digits as headings", () => {
    expect(chapterCount(`一一、不是有效章节\n${BODY}\n百十、也不是\n${BODY}`)).toBe(1);
    expect(chapterCount(`１\n${BODY}\n２\n${BODY}`)).toBe(1);
  });
});

describe("countCharacters", () => {
  it("counts code points like the server", () => {
    expect(countCharacters("字𠀀a")).toBe(3);
  });
});
