import { beforeEach, describe, expect, it, vi } from "vitest";

const post = vi.hoisted(() => vi.fn());
vi.mock("../apiClient", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../apiClient")>()),
  api: { post },
}));

import { fileApi } from "../apiModules/fileApi";
import { reportFriction } from "../frictionReport";
import { MATERIALS_UPLOAD_MAX_BYTES, prepareMaterialUpload } from "../materialUploadValidation";
import { TEXT_UPLOAD_MAX_CHARS } from "../textUploadLimits";

const URL = "/api/v1/friction/events";
const t = (key: string) => key;

describe("frictionReport", () => {
  beforeEach(() => {
    post.mockReset();
    post.mockResolvedValue(undefined);
  });

  it.each([
    ["book.TXT", "txt"],
    ["1.还没公开的书名", "other"],
    ["noextension", "none"],
    [".txt", "none"],
  ])("sends only a known extension of %s", async (name, extension) => {
    await reportFriction("material_upload", "ERR_FILE_TYPE_INVALID", new File(["ab"], name));
    expect(post).toHaveBeenCalledWith(URL, {
      surface: "material_upload", code: "ERR_FILE_TYPE_INVALID", extension, bytes: 2,
    });
  });

  it("reports each check of a reference text once", async () => {
    await expect(fileApi.upload("p1", new File(["x"], "a.docx"))).rejects.toMatchObject({ errorCode: "ERR_FILE_TYPE_INVALID" });
    await expect(fileApi.upload("p1", new File([new Uint8Array(8_000_001)], "a.txt"))).rejects.toMatchObject({ errorCode: "ERR_FILE_TOO_LARGE" });
    await expect(fileApi.upload("p1", new File(["a".repeat(TEXT_UPLOAD_MAX_CHARS + 1)], "a.md"))).rejects.toMatchObject({ errorCode: "ERR_FILE_CONTENT_TOO_LONG" });

    expect(post.mock.calls.map(([, body]) => body)).toEqual([
      { surface: "reference_upload", code: "ERR_FILE_TYPE_INVALID", extension: "docx", bytes: 1 },
      { surface: "reference_upload", code: "ERR_FILE_TOO_LARGE", extension: "txt", bytes: 8_000_001, limit: 8_000_000 },
      {
        surface: "reference_upload", code: "ERR_FILE_CONTENT_TOO_LONG", extension: "md",
        bytes: TEXT_UPLOAD_MAX_CHARS + 1, count: TEXT_UPLOAD_MAX_CHARS + 1, limit: TEXT_UPLOAD_MAX_CHARS,
      },
    ]);
  });

  it("reports a material refused in the upload dialog, not one that passes", async () => {
    await prepareMaterialUpload(new File(["第一章\n正文"], "ok.txt"), t);
    expect(post).not.toHaveBeenCalled();

    const huge = new File(["x"], "huge.txt");
    Object.defineProperty(huge, "size", { value: MATERIALS_UPLOAD_MAX_BYTES + 1 });
    await prepareMaterialUpload(huge, t);
    await prepareMaterialUpload(new File(["x"], "a.pdf"), t);
    await prepareMaterialUpload(new File(["第一章 开端\n" + "字".repeat(500)], "trial.txt"), t, { trialMaxChapters: 1, trialMaxCharacters: 200 });

    expect(post.mock.calls.map(([, body]) => body.code)).toEqual([
      "ERR_FILE_TOO_LARGE", "ERR_FILE_TYPE_INVALID", "ERR_FILE_CONTENT_TOO_LONG",
    ]);
    expect(post.mock.calls[2][1]).toMatchObject({ surface: "material_upload", limit: 200 });
  });
});
