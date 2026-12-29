import { describe, expect, it, vi } from "vitest";

vi.mock("../frictionReport", () => ({ reportFriction: vi.fn() }));
vi.mock("../errorHandler", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../errorHandler")>()),
  translateError: (code: string) => `translated:${code}`,
}));

import {
  MATERIALS_UPLOAD_MAX_BYTES,
  MATERIALS_UPLOAD_MAX_CHARACTERS,
  prepareMaterialUpload,
  resolveMaterialUploadErrorMessage,
} from "../materialUploadValidation";
import { ApiError } from "../apiClient";

function createRepeatedGbkFile(charCount: number): File {
  const bytes = new Uint8Array(charCount * 2);
  for (let index = 0; index < bytes.length; index += 2) {
    bytes[index] = 0xd7;
    bytes[index + 1] = 0xd6;
  }

  return new File([bytes], "limit-ok-gbk.txt", { type: "text/plain" });
}

function createRepeatedUtf16LeFile(charCount: number): File {
  const bytes = new Uint8Array(charCount * 2 + 2);
  bytes[0] = 0xff;
  bytes[1] = 0xfe;

  for (let index = 2; index < bytes.length; index += 2) {
    bytes[index] = 0x57;
    bytes[index + 1] = 0x5b;
  }

  return new File([bytes], "limit-ok-utf16.txt", { type: "text/plain" });
}

describe("prepareMaterialUpload character and encoding checks", () => {
  const t = (key: string) => key;

  it("accepts files at the 500k-character limit", async () => {
    const file = new File(
      ["字".repeat(MATERIALS_UPLOAD_MAX_CHARACTERS)],
      "limit-ok.txt",
      { type: "text/plain" },
    );

    await expect(prepareMaterialUpload(file, t)).resolves.toEqual({ error: null, trial: null });
  });

  it("rejects files over the 500k-character limit and says how long the book is", async () => {
    const file = new File(
      ["字".repeat(MATERIALS_UPLOAD_MAX_CHARACTERS + 1)],
      "limit-too-long.txt",
      { type: "text/plain" },
    );
    const translate = vi.fn((key: string, options?: Record<string, unknown>) =>
      options ? `${key}:${String(options.wan)}` : key,
    );

    await expect(prepareMaterialUpload(file, translate)).resolves.toEqual({
      error: "materials:uploadModal.errors.tooManyCharactersCounted:50.0",
    });
  });

  it("accepts gbk files at the 500k-character limit", async () => {
    const file = createRepeatedGbkFile(MATERIALS_UPLOAD_MAX_CHARACTERS);

    await expect(prepareMaterialUpload(file, t)).resolves.toEqual({ error: null, trial: null });
  });

  it("accepts utf-16 files at the 500k-character limit", async () => {
    const file = createRepeatedUtf16LeFile(MATERIALS_UPLOAD_MAX_CHARACTERS);

    await expect(prepareMaterialUpload(file, t)).resolves.toEqual({ error: null, trial: null });
  });
});

