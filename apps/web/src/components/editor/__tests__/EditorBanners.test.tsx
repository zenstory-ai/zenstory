import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { downloadBlob } from "../../../lib/downloadBlob";
import { RemovedDraftsBanner } from "../EditorBanners";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("../../../lib/downloadBlob", () => ({ downloadBlob: vi.fn() }));

describe("RemovedDraftsBanner download", () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    ["Chapter 1", "Chapter 1.txt"],
    ["", "draft.txt"],
  ])("downloads the kept text of %j as %s", async (title, filename) => {
    const snapshot = { userId: "u", projectId: "p", fileId: "f", title, content: "kept text" };
    render(
      <RemovedDraftsBanner
        removedDrafts={[{ snapshot, persisted: true }] as never}
        currentUserId="u"
        currentProjectId="p"
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "editor:deletedFile.download" }));
    expect(downloadBlob).toHaveBeenCalledWith(expect.any(Blob), filename);
    expect(vi.mocked(downloadBlob).mock.calls[0][0].size).toBe(`${title}\n\nkept text`.length);
  });
});
