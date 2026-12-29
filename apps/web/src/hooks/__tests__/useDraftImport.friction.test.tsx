import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("../../lib/toast", () => ({ toast }));
vi.mock("../../lib/analytics", () => ({ trackEvent: vi.fn(), captureException: vi.fn() }));
vi.mock("../../lib/logger", () => ({ logger: { error: vi.fn(), warn: vi.fn() }, default: { error: vi.fn(), warn: vi.fn() } }));

import { useDraftImport } from "../useDraftImport";

const REPORT_PATH = "/api/v1/friction/events";
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

/** Runs one import against a stubbed API; returns what the page reported. */
async function importWith(file: File, answerUpload: () => Promise<Response>, answerReport = async () => new Response(null, { status: 204 })) {
  const reports: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (String(url).endsWith(REPORT_PATH)) {
      reports.push(JSON.parse(String(init?.body)));
      return answerReport();
    }
    return answerUpload();
  }));
  const { result } = renderHook(() => useDraftImport());
  let outcome: { failed: boolean } | undefined;
  await act(async () => { outcome = await result.current.importFiles("p1", [file], "file_tree"); });
  return { reports, outcome };
}

describe("useDraftImport reports refusals the server cannot see", () => {
  beforeEach(() => { vi.clearAllMocks(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  const draft = () => new File(["正文"], "未公开的书名.txt");

  it("reports a file stopped for its size once, without its name", async () => {
    const { reports } = await importWith(new File([new Uint8Array(8_000_001)], "未公开的书名.txt"), async () => json(500, {}));

    expect(reports).toEqual([
      { surface: "draft_import", code: "ERR_FILE_TOO_LARGE", extension: "txt", bytes: 8_000_001, limit: 8_000_000 },
    ]);
  });

  it.each([
    ["a refused file inside a 200 answer", () => json(200, { files: [], total: 0, errors: ["a.txt: ERR_FILE_ENCODING_UNSUPPORTED"] })],
    ["an API error", () => json(400, { detail: "ERR_VALIDATION_ERROR", error_code: "ERR_VALIDATION_ERROR" })],
    ["a rate limit without an error code", () => json(429, { detail: "Rate limit exceeded" })],
    ["the API's own 500", () => json(500, { detail: "ERR_INTERNAL_SERVER_ERROR", error_code: "ERR_INTERNAL_SERVER_ERROR" })],
  ])("leaves %s to the server", async (_name, answer) => {
    const { reports } = await importWith(draft(), async () => answer());
    expect(reports).toEqual([]);
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it("reports an upload that got no API answer", async () => {
    const gateway = await importWith(draft(), async () => new Response("<html>", { status: 504 }));
    expect(gateway.reports).toEqual([
      { surface: "draft_import", code: "UPLOAD_GATEWAY_FAILED", extension: "txt", bytes: 6, http_status: 504 },
    ]);

    const offline = await importWith(draft(), async () => { throw new TypeError("Failed to fetch"); });
    expect(offline.reports).toEqual([
      { surface: "draft_import", code: "UPLOAD_NETWORK_FAILED", extension: "txt", bytes: 6 },
    ]);
  });

  it("shows the same message when the report itself fails", async () => {
    const { reports, outcome } = await importWith(
      draft(),
      async () => new Response("", { status: 502 }),
      async () => { throw new TypeError("Failed to fetch"); },
    );
    expect(reports).toHaveLength(1);
    expect(outcome).toMatchObject({ failed: true });
    expect(toast.error).toHaveBeenCalledTimes(1);
  });
});
