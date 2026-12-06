import type { QueryClient } from "@tanstack/react-query";
import type { File } from "../types";
import { editorDocStore } from "./editorDocStore";
import { isFileRemoved } from "./fileRemovalEvents";

/**
 * Short-lived, one-shot handoff cache so ProjectEditor can pass a file it just
 * validated via `fileApi.get(id)` (last-opened restore or `?file=` deep link)
 * straight to Editor without a duplicate serial `GET /api/v1/files/{id}`.
 *
 * Stored in a tiny bounded 3-slot in-memory LRU Map (10-second TTL) instead of
 * React Query's 10-minute GC cache so large manuscript bodies are never pinned
 * in QueryClient heap across a long session. Strictly scoped by
 * `(userId, projectId, fileId)` and cleared on logout / account switch via
 * `clearPreloadedFileCache()`.
 *
 * Monotonic project/file mutation epochs also protect against in-flight hover
 * prefetches seeding stale content after an AI edit, stream, save, tree
 * refresh, or deletion started while the prefetch was still over the wire.
 */
export const PRELOADED_FILE_MAX_AGE_MS = 10_000;
export const MAX_PRELOADED_FILES = 3;

interface PreloadedFileEntry {
  userId: string;
  projectId: string;
  file: File;
  fetchedAt: number;
}

const preloadedFiles = new Map<string, PreloadedFileEntry>();

let globalMutationSeq = 0;
let globalClearEpoch = 0;
const projectMutationEpochs = new Map<string, number>();
const fileMutationEpochs = new Map<string, number>();

function fileEpochKey(projectId: string, fileId: string): string {
  return `${projectId}:${fileId}`;
}

function cacheKeyOf(userId: string | null, projectId: string, fileId: string): string {
  return `${userId ?? "anonymous"}\0${projectId}\0${fileId}`;
}

function pruneExpiredEntries(now: number): void {
  for (const [key, entry] of preloadedFiles) {
    if (now - entry.fetchedAt > PRELOADED_FILE_MAX_AGE_MS) {
      preloadedFiles.delete(key);
    }
  }
}

export function getPreloadedFileEpoch(projectId: string, fileId: string): number {
  return (
    globalClearEpoch +
    (projectMutationEpochs.get(projectId) ?? 0) +
    (fileMutationEpochs.get(fileEpochKey(projectId, fileId)) ?? 0)
  );
}

export function bumpFileMutationEpoch(projectId: string | null | undefined, fileId: string): void {
  if (!projectId) return;
  globalMutationSeq += 1;
  fileMutationEpochs.set(fileEpochKey(projectId, fileId), globalMutationSeq);
}

function bumpProjectMutationEpoch(projectId: string | null | undefined): void {
  if (!projectId) return;
  globalMutationSeq += 1;
  projectMutationEpochs.set(projectId, globalMutationSeq);
}

export function clearPreloadedFileCache(): void {
  preloadedFiles.clear();
  globalMutationSeq += 1;
  globalClearEpoch = globalMutationSeq;
}

export function preloadedFileQueryKey(
  userId: string | null,
  projectId: string,
  fileId: string,
) {
  return ["preloaded-file", userId ?? "anonymous", projectId, fileId] as const;
}

function hasCompleteFilePayload(file: File | null | undefined): file is File {
  return Boolean(
    file &&
    typeof file.id === "string" &&
    typeof file.project_id === "string" &&
    typeof file.content === "string",
  );
}

export function seedPreloadedFile(
  _queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  file: File,
  now: number = Date.now(),
  expectedEpoch?: number,
): void {
  if (!hasCompleteFilePayload(file)) return;
  if (file.project_id !== projectId) return;
  if (isFileRemoved(projectId, file.id)) return;
  if (editorDocStore.isStaleSnapshot(projectId, file)) return;
  if (expectedEpoch !== undefined && getPreloadedFileEpoch(projectId, file.id) !== expectedEpoch) {
    return;
  }

  pruneExpiredEntries(now);
  const key = cacheKeyOf(userId, projectId, file.id);
  preloadedFiles.delete(key);
  while (preloadedFiles.size >= MAX_PRELOADED_FILES) {
    const oldestKey = preloadedFiles.keys().next().value;
    if (oldestKey === undefined) break;
    preloadedFiles.delete(oldestKey);
  }
  preloadedFiles.set(key, {
    userId: userId ?? "anonymous",
    projectId,
    file,
    fetchedAt: now,
  });
}

export function peekPreloadedFile(
  _queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  fileId: string,
  now: number = Date.now(),
): File | null {
  const key = cacheKeyOf(userId, projectId, fileId);
  if (isFileRemoved(projectId, fileId)) {
    preloadedFiles.delete(key);
    return null;
  }
  const entry = preloadedFiles.get(key);
  if (!entry) return null;
  if (
    now - entry.fetchedAt > PRELOADED_FILE_MAX_AGE_MS ||
    entry.file.id !== fileId ||
    entry.file.project_id !== projectId ||
    !hasCompleteFilePayload(entry.file) ||
    editorDocStore.isStaleSnapshot(projectId, entry.file)
  ) {
    preloadedFiles.delete(key);
    return null;
  }
  // Touch LRU order on valid peek
  preloadedFiles.delete(key);
  preloadedFiles.set(key, entry);
  return entry.file;
}

export function consumePreloadedFile(
  _queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  fileId: string,
): void {
  bumpFileMutationEpoch(projectId, fileId);
  preloadedFiles.delete(cacheKeyOf(userId, projectId, fileId));
}

export function invalidatePreloadedFile(
  queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string | null | undefined,
  fileId: string,
): void {
  if (!projectId) return;
  consumePreloadedFile(queryClient, userId, projectId, fileId);
}

export function invalidatePreloadedProjectFiles(
  _queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string | null | undefined,
): void {
  if (!projectId) return;
  bumpProjectMutationEpoch(projectId);
  const prefix = `${userId ?? "anonymous"}\0${projectId}\0`;
  for (const key of preloadedFiles.keys()) {
    if (key.startsWith(prefix)) {
      preloadedFiles.delete(key);
    }
  }
}
