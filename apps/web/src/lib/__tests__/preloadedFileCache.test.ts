import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it } from 'vitest';
import type { File } from '../../types';
import { editorDocStore } from '../editorDocStore';
import {
  MAX_PRELOADED_FILES,
  PRELOADED_FILE_MAX_AGE_MS,
  bumpFileMutationEpoch,
  clearPreloadedFileCache,
  getPreloadedFileEpoch,
  invalidatePreloadedFile,
  peekPreloadedFile,
  seedPreloadedFile,
} from '../preloadedFileCache';

function makeFile(id: string, projectId = 'proj-1', content = `Body ${id}`): File {
  return {
    id,
    project_id: projectId,
    title: `Title ${id}`,
    file_type: 'draft',
    content,
    order: 0,
    parent_id: null,
    revision: 1,
    created_at: '2026-12-05T00:00:00Z',
    updated_at: '2026-12-05T00:00:00Z',
  };
}

describe('preloadedFileCache bounded 3-slot LRU & 10s TTL (detached from QueryClient)', () => {
  beforeEach(() => {
    clearPreloadedFileCache();
    editorDocStore.reset();
  });

  it('caps resident entries at 3 slots (LRU) and stores zero payloads inside QueryClient', () => {
    const qc = new QueryClient();
    const now = 1_700_000_000_000;

    expect(MAX_PRELOADED_FILES).toBe(3);
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f1'), now);
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f2'), now + 1);
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f3'), now + 2);

    // Touch f1 via peek so f2 becomes LRU oldest
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now + 3)?.id).toBe('f1');

    // Seeding f4 evicts f2 while keeping f1, f3, f4
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f4'), now + 4);
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f2', now + 5)).toBeNull();
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now + 5)?.id).toBe('f1');
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f3', now + 5)?.id).toBe('f3');
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f4', now + 5)?.id).toBe('f4');

    // Nothing was pinned into React Query's 10-minute GC cache
    expect(qc.getQueryCache().getAll()).toHaveLength(0);
  });

  it('expires entries after PRELOADED_FILE_MAX_AGE_MS (10s) and clears cleanly on logout/account switch', () => {
    const qc = new QueryClient();
    const now = 1_700_000_000_000;

    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f1'), now);
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now + PRELOADED_FILE_MAX_AGE_MS)?.id).toBe('f1');
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now + PRELOADED_FILE_MAX_AGE_MS + 1)).toBeNull();

    const epochBeforeClear = getPreloadedFileEpoch('proj-1', 'f2');
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f2'), now);
    clearPreloadedFileCache();
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f2', now)).toBeNull();
    // Stale in-flight prefetch captured before clear is rejected
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f2'), now, epochBeforeClear);
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f2', now)).toBeNull();
  });

  it('keeps bumpFileMutationEpoch and invalidatePreloadedFile contracts intact', () => {
    const qc = new QueryClient();
    const now = 1_700_000_000_000;

    const epoch = getPreloadedFileEpoch('proj-1', 'f1');
    bumpFileMutationEpoch('proj-1', 'f1');
    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f1'), now, epoch);
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now)).toBeNull();

    seedPreloadedFile(qc, 'u1', 'proj-1', makeFile('f1'), now);
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now)?.id).toBe('f1');
    invalidatePreloadedFile(qc, 'u1', 'proj-1', 'f1');
    expect(peekPreloadedFile(qc, 'u1', 'proj-1', 'f1', now)).toBeNull();
  });
});
