import React from "react";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getPreloadedFileEpoch,
  invalidatePreloadedFile,
  invalidatePreloadedProjectFiles,
  peekPreloadedFile,
  seedPreloadedFile,
} from "../lib/preloadedFileCache";
import { clearFileRemoved, notifyFileRemoved } from "../lib/fileRemovalEvents";
import { useConflictReviewSession } from "../components/editor/useEditorConflictReview";
import * as diffReviewLoader from "../lib/diffReviewLoader";
import { ProjectProgressLine } from "../components/ProjectProgressLine";
import { useNow } from "../hooks/useNow";
import { AdminDataTable, AdminPagination } from "../components/admin/AdminCrudPrimitives";
import { UserAvatar } from "../components/UserMenu";
import type { File } from "../types";

const usedNamespaces: Array<string | string[] | undefined> = [];

vi.mock("react-i18next", () => ({
  useTranslation: (ns?: string | string[]) => {
    usedNamespaces.push(ns);
    return {
      t: (key: string, opts?: Record<string, unknown>) => {
        if (key === "common:showing" && opts) {
          return `${String(opts.from)}-${String(opts.to)} of ${String(opts.total)}`;
        }
        return key;
      },
      i18n: { language: "zh" },
    };
  },
}));

function makeFile(id: string, projectId: string, content: string): File {
  return {
    id,
    project_id: projectId,
    title: `Chapter ${id}`,
    file_type: "chapter",
    content,
    order: 0,
    parent_id: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };
}

