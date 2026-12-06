import { useCallback, useSyncExternalStore } from "react";
import type { File } from "../types";

/**
 * Explicit document lifecycle state machine for editor files.
 *
 * Replaces scattered per-component refs and ad-hoc epoch maps with a single,
 * scoped external store keyed by `fileId`, guarded by the backend's monotonic
 * integer `file.revision`.
 *
 * Zero external dependencies — React 19 components subscribe via `useEditorDoc`.
 */
export type EditorDocPhase =
  | "idle"
  | "loading"
  | "clean"
  | "dirty"
  | "saving"
  | "streaming"
  | "conflict"
  | "deleted";

/** Maximum number of clean document bodies kept resident in editorDocStore RAM. */
export const MAX_CLEAN_DOC_BODIES = 5;

export interface EditorDocRecord {
  readonly fileId: string;
  readonly projectId: string;
  readonly phase: EditorDocPhase;
  readonly serverFile: File | null;
  /** Highest confirmed integer revision observed from the server (>= 1 when known). */
  readonly serverRevision: number | null;
  /** Monotonic floor: any incoming server snapshot with revision < minRevision is dropped. */
  readonly minRevision: number;
  readonly serverUpdatedAt: string | null;
  readonly draftTitle: string;
  readonly draftContent: string;
  readonly baseRevision: number | null;
  readonly baseUpdatedAt: string | null;
  readonly conflictServerContent: string | null;
  readonly conflictServerRevision: number | null;
  readonly conflictServerUpdatedAt: string | null;
  readonly streamingContent: string | null;
  readonly deleted: boolean;
  /** True when a clean doc's body payload was evicted by LRU; metadata & minRevision remain intact. */
  readonly bodyEvicted: boolean;
}

export interface IngestServerFileOptions {
  /** Adopt the server copy as the active local draft (clean load / AI adopt / restore). */
  adoptDraft?: boolean;
  /** Keep local draft text while rebasing its optimistic-lock token onto the new server copy. */
  rebaseDraftToken?: boolean;
}

export type IngestServerFileResult =
  | { accepted: true; record: EditorDocRecord }
  | { accepted: false; reason: "scope_mismatch" | "deleted" | "stale_revision" };

export interface SaveConflictDetail {
  projectId: string;
  currentContent: string;
  currentRevision?: number | null;
  currentUpdatedAt?: string | null;
}

function normalizeRevision(value: unknown): number | null {
  if (typeof value === "number" && Number.isInteger(value) && value >= 1) {
    return value;
  }
  return null;
}

function scopeKeyOf(userId: string | null | undefined, projectId: string | null | undefined): string {
  return `${userId ?? ""}:${projectId ?? ""}`;
}

export interface EditorDocStore {
  getScope(): { userId: string | null; projectId: string | null };
  setScope(userId: string | null, projectId: string | null): void;
  getActiveFileId(): string | null;
  setActiveFileId(fileId: string | null): void;
  reset(): void;
  getDoc(fileId: string | null | undefined): EditorDocRecord | null;
  isStaleSnapshot(projectId: string, file: Pick<File, "id" | "project_id" | "revision">): boolean;
  markLoading(projectId: string, fileId: string): EditorDocRecord;
  ingestServerFile(file: File, options?: IngestServerFileOptions): IngestServerFileResult;
  updateDraft(
    projectId: string,
    fileId: string,
    patch: { title?: string; content?: string },
  ): EditorDocRecord | null;
  recordSaveStarted(projectId: string, fileId: string): EditorDocRecord | null;
  recordSaveSuccess(file: File): EditorDocRecord | null;
  recordSaveFailed(projectId: string, fileId: string): EditorDocRecord | null;
  recordSaveConflict(fileId: string, detail: SaveConflictDetail): EditorDocRecord | null;
  startStreaming(projectId: string, fileId: string, previewContent?: string): EditorDocRecord;
  endStreaming(projectId: string, fileId: string): EditorDocRecord | null;
  markMutationFloor(projectId: string, fileId: string, minRevision?: number): void;
  markDeleted(projectId: string, fileId: string): void;
  clearDeleted(projectId: string, fileId: string): void;
  subscribe(listener: () => void): () => void;
  subscribeFile(fileId: string, listener: () => void): () => void;
}

