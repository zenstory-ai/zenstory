import type { QueryClient } from "@tanstack/react-query";
import type { File } from "../types";
import { editorDocStore } from "./editorDocStore";
import { isFileRemoved } from "./fileRemovalEvents";

/**
 * Short-lived, one-shot handoff cache so ProjectEditor can pass a file it just
 * validated via `fileApi.get(id)` (last-opened restore or `?file=` deep link)
 * straight to Editor without a duplicate serial `GET /api/v1/files/{id}`.
 *
 * Strictly scoped by `(userId, projectId, fileId)` inside QueryClient (so
 * AuthIdentityQueryBoundary clears it on account switch) and removed on first
 * committed read so subsequent opens / refreshes always hit the live server.
 *
 * Monotonic project/file mutation epochs also protect against in-flight hover
 * prefetches seeding stale content after an AI edit, stream, save, tree
 * refresh, or deletion started while the prefetch was still over the wire.
 */
export const PRELOADED_FILE_MAX_AGE_MS = 10_000;

interface PreloadedFileEntry {
  file: File;
  fetchedAt: number;
}

let globalMutationSeq = 0;
const projectMutationEpochs = new Map<string, number>();
const fileMutationEpochs = new Map<string, number>();

function fileEpochKey(projectId: string, fileId: string): string {
  return `${projectId}:${fileId}`;
}

export function getPreloadedFileEpoch(projectId: string, fileId: string): number {
  return (projectMutationEpochs.get(projectId) ?? 0) + (fileMutationEpochs.get(fileEpochKey(projectId, fileId)) ?? 0);
}

function bumpFileMutationEpoch(projectId: string | null | undefined, fileId: string): void {
  if (!projectId) return;
  globalMutationSeq += 1;
  fileMutationEpochs.set(fileEpochKey(projectId, fileId), globalMutationSeq);
}

function bumpProjectMutationEpoch(projectId: string | null | undefined): void {
  if (!projectId) return;
  globalMutationSeq += 1;
  projectMutationEpochs.set(projectId, globalMutationSeq);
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
  queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  file: File,
  now: number = Date.now(),
  expectedEpoch?: number,
): void {
  if (!queryClient || !hasCompleteFilePayload(file)) return;
  if (file.project_id !== projectId) return;
  if (isFileRemoved(projectId, file.id)) return;
  if (editorDocStore.isStaleSnapshot(projectId, file)) return;
  if (expectedEpoch !== undefined && getPreloadedFileEpoch(projectId, file.id) !== expectedEpoch) {
    return;
  }
  queryClient.setQueryData<PreloadedFileEntry>(
    preloadedFileQueryKey(userId, projectId, file.id),
    { file, fetchedAt: now },
  );
}

export function peekPreloadedFile(
  queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  fileId: string,
  now: number = Date.now(),
): File | null {
  if (!queryClient) return null;
  if (isFileRemoved(projectId, fileId)) {
    queryClient.removeQueries({
      queryKey: preloadedFileQueryKey(userId, projectId, fileId),
      exact: true,
    });
    return null;
  }
  const key = preloadedFileQueryKey(userId, projectId, fileId);
  const entry = queryClient.getQueryData<PreloadedFileEntry>(key);
  if (!entry) return null;
  if (
    now - entry.fetchedAt > PRELOADED_FILE_MAX_AGE_MS ||
    entry.file.id !== fileId ||
    entry.file.project_id !== projectId ||
    !hasCompleteFilePayload(entry.file) ||
    editorDocStore.isStaleSnapshot(projectId, entry.file)
  ) {
    queryClient.removeQueries({ queryKey: key, exact: true });
    return null;
  }
  return entry.file;
}

export function consumePreloadedFile(
  queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string,
  fileId: string,
): void {
  bumpFileMutationEpoch(projectId, fileId);
  if (!queryClient) return;
  queryClient.removeQueries({
    queryKey: preloadedFileQueryKey(userId, projectId, fileId),
    exact: true,
  });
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
  queryClient: QueryClient | undefined,
  userId: string | null,
  projectId: string | null | undefined,
): void {
  if (!projectId) return;
  bumpProjectMutationEpoch(projectId);
  if (!queryClient) return;
  queryClient.removeQueries({
    queryKey: ["preloaded-file", userId ?? "anonymous", projectId],
  });
}