describe("frontend perf & Tier B audit hardening regressions", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    usedNamespaces.length = 0;
    clearFileRemoved("p1", "f-del");
  });

  it("evicts preloadedFileCache and blocks stale in-flight prefetch seeds on file/project mutations and deletions", () => {
    const qc = new QueryClient();
    const f1v1 = makeFile("f1", "p1", "v1");
    const f2v1 = makeFile("f2", "p1", "f2-v1");

    // 1. In-flight prefetch captures epoch before AI edit invalidates f1.
    const epochBeforeEdit = getPreloadedFileEpoch("p1", "f1");
    invalidatePreloadedFile(qc, "u1", "p1", "f1");
    seedPreloadedFile(qc, "u1", "p1", f1v1, Date.now(), epochBeforeEdit);
    expect(peekPreloadedFile(qc, "u1", "p1", "f1")).toBeNull();

    // 2. Fresh epoch seeds normally, then project-wide refresh evicts all files & blocks stale seed.
    const freshEpoch1 = getPreloadedFileEpoch("p1", "f1");
    const freshEpoch2 = getPreloadedFileEpoch("p1", "f2");
    seedPreloadedFile(qc, "u1", "p1", f1v1, Date.now(), freshEpoch1);
    expect(peekPreloadedFile(qc, "u1", "p1", "f1")?.content).toBe("v1");

    invalidatePreloadedProjectFiles(qc, "u1", "p1");
    expect(peekPreloadedFile(qc, "u1", "p1", "f1")).toBeNull();
    seedPreloadedFile(qc, "u1", "p1", f2v1, Date.now(), freshEpoch2);
    expect(peekPreloadedFile(qc, "u1", "p1", "f2")).toBeNull();

    // 3. Removed file cannot be seeded or peeked.
    const delFile = makeFile("f-del", "p1", "deleted");
    seedPreloadedFile(qc, "u1", "p1", delFile);
    notifyFileRemoved("p1", "f-del");
    expect(peekPreloadedFile(qc, "u1", "p1", "f-del")).toBeNull();
    seedPreloadedFile(qc, "u1", "p1", delFile);
    expect(peekPreloadedFile(qc, "u1", "p1", "f-del")).toBeNull();
  });

  it("aborts openConflictReview without side effects when caller becomes stale while lazy rebase chunk loads", async () => {
    let resolveChunk!: (mod: {
      rebaseLocalEdits: (b: string, l: string, s: string) => {
        merged: string;
        proposal: string;
        conflictEditIds: string[];
      };
    }) => void;
    const chunkPromise = new Promise<{
      rebaseLocalEdits: (b: string, l: string, s: string) => {
        merged: string;
        proposal: string;
        conflictEditIds: string[];
      };
    }>((resolve) => {
      resolveChunk = resolve;
    });

    vi.spyOn(diffReviewLoader, "getCachedRebaseLocalEditsModule").mockReturnValue(null);
    vi.spyOn(diffReviewLoader, "loadRebaseLocalEditsModule").mockReturnValue(chunkPromise);

    const enterDiffReview = vi.fn();
    const rejectEdit = vi.fn();
    const currentReviewRef = { current: null };

    const { result } = renderHook(() =>
      useConflictReviewSession({
        currentReviewRef,
        enterDiffReview,
        acceptEdit: vi.fn(),
        rejectEdit,
        resetEdit: vi.fn(),
        acceptAllEdits: vi.fn(),
        rejectAllEdits: vi.fn(),
        exitDiffReview: vi.fn(),
      }),
    );

    let stillOnSameFile = true;
    const pendingOutcome = result.current.openConflictReview(
      "file-a",
      "base",
      "server-edit",
      "local-edit",
      () => stillOnSameFile,
    );

    // User switches to file-b before the lazy rebase chunk resolves.
    stillOnSameFile = false;
    resolveChunk({
      rebaseLocalEdits: () => ({
        merged: "merged-conflict",
        proposal: "merged-conflict",
        conflictEditIds: ["edit-1"],
      }),
    });

    const outcome = await pendingOutcome;
    expect(outcome).toBeNull();
    expect(enterDiffReview).not.toHaveBeenCalled();
    expect(rejectEdit).not.toHaveBeenCalled();
    expect(result.current.conflictReviewRef.current).toBeNull();
  });

  it("does not idle pre-warm diff-match-patch on mount; loads strictly when a conflict occurs", async () => {
    vi.spyOn(diffReviewLoader, "getCachedRebaseLocalEditsModule").mockReturnValue(null);
    const loadSpy = vi.spyOn(diffReviewLoader, "loadRebaseLocalEditsModule").mockResolvedValue({
      rebaseLocalEdits: () => ({
        merged: "merged",
        proposal: "merged",
        conflictEditIds: [],
      }),
    });
    const idleSpy = vi.fn();
    vi.stubGlobal("requestIdleCallback", idleSpy);

    const currentReviewRef = { current: null };
    const { result } = renderHook(() =>
      useConflictReviewSession({
        currentReviewRef,
        enterDiffReview: vi.fn(),
        acceptEdit: vi.fn(),
        rejectEdit: vi.fn(),
        resetEdit: vi.fn(),
        acceptAllEdits: vi.fn(),
        rejectAllEdits: vi.fn(),
        exitDiffReview: vi.fn(),
      }),
    );

    expect(idleSpy).not.toHaveBeenCalled();
    expect(loadSpy).not.toHaveBeenCalled();

    await result.current.openConflictReview("file-a", "base", "server", "local");
    expect(loadSpy).toHaveBeenCalledTimes(1);
  });

  it("ProjectProgressLine only requests dashboard namespace (never lazy editor namespace)", () => {
    render(
      <ProjectProgressLine
        projectType="novel"
        progress={{ project_id: "p1", written_units: 3, word_count: 12000, framework_ready: true }}
      />,
    );

    expect(usedNamespaces).toEqual([["dashboard"]]);
    expect(screen.getByTestId("project-progress-words")).toHaveAttribute(
      "title",
      "dashboard:projectProgress.wordCountHint",
    );
  });

  it("useNow returns a stable snapshot before subscribe even under React.StrictMode and advancing clock", () => {
    let fakeNow = 1_700_000_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => {
      fakeNow += 5;
      return fakeNow;
    });

    function ClockConsumer() {
      const now = useNow(60_000);
      return <span data-testid="strict-now">{now}</span>;
    }

    const { unmount } = render(
      <React.StrictMode>
        <ClockConsumer />
      </React.StrictMode>,
    );

    expect(Number(screen.getByTestId("strict-now").textContent)).toBeGreaterThan(0);
    unmount();
  });

  it("AdminPagination clamps empty trailing pages to 0-0 and AdminDataTable makes overflow-x-auto focusable", () => {
    render(
      <AdminPagination
        page={2}
        totalPages={2}
        total={20}
        pageSize={20}
        alwaysShow
        onPageChange={() => {}}
      />,
    );
    expect(screen.getByText("0-0 of 20")).toBeInTheDocument();

    const { container } = render(
      <AdminDataTable
        rows={[{ id: "r1", name: "Alpha" }]}
        rowKey={(r) => r.id}
        columns={[{ key: "name", header: "Name", render: (r) => r.name }]}
        renderMobileCard={(r) => <div>{r.name}</div>}
        tableRegionLabel="Users table"
      />,
    );

    const scrollRegion = container.querySelector(".overflow-x-auto");
    expect(scrollRegion).not.toBeNull();
    expect(scrollRegion).toHaveAttribute("tabindex", "0");
    expect(scrollRegion).toHaveAttribute("role", "region");
    expect(scrollRegion).toHaveAttribute("aria-label", "Users table");
    expect(container.querySelector("tr.cv-auto-table-row")).toBeNull();
  });

  it("UserAvatar resets broken image state when avatarUrl changes to a new URL", () => {
    const { rerender } = render(<UserAvatar username="Alice" avatarUrl="https://example.com/broken.png" />);
    const brokenImg = screen.getByRole("img", { name: "Alice" });
    act(() => {
      fireEvent.error(brokenImg);
    });
    expect(screen.queryByRole("img", { name: "Alice" })).toBeNull();
    expect(screen.getByText("A")).toBeInTheDocument();

    rerender(<UserAvatar username="Alice" avatarUrl="https://example.com/fixed.png" />);
    const recoveredImg = screen.getByRole("img", { name: "Alice" });
    expect(recoveredImg).toHaveAttribute("src", "https://example.com/fixed.png");
  });
});