export function createEditorDocStore(): EditorDocStore {
  let scopeUserId: string | null = null;
  let scopeProjectId: string | null = null;
  let activeScopeKey = scopeKeyOf(null, null);
  let activeFileId: string | null = null;

  const docs = new Map<string, EditorDocRecord>();
  /** Insertion-ordered LRU of clean doc IDs that currently retain full body payloads in memory. */
  const cleanBodyLru = new Set<string>();
  const globalListeners = new Set<() => void>();
  const fileListeners = new Map<string, Set<() => void>>();

  const notifyFile = (fileId: string) => {
    const specific = fileListeners.get(fileId);
    if (specific) {
      specific.forEach((listener) => listener());
    }
    globalListeners.forEach((listener) => listener());
  };

  const notifyAll = () => {
    fileListeners.forEach((listeners) => {
      listeners.forEach((listener) => listener());
    });
    globalListeners.forEach((listener) => listener());
  };

  const evictCleanDocBodiesIfNeeded = (protectedFileId?: string) => {
    if (cleanBodyLru.size <= MAX_CLEAN_DOC_BODIES) return;
    for (const candidateId of Array.from(cleanBodyLru)) {
      if (cleanBodyLru.size <= MAX_CLEAN_DOC_BODIES) break;
      if (candidateId === activeFileId || candidateId === protectedFileId) continue;
      const record = docs.get(candidateId);
      if (
        !record ||
        record.phase !== "clean" ||
        record.bodyEvicted ||
        record.deleted
      ) {
        cleanBodyLru.delete(candidateId);
        continue;
      }
      cleanBodyLru.delete(candidateId);
      const tombstone: EditorDocRecord = {
        ...record,
        serverFile: null,
        draftContent: "",
        streamingContent: null,
        conflictServerContent: null,
        bodyEvicted: true,
      };
      docs.set(candidateId, tombstone);
      notifyFile(candidateId);
    }
  };

  const ensureRecord = (projectId: string, fileId: string): EditorDocRecord => {
    const existing = docs.get(fileId);
    if (existing && existing.projectId === projectId) {
      return existing;
    }
    const fresh: EditorDocRecord = {
      fileId,
      projectId,
      phase: "idle",
      serverFile: null,
      serverRevision: null,
      minRevision: 0,
      serverUpdatedAt: null,
      draftTitle: "",
      draftContent: "",
      baseRevision: null,
      baseUpdatedAt: null,
      conflictServerContent: null,
      conflictServerRevision: null,
      conflictServerUpdatedAt: null,
      streamingContent: null,
      deleted: false,
      bodyEvicted: false,
    };
    docs.set(fileId, fresh);
    return fresh;
  };

  const commitRecord = (next: EditorDocRecord): EditorDocRecord => {
    docs.set(next.fileId, next);
    if (next.phase === "clean" && !next.bodyEvicted && !next.deleted) {
      cleanBodyLru.delete(next.fileId);
      cleanBodyLru.add(next.fileId);
    } else {
      cleanBodyLru.delete(next.fileId);
    }
    notifyFile(next.fileId);
    if (cleanBodyLru.size > MAX_CLEAN_DOC_BODIES) {
      evictCleanDocBodiesIfNeeded(next.fileId);
    }
    return next;
  };

  const matchesActiveProject = (projectId: string): boolean =>
    scopeProjectId === null || scopeProjectId === projectId;

  const isStaleSnapshot = (
    projectId: string,
    file: Pick<File, "id" | "project_id" | "revision">,
  ): boolean => {
    if (!projectId || file.project_id !== projectId) return true;
    if (!matchesActiveProject(projectId)) return true;
    const existing = docs.get(file.id);
    if (!existing || existing.projectId !== projectId) return false;
    if (existing.deleted) return true;
    const incomingRev = normalizeRevision(file.revision);
    if (incomingRev === null) return false;
    const highWater = Math.max(existing.minRevision, existing.serverRevision ?? 0);
    return incomingRev < highWater;
  };

  return {
    getScope() {
      return { userId: scopeUserId, projectId: scopeProjectId };
    },

    setScope(userId: string | null, projectId: string | null) {
      const nextKey = scopeKeyOf(userId, projectId);
      if (nextKey === activeScopeKey) return;
      scopeUserId = userId;
      scopeProjectId = projectId;
      activeScopeKey = nextKey;
      activeFileId = null;
      cleanBodyLru.clear();
      if (docs.size > 0) {
        docs.clear();
        notifyAll();
      }
    },

    getActiveFileId() {
      return activeFileId;
    },

    setActiveFileId(fileId: string | null) {
      activeFileId = fileId;
      if (fileId && cleanBodyLru.has(fileId)) {
        cleanBodyLru.delete(fileId);
        cleanBodyLru.add(fileId);
      }
      if (cleanBodyLru.size > MAX_CLEAN_DOC_BODIES) {
        evictCleanDocBodiesIfNeeded();
      }
    },

    reset() {
      scopeUserId = null;
      scopeProjectId = null;
      activeScopeKey = scopeKeyOf(null, null);
      activeFileId = null;
      cleanBodyLru.clear();
      if (docs.size > 0) {
        docs.clear();
        notifyAll();
      }
    },

    getDoc(fileId: string | null | undefined): EditorDocRecord | null {
      if (!fileId) return null;
      return docs.get(fileId) ?? null;
    },

    isStaleSnapshot,

    markLoading(projectId: string, fileId: string): EditorDocRecord {
      const existing = ensureRecord(projectId, fileId);
      if (existing.deleted) return existing;
      if (existing.phase === "loading") return existing;
      return commitRecord({
        ...existing,
        phase: "loading",
      });
    },

    ingestServerFile(
      file: File,
      options: IngestServerFileOptions = {},
    ): IngestServerFileResult {
      if (!file.project_id || !matchesActiveProject(file.project_id)) {
        return { accepted: false, reason: "scope_mismatch" };
      }
      const existing = ensureRecord(file.project_id, file.id);
      if (existing.deleted) {
        return { accepted: false, reason: "deleted" };
      }

      const incomingRev = normalizeRevision(file.revision);
      const highWater = Math.max(existing.minRevision, existing.serverRevision ?? 0);
      if (incomingRev !== null && incomingRev < highWater) {
        return { accepted: false, reason: "stale_revision" };
      }

      const nextServerRev = incomingRev ?? existing.serverRevision;
      const nextMinRev = Math.max(existing.minRevision, nextServerRev ?? 0);
      const serverContent = file.content ?? "";

      const shouldAdoptDraft =
        options.adoptDraft === true ||
        existing.serverFile === null ||
        existing.bodyEvicted ||
        existing.phase === "idle" ||
        existing.phase === "loading";

      const draftTitle = shouldAdoptDraft ? file.title : existing.draftTitle;
      const draftContent = shouldAdoptDraft ? serverContent : existing.draftContent;
      const shouldUpdateBase = shouldAdoptDraft || options.rebaseDraftToken === true;
      const baseRevision = shouldUpdateBase ? nextServerRev : existing.baseRevision;
      const baseUpdatedAt = shouldUpdateBase ? file.updated_at : existing.baseUpdatedAt;

      const isDraftDirty = draftTitle !== file.title || draftContent !== serverContent;
      const nextPhase: EditorDocPhase =
        existing.phase === "streaming"
          ? "streaming"
          : isDraftDirty
            ? "dirty"
            : "clean";

      const next = commitRecord({
        ...existing,
        phase: nextPhase,
        serverFile: file,
        serverRevision: nextServerRev,
        minRevision: nextMinRev,
        serverUpdatedAt: file.updated_at,
        draftTitle,
        draftContent,
        baseRevision,
        baseUpdatedAt,
        conflictServerContent: null,
        conflictServerRevision: null,
        conflictServerUpdatedAt: null,
        deleted: false,
        bodyEvicted: false,
      });
      return { accepted: true, record: next };
    },

    updateDraft(
      projectId: string,
      fileId: string,
      patch: { title?: string; content?: string },
    ): EditorDocRecord | null {
      if (!matchesActiveProject(projectId)) return null;
      const existing = ensureRecord(projectId, fileId);
      if (existing.deleted) return existing;
      const draftTitle = patch.title !== undefined ? patch.title : existing.draftTitle;
      const draftContent = patch.content !== undefined ? patch.content : existing.draftContent;
      if (draftTitle === existing.draftTitle && draftContent === existing.draftContent) {
        return existing;
      }
      const serverTitle = existing.serverFile?.title ?? "";
      const serverContent = existing.serverFile?.content ?? "";
      const isDirty = draftTitle !== serverTitle || draftContent !== serverContent;
      const nextPhase: EditorDocPhase =
        existing.phase === "streaming" || existing.phase === "conflict" || existing.phase === "saving"
          ? existing.phase
          : isDirty
            ? "dirty"
            : "clean";
      return commitRecord({
        ...existing,
        phase: nextPhase,
        draftTitle,
        draftContent,
        bodyEvicted: false,
      });
    },

    recordSaveStarted(projectId: string, fileId: string): EditorDocRecord | null {
      if (!matchesActiveProject(projectId)) return null;
      const existing = ensureRecord(projectId, fileId);
      if (existing.deleted) return existing;
      return commitRecord({
        ...existing,
        phase: "saving",
      });
    },

    recordSaveSuccess(file: File): EditorDocRecord | null {
      if (!file.project_id || !matchesActiveProject(file.project_id)) return null;
      const existing = ensureRecord(file.project_id, file.id);
      if (existing.deleted) return existing;

      const incomingRev = normalizeRevision(file.revision);
      const nextServerRev =
        incomingRev !== null
          ? Math.max(incomingRev, existing.serverRevision ?? 0)
          : existing.serverRevision;
      const nextMinRev = Math.max(existing.minRevision, nextServerRev ?? 0);
      const savedContent = file.content ?? "";

      // If no tracked local draft diverged from the previous server snapshot, settle
      // cleanly onto the saved payload; otherwise keep the newer local draft in `dirty`
      // rebased onto the new revision.
      const prevServerTitle = existing.serverFile?.title ?? "";
      const prevServerContent = existing.serverFile?.content ?? "";
      const hasDivergedDraft =
        existing.serverFile !== null &&
        (existing.draftTitle !== prevServerTitle || existing.draftContent !== prevServerContent);
      const draftTitle = hasDivergedDraft ? existing.draftTitle : file.title;
      const draftContent = hasDivergedDraft ? existing.draftContent : savedContent;
      const stillDirty = draftTitle !== file.title || draftContent !== savedContent;

      return commitRecord({
        ...existing,
        phase: existing.phase === "streaming" ? "streaming" : stillDirty ? "dirty" : "clean",
        serverFile: file,
        serverRevision: nextServerRev,
        minRevision: nextMinRev,
        serverUpdatedAt: file.updated_at,
        draftTitle,
        draftContent,
        baseRevision: nextServerRev,
        baseUpdatedAt: file.updated_at,
        conflictServerContent: null,
        conflictServerRevision: null,
        conflictServerUpdatedAt: null,
        bodyEvicted: false,
      });
    },

    recordSaveFailed(projectId: string, fileId: string): EditorDocRecord | null {
      if (!matchesActiveProject(projectId)) return null;
      const existing = docs.get(fileId);
      if (!existing || existing.projectId !== projectId || existing.deleted) return null;
      if (existing.phase !== "saving") return existing;
      const serverTitle = existing.serverFile?.title ?? "";
      const serverContent = existing.serverFile?.content ?? "";
      const isDirty = existing.draftTitle !== serverTitle || existing.draftContent !== serverContent;
      return commitRecord({
        ...existing,
        phase: isDirty ? "dirty" : "clean",
      });
    },

    recordSaveConflict(fileId: string, detail: SaveConflictDetail): EditorDocRecord | null {
      if (!matchesActiveProject(detail.projectId)) return null;
      const existing = ensureRecord(detail.projectId, fileId);
      if (existing.deleted) return existing;

      const conflictRev = normalizeRevision(detail.currentRevision);
      const nextServerRev =
        conflictRev !== null
          ? Math.max(conflictRev, existing.serverRevision ?? 0)
          : existing.serverRevision;
      const nextMinRev = Math.max(existing.minRevision, nextServerRev ?? 0);
      const nextUpdatedAt = detail.currentUpdatedAt ?? existing.serverUpdatedAt;

      const nextServerFile: File | null = existing.serverFile
        ? {
            ...existing.serverFile,
            content: detail.currentContent,
            ...(nextServerRev !== null ? { revision: nextServerRev } : {}),
            ...(nextUpdatedAt !== null ? { updated_at: nextUpdatedAt } : {}),
          }
        : null;

      return commitRecord({
        ...existing,
        phase: "conflict",
        serverFile: nextServerFile,
        serverRevision: nextServerRev,
        minRevision: nextMinRev,
        serverUpdatedAt: nextUpdatedAt,
        conflictServerContent: detail.currentContent,
        conflictServerRevision: nextServerRev,
        conflictServerUpdatedAt: nextUpdatedAt,
      });
    },

    startStreaming(projectId: string, fileId: string, previewContent = ""): EditorDocRecord {
      const existing = ensureRecord(projectId, fileId);
      if (existing.deleted) return existing;
      return commitRecord({
        ...existing,
        phase: "streaming",
        streamingContent: previewContent,
      });
    },

    endStreaming(projectId: string, fileId: string): EditorDocRecord | null {
      const existing = docs.get(fileId);
      if (!existing || existing.projectId !== projectId || existing.deleted) return null;
      if (existing.phase !== "streaming" && existing.streamingContent === null) return existing;
      if (existing.serverFile === null || existing.bodyEvicted) {
        return commitRecord({
          ...existing,
          phase: "idle",
          streamingContent: null,
        });
      }
      const serverTitle = existing.serverFile.title ?? "";
      const serverContent = existing.serverFile.content ?? "";
      const isDirty = existing.draftTitle !== serverTitle || existing.draftContent !== serverContent;
      return commitRecord({
        ...existing,
        phase: isDirty ? "dirty" : "clean",
        streamingContent: null,
      });
    },

    markMutationFloor(projectId: string, fileId: string, minRevision?: number): void {
      if (!matchesActiveProject(projectId)) return;
      const existing = ensureRecord(projectId, fileId);
      const explicitRev = normalizeRevision(minRevision);
      const nextFloor =
        explicitRev !== null
          ? Math.max(existing.minRevision, explicitRev)
          : Math.max(existing.minRevision, (existing.serverRevision ?? 0) + 1);
      if (nextFloor === existing.minRevision) return;
      commitRecord({
        ...existing,
        minRevision: nextFloor,
      });
    },

    markDeleted(projectId: string, fileId: string): void {
      if (!matchesActiveProject(projectId)) return;
      const existing = ensureRecord(projectId, fileId);
      if (existing.deleted && existing.phase === "deleted") return;
      commitRecord({
        ...existing,
        phase: "deleted",
        deleted: true,
        streamingContent: null,
      });
    },

    clearDeleted(projectId: string, fileId: string): void {
      const existing = docs.get(fileId);
      if (!existing || existing.projectId !== projectId || !existing.deleted) return;
      commitRecord({
        ...existing,
        phase: existing.serverFile && !existing.bodyEvicted ? "clean" : "idle",
        deleted: false,
      });
    },

    subscribe(listener: () => void): () => void {
      globalListeners.add(listener);
      return () => {
        globalListeners.delete(listener);
      };
    },

    subscribeFile(fileId: string, listener: () => void): () => void {
      let set = fileListeners.get(fileId);
      if (!set) {
        set = new Set();
        fileListeners.set(fileId, set);
      }
      set.add(listener);
      return () => {
        const current = fileListeners.get(fileId);
        if (!current) return;
        current.delete(listener);
        if (current.size === 0) {
          fileListeners.delete(fileId);
        }
      };
    },
  };
}

export const editorDocStore: EditorDocStore = createEditorDocStore();

/**
 * Subscribe to a single file's document record via React 19 `useSyncExternalStore`.
 * Components re-render only when this specific `fileId` transitions.
 */
export function useEditorDoc(
  fileId: string | null | undefined,
  store: EditorDocStore = editorDocStore,
): EditorDocRecord | null {
  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      fileId ? store.subscribeFile(fileId, onStoreChange) : () => {},
    [fileId, store],
  );
  return useSyncExternalStore(
    subscribe,
    () => store.getDoc(fileId),
    () => null,
  );
}