describe("prepareMaterialUpload for the free trial", () => {
  const t = (key: string) => key;
  const sentence = "雾港的灯一盏盏亮起来，他把旧信折好放回怀里。";

  function wholeBook(chapters: number, charsPerChapter: number): string {
    const body = sentence.repeat(Math.ceil(charsPerChapter / sentence.length)).slice(0, charsPerChapter);
    return Array.from({ length: chapters }, (_, index) => `第${index + 1}章 雾港\n${body}`).join("\n");
  }

  it("accepts a whole book over 500k characters when its first chapters fit", async () => {
    const text = wholeBook(200, 2_800);
    expect(text.length).toBeGreaterThan(MATERIALS_UPLOAD_MAX_CHARACTERS);
    const file = new File([text], "whole-book.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });

    // The whole file is uploaded; the server cuts it and records 200 chapters.
    expect(prepared).toEqual({ error: null, trial: { totalChapters: 200, keptChapters: 3 } });
  });

  it("does not count untitled front matter as a chapter, but counts its characters", async () => {
    const select = (frontMatter: string) =>
      prepareMaterialUpload(
        new File([`${frontMatter}\n${wholeBook(10, 4_500)}`], "with-blurb.txt", { type: "text/plain" }),
        t,
        { trialMaxChapters: 3, trialMaxCharacters: 15_000 },
      );

    expect(await select("简介".repeat(100))).toEqual({ error: null, trial: { totalChapters: 10, keptChapters: 3 } });
    expect((await select("简介".repeat(1_000))).error).toBe("materials:uploadModal.errors.trialTooManyCharacters");
  });

  it("keeps the 500k-character limit for a paid upload of the same book", async () => {
    const file = new File([wholeBook(200, 2_800)], "whole-book.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t);

    expect(prepared.error).toBe("materials:uploadModal.errors.tooManyCharactersCounted");
  });

  it("applies the limit to the first chapters of a trial", async () => {
    const file = new File([wholeBook(5, 160_000)], "huge-chapters.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 2, trialMaxCharacters: 15_000 });

    expect(prepared.error).toBe("materials:uploadModal.errors.trialTooManyCharacters");
  });

  it("counts the chapters of a GBK book too", async () => {
    const encoded = new Uint8Array([
      // "第1章 甲\n" + 120 x "字" + "\n第2章 乙\n" + 120 x "字", in GBK
      0xb5, 0xda, 0x31, 0xd5, 0xc2, 0x20, 0xbc, 0xd7, 0x0a,
      ...Array.from({ length: 120 }, () => [0xd7, 0xd6]).flat(),
      0x0a, 0xb5, 0xda, 0x32, 0xd5, 0xc2, 0x20, 0xd2, 0xd2, 0x0a,
      ...Array.from({ length: 120 }, () => [0xd7, 0xd6]).flat(),
    ]);
    const file = new File([encoded], "gbk.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 1, trialMaxCharacters: 15_000 });

    expect(prepared).toEqual({ error: null, trial: { totalChapters: 2, keptChapters: 1 } });
  });

  it("recognises decorative-prefixed chapters like §§§第一章 for free-trial pre-check", async () => {
    const body = sentence.repeat(Math.ceil(2_800 / sentence.length)).slice(0, 2_800);
    const text = Array.from({ length: 60 }, (_, index) => `§§§第${index + 1}章 雾港\n${body}`).join("\n");
    const file = new File([text], "decorated-book.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });

    expect(prepared).toEqual({ error: null, trial: { totalChapters: 60, keptChapters: 3 } });
  });

  it("refuses a trial upload with an oversized chapter over 20k chars instead of sub-splitting it", async () => {
    const file = new File([wholeBook(3, 25_000)], "oversized-trial.txt", { type: "text/plain" });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });

    expect(prepared.error).toBe("materials:uploadModal.errors.trialTooManyCharacters");
  });

  it("rejects an 18k headingless short story on trial and lets >30k headingless reach server no-chapters error", async () => {
    const tooLongShort = new File(["无标题短篇正文。".repeat(2_300)], "short-18k.txt", { type: "text/plain" });
    const prepared18k = await prepareMaterialUpload(tooLongShort, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });
    expect(prepared18k.error).toBe("materials:uploadModal.errors.trialTooManyCharacters");

    const hugeHeadingless = new File(["无标题超长正文。".repeat(4_500)], "plain-36k.txt", { type: "text/plain" });
    const prepared36k = await prepareMaterialUpload(hugeHeadingless, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });
    expect(prepared36k.error).toBeNull();
    expect(prepared36k.trial).toBeNull();
  });

  it("points a trial author at the first chapters when the file is over 20MB", async () => {
    const file = new File(["x"], "big.txt", { type: "text/plain" });
    Object.defineProperty(file, "size", { value: MATERIALS_UPLOAD_MAX_BYTES + 1 });

    const prepared = await prepareMaterialUpload(file, t, { trialMaxChapters: 3, trialMaxCharacters: 15_000 });

    expect(prepared.error).toBe("materials:uploadModal.errors.trialTooLarge");
  });
});

describe("material upload size limit", () => {
  const t = (key: string) => key;

  it("matches the backend 20MB limit", () => {
    expect(MATERIALS_UPLOAD_MAX_BYTES).toBe(20 * 1024 * 1024);
  });

  it("rejects files over 20MB before reading them", async () => {
    const file = new File(["x"], "big.txt", { type: "text/plain" });
    Object.defineProperty(file, "size", { value: MATERIALS_UPLOAD_MAX_BYTES + 1 });

    await expect(prepareMaterialUpload(file, t)).resolves.toEqual({
      error: "materials:uploadModal.errors.tooLarge",
    });
  });
});

describe("resolveMaterialUploadErrorMessage", () => {
  const t = (key: string) => key;

  it.each([
    "ERR_MATERIAL_NO_CHAPTERS",
    "ERR_MATERIAL_TOO_MANY_CHAPTERS",
    "ERR_FILE_ENCODING_UNSUPPORTED",
    "ERR_RATE_LIMIT_EXCEEDED",
    "ERR_QUOTA_EXCEEDED",
  ])("translates ApiError code %s instead of leaking raw ERR_* tokens", (code) => {
    expect(
      resolveMaterialUploadErrorMessage(new ApiError(400, code), t, "fallback"),
    ).toBe(`translated:${code}`);
  });

  it("falls back to fallback message on non-JSON gateway ApiError without errorCode", () => {
    expect(
      resolveMaterialUploadErrorMessage(new ApiError(502, "API error: 502"), t, "materials:uploadError"),
    ).toBe("materials:uploadError");
  });

  it("maps backend over-limit errors to materials-specific copy", () => {
    const error = new ApiError(400, "ERR_FILE_CONTENT_TOO_LONG");

    expect(
      resolveMaterialUploadErrorMessage(
        error,
        t,
        "materials:uploadError",
      ),
    ).toBe("materials:uploadModal.errors.tooManyCharacters");
  });

  it("uses the counted size the backend sends with an over-limit rejection", () => {
    const translate = (key: string, options?: Record<string, unknown>) =>
      options ? `${key}:${String(options.wan)}:${String(options.chapters)}` : key;
    const trialError = new ApiError(400, "ERR_FILE_CONTENT_TOO_LONG", {
      char_count: 312_000,
      limit: 300_000,
      trial_chapters: 20,
    });

    expect(resolveMaterialUploadErrorMessage(trialError, translate, "fallback")).toBe(
      "materials:uploadModal.errors.trialTooManyCharacters:31.2:20",
    );
  });
});
