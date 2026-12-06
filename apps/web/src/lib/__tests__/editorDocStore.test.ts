import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { QueryClient } from "@tanstack/react-query";
import type { File } from "../../types";
import {
  MAX_CLEAN_DOC_BODIES,
  createEditorDocStore,
  editorDocStore,
  useEditorDoc,
} from "../editorDocStore";
import {
  createEditorDraftSnapshot,
  resolveEditorDraftRecovery,
} from "../editorDraftRecovery";
import {
  peekPreloadedFile,
  seedPreloadedFile,
} from "../preloadedFileCache";

function makeFile(overrides: Partial<File> = {}): File {
  return {
    id: "file-a",
    project_id: "proj-1",
    title: "第一章",
    content: "正文初始内容",
    file_type: "draft",
    parent_id: null,
    order: 1,
    file_metadata: null,
    revision: 1,
    created_at: "2026-12-05T00:00:00Z",
    updated_at: "2026-12-05T00:00:00Z",
    ...overrides,
  };
}

describe("editorDocStore FSM & monotonic revision guard", () => {
  beforeEach(() => {
    editorDocStore.reset();
  });

  it("drops stale server snapshots with lower revision (late hover prefetch / out-of-order GET)", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    const rev5 = makeFile({ id: "file-a", revision: 5, content: "版本5" });
    expect(store.ingestServerFile(rev5, { adoptDraft: true }).accepted).toBe(true);
    expect(store.getDoc("file-a")?.serverRevision).toBe(5);
    expect(store.getDoc("file-a")?.phase).toBe("clean");

    // Stale rev 4 arrives late over the wire — must be structurally dropped
    const rev4 = makeFile({ id: "file-a", revision: 4, content: "陈旧版本4" });
    const rejected = store.ingestServerFile(rev4, { adoptDraft: true });
    expect(rejected).toEqual({ accepted: false, reason: "stale_revision" });
    expect(store.isStaleSnapshot("proj-1", rev4)).toBe(true);
    expect(store.getDoc("file-a")?.serverFile?.content).toBe("版本5");
    expect(store.getDoc("file-a")?.draftContent).toBe("版本5");

    // Newer rev 6 is accepted cleanly
    const rev6 = makeFile({ id: "file-a", revision: 6, content: "版本6" });
    expect(store.ingestServerFile(rev6, { adoptDraft: true }).accepted).toBe(true);
    expect(store.getDoc("file-a")?.serverRevision).toBe(6);
    expect(store.getDoc("file-a")?.draftContent).toBe("版本6");
  });

  it("keeps queued local edits dirty when an earlier save succeeds with a higher revision", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    store.ingestServerFile(makeFile({ id: "file-a", revision: 2, content: "v2" }), { adoptDraft: true });
    store.updateDraft("proj-1", "file-a", { content: "v2 + 第一笔" });
    expect(store.getDoc("file-a")?.phase).toBe("dirty");

    store.recordSaveStarted("proj-1", "file-a");
    expect(store.getDoc("file-a")?.phase).toBe("saving");

    // User keeps typing while the PUT is in flight
    store.updateDraft("proj-1", "file-a", { content: "v2 + 第一笔 + 第二笔" });

    // First PUT settles at revision 3 with "v2 + 第一笔"
    store.recordSaveSuccess(
      makeFile({ id: "file-a", revision: 3, content: "v2 + 第一笔", updated_at: "2026-12-05T00:01:00Z" }),
    );
    const doc = store.getDoc("file-a")!;
    expect(doc.phase).toBe("dirty");
    expect(doc.serverRevision).toBe(3);
    expect(doc.baseRevision).toBe(3);
    expect(doc.draftContent).toBe("v2 + 第一笔 + 第二笔");

    // Second PUT settles at revision 4 matching current draft -> clean
    store.recordSaveSuccess(
      makeFile({ id: "file-a", revision: 4, content: "v2 + 第一笔 + 第二笔", updated_at: "2026-12-05T00:02:00Z" }),
    );
    expect(store.getDoc("file-a")?.phase).toBe("clean");
    expect(store.getDoc("file-a")?.serverRevision).toBe(4);
  });

  it("settles cleanly on recordSaveSuccess when local draft has not diverged from previous serverFile", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    store.ingestServerFile(makeFile({ id: "file-a", revision: 1, content: "原文 A" }), { adoptDraft: true });
    store.recordSaveStarted("proj-1", "file-a");
    store.recordSaveSuccess(makeFile({ id: "file-a", revision: 2, content: "原文 AB" }));

    const doc = store.getDoc("file-a")!;
    expect(doc.phase).toBe("clean");
    expect(doc.serverRevision).toBe(2);
    expect(doc.draftContent).toBe("原文 AB");
  });

  it("handles 409 conflict by advancing serverRevision while preserving local draft and baseRevision", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    store.ingestServerFile(makeFile({ id: "file-a", revision: 2, content: "基线" }), { adoptDraft: true });
    store.updateDraft("proj-1", "file-a", { content: "作者未保存草稿" });
    store.recordSaveStarted("proj-1", "file-a");

    store.recordSaveConflict("file-a", {
      projectId: "proj-1",
      currentContent: "AI 改写后的服务端正文",
      currentRevision: 3,
      currentUpdatedAt: "2026-12-05T00:05:00Z",
    });

    const doc = store.getDoc("file-a")!;
    expect(doc.phase).toBe("conflict");
    expect(doc.serverRevision).toBe(3);
    expect(doc.conflictServerRevision).toBe(3);
    expect(doc.conflictServerContent).toBe("AI 改写后的服务端正文");
    // Unresolved local draft & its original baseRevision remain untouched
    expect(doc.draftContent).toBe("作者未保存草稿");
    expect(doc.baseRevision).toBe(2);
    // Any stale rev 2 snapshot is now blocked
    expect(store.isStaleSnapshot("proj-1", makeFile({ id: "file-a", revision: 2 }))).toBe(true);
  });

  it("isolates streaming preview from draftContent/baseRevision and raises floor on mutation", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    store.ingestServerFile(makeFile({ id: "file-a", revision: 3, content: "原正文" }), { adoptDraft: true });
    store.startStreaming("proj-1", "file-a", "AI 流式预览片段...");
    expect(store.getDoc("file-a")?.phase).toBe("streaming");
    expect(store.getDoc("file-a")?.draftContent).toBe("原正文");
    expect(store.getDoc("file-a")?.baseRevision).toBe(3);

    store.endStreaming("proj-1", "file-a");
    store.markMutationFloor("proj-1", "file-a");
    // Old rev 3 snapshot is now rejected after AI mutation floor raised to 4
    expect(store.isStaleSnapshot("proj-1", makeFile({ id: "file-a", revision: 3 }))).toBe(true);
    expect(store.isStaleSnapshot("proj-1", makeFile({ id: "file-a", revision: 4 }))).toBe(false);
  });

  it("tombstones deleted files and atomically clears all records on project/user switch or logout", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");
    store.ingestServerFile(makeFile({ id: "file-a", revision: 2 }), { adoptDraft: true });
    store.markDeleted("proj-1", "file-a");

    expect(store.getDoc("file-a")?.phase).toBe("deleted");
    expect(store.ingestServerFile(makeFile({ id: "file-a", revision: 3 }))).toEqual({
      accepted: false,
      reason: "deleted",
    });

    // Switching projects wipes all docs atomically
    store.setScope("user-1", "proj-2");
    expect(store.getDoc("file-a")).toBeNull();
    // Cross-project file rejected by scope mismatch
    expect(store.ingestServerFile(makeFile({ id: "file-a", project_id: "proj-1", revision: 5 }))).toEqual({
      accepted: false,
      reason: "scope_mismatch",
    });

    // Logout reset wipes everything
    store.ingestServerFile(makeFile({ id: "file-b", project_id: "proj-2", revision: 1 }), { adoptDraft: true });
    expect(store.getDoc("file-b")).not.toBeNull();
    store.reset();
    expect(store.getDoc("file-b")).toBeNull();
  });

  it("blocks stale preloadedFileCache seeds and peeks via editorDocStore revision guard", () => {
    const queryClient = new QueryClient();
    editorDocStore.setScope("user-1", "proj-1");
    editorDocStore.ingestServerFile(makeFile({ id: "file-a", revision: 7, content: "最新 v7" }), {
      adoptDraft: true,
    });

    // Stale hover prefetch (rev 6) cannot seed preloadedFileCache
    seedPreloadedFile(
      queryClient,
      "user-1",
      "proj-1",
      makeFile({ id: "file-a", revision: 6, content: "陈旧 v6" }),
    );
    expect(peekPreloadedFile(queryClient, "user-1", "proj-1", "file-a")).toBeNull();

    // Fresh rev 8 CAN seed, and becomes invalid if store advances to rev 9
    seedPreloadedFile(
      queryClient,
      "user-1",
      "proj-1",
      makeFile({ id: "file-a", revision: 8, content: "较新 v8" }),
    );
    expect(peekPreloadedFile(queryClient, "user-1", "proj-1", "file-a")?.revision).toBe(8);

    editorDocStore.recordSaveSuccess(makeFile({ id: "file-a", revision: 9, content: "最新 v9" }));
    expect(peekPreloadedFile(queryClient, "user-1", "proj-1", "file-a")).toBeNull();
  });

  it("notifies only the subscribed fileId via useEditorDoc (useSyncExternalStore)", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");
    const renderCount = vi.fn();

    const { result } = renderHook(() => {
      renderCount();
      return useEditorDoc("file-a", store);
    });

    expect(result.current).toBeNull();
    expect(renderCount).toHaveBeenCalledTimes(1);

    // Mutating file-b does NOT re-render file-a subscriber
    act(() => {
      store.ingestServerFile(makeFile({ id: "file-b", revision: 1 }), { adoptDraft: true });
    });
    expect(renderCount).toHaveBeenCalledTimes(1);

    // Mutating file-a DOES update subscriber
    act(() => {
      store.ingestServerFile(makeFile({ id: "file-a", revision: 2, content: "新内容" }), {
        adoptDraft: true,
      });
    });
    expect(renderCount).toHaveBeenCalledTimes(2);
    expect(result.current?.serverRevision).toBe(2);
    expect(result.current?.phase).toBe("clean");
  });

  it("resolves localStorage draft recovery by baseRevision first, falling back to baseUpdatedAt", () => {
    const snap = createEditorDraftSnapshot({
      userId: "u1",
      projectId: "proj-1",
      fileId: "file-a",
      title: "第一章",
      content: "离线草稿",
      baseRevision: 4,
      baseUpdatedAt: "2026-12-05T00:00:00Z",
    });

    // Matching baseRevision -> recover even if updatedAt changed (e.g. sidebar reorder)
    expect(
      resolveEditorDraftRecovery(snap, {
        title: "第一章",
        content: "服务端原文",
        revision: 4,
        updatedAt: "2026-12-05T00:10:00Z",
      }),
    ).toBe("recover");

    // Different baseRevision -> conflict even if updatedAt collided in the same microsecond
    expect(
      resolveEditorDraftRecovery(snap, {
        title: "第一章",
        content: "AI 改写正文",
        revision: 5,
        updatedAt: "2026-12-05T00:00:00Z",
      }),
    ).toBe("conflict");

    // Legacy snapshot without baseRevision still resolves via baseUpdatedAt
    const legacySnap = createEditorDraftSnapshot({
      userId: "u1",
      projectId: "proj-1",
      fileId: "file-a",
      title: "第一章",
      content: "旧草稿",
      baseUpdatedAt: "2026-12-05T00:00:00Z",
    });
    expect(
      resolveEditorDraftRecovery(legacySnap, {
        title: "第一章",
        content: "服务端原文",
        revision: 4,
        updatedAt: "2026-12-05T00:00:00Z",
      }),
    ).toBe("recover");
  });

  it("evicts only the LRU non-active clean doc body past MAX_CLEAN_DOC_BODIES while preserving minRevision fencing", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    // Ingest 5 clean docs (at capacity)
    for (let i = 1; i <= MAX_CLEAN_DOC_BODIES; i += 1) {
      store.ingestServerFile(
        makeFile({ id: `clean-${i}`, revision: i * 10, content: `正文-${i}` }),
        { adoptDraft: true },
      );
    }
    expect(store.getDoc("clean-1")?.bodyEvicted).toBe(false);
    expect(store.getDoc("clean-1")?.serverFile?.content).toBe("正文-1");

    // Pin clean-1 as active -> entering clean-6 must evict clean-2 (next LRU), NOT active clean-1!
    store.setActiveFileId("clean-1");
    store.ingestServerFile(
      makeFile({ id: "clean-6", revision: 60, content: "正文-6" }),
      { adoptDraft: true },
    );

    expect(store.getDoc("clean-1")?.bodyEvicted).toBe(false);
    expect(store.getDoc("clean-1")?.serverFile?.content).toBe("正文-1");

    const evicted = store.getDoc("clean-2")!;
    expect(evicted.bodyEvicted).toBe(true);
    expect(evicted.serverFile).toBeNull();
    expect(evicted.draftContent).toBe("");
    // Lightweight metadata tombstone keeps revision fencing 100% intact
    expect(evicted.fileId).toBe("clean-2");
    expect(evicted.projectId).toBe("proj-1");
    expect(evicted.serverRevision).toBe(20);
    expect(evicted.minRevision).toBe(20);
    expect(evicted.deleted).toBe(false);
    expect(store.isStaleSnapshot("proj-1", makeFile({ id: "clean-2", revision: 19 }))).toBe(true);
    expect(
      store.ingestServerFile(makeFile({ id: "clean-2", revision: 19, content: "stale" }), {
        adoptDraft: true,
      }),
    ).toEqual({ accepted: false, reason: "stale_revision" });

    // Reopening evicted doc with rev >= minRevision restores bodyEvicted=false cleanly
    const reopened = store.ingestServerFile(
      makeFile({ id: "clean-2", revision: 21, content: "重新拉取的正文-2" }),
      { adoptDraft: true },
    );
    expect(reopened.accepted).toBe(true);
    expect(store.getDoc("clean-2")?.bodyEvicted).toBe(false);
    expect(store.getDoc("clean-2")?.draftContent).toBe("重新拉取的正文-2");
  });

  it("NEVER evicts dirty, saving, streaming, or conflict docs regardless of how many clean docs enter", () => {
    const store = createEditorDocStore();
    store.setScope("user-1", "proj-1");

    store.ingestServerFile(makeFile({ id: "doc-dirty", revision: 1, content: "orig" }), { adoptDraft: true });
    store.updateDraft("proj-1", "doc-dirty", { content: "unsaved local edit" });

    store.ingestServerFile(makeFile({ id: "doc-saving", revision: 1, content: "orig" }), { adoptDraft: true });
    store.updateDraft("proj-1", "doc-saving", { content: "saving local edit" });
    store.recordSaveStarted("proj-1", "doc-saving");

    store.ingestServerFile(makeFile({ id: "doc-streaming", revision: 1, content: "orig" }), { adoptDraft: true });
    store.startStreaming("proj-1", "doc-streaming", "ai preview...");

    store.ingestServerFile(makeFile({ id: "doc-conflict", revision: 1, content: "orig" }), { adoptDraft: true });
    store.updateDraft("proj-1", "doc-conflict", { content: "my conflicting draft" });
    store.recordSaveConflict("doc-conflict", {
      projectId: "proj-1",
      currentContent: "server edit",
      currentRevision: 2,
    });

    // Open 10 clean docs to trigger repeated LRU evictions
    for (let i = 1; i <= 10; i += 1) {
      store.ingestServerFile(makeFile({ id: `clean-${i}`, revision: 1, content: `clean body ${i}` }), {
        adoptDraft: true,
      });
    }

    expect(store.getDoc("doc-dirty")?.bodyEvicted).toBe(false);
    expect(store.getDoc("doc-dirty")?.draftContent).toBe("unsaved local edit");
    expect(store.getDoc("doc-saving")?.bodyEvicted).toBe(false);
    expect(store.getDoc("doc-saving")?.draftContent).toBe("saving local edit");
    expect(store.getDoc("doc-streaming")?.bodyEvicted).toBe(false);
    expect(store.getDoc("doc-streaming")?.streamingContent).toBe("ai preview...");
    expect(store.getDoc("doc-conflict")?.bodyEvicted).toBe(false);
    expect(store.getDoc("doc-conflict")?.draftContent).toBe("my conflicting draft");
    expect(store.getDoc("doc-conflict")?.conflictServerContent).toBe("server edit");

    // Only the 5 most recent clean docs remain resident
    for (let i = 1; i <= 5; i += 1) {
      expect(store.getDoc(`clean-${i}`)?.bodyEvicted).toBe(true);
    }
    for (let i = 6; i <= 10; i += 1) {
      expect(store.getDoc(`clean-${i}`)?.bodyEvicted).toBe(false);
    }
  });
});
