import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { File, FileTreeNode, Project } from '../../types';
import {
  LEGACY_WORKBENCH_SWR_PREFIX,
  clearWorkbenchSwrCache,
  getWorkbenchSwrFileKey,
  getWorkbenchSwrKey,
  invalidateWorkbenchSwrInitialFile,
  readWorkbenchSwr,
  removeWorkbenchSwr,
  updateWorkbenchSwrInitialFile,
  writeWorkbenchSwr,
} from '../workbenchSwrCache';

const sampleProject: Project = {
  id: 'proj-1',
  name: '长篇测试',
  project_type: 'novel',
  created_at: '2026-12-05T00:00:00Z',
  updated_at: '2026-12-05T00:00:00Z',
};

const largeTree: FileTreeNode[] = [
  {
    id: 'folder-drafts',
    title: '正文',
    file_type: 'folder',
    parent_id: null,
    order: 0,
    children: Array.from({ length: 200 }, (_, i) => ({
      id: `chap-${i + 1}`,
      title: `第${i + 1}章`,
      file_type: 'draft',
      parent_id: 'folder-drafts',
      order: i,
      children: [],
    })),
  },
];

const sampleFile: File = {
  id: 'chap-1',
  project_id: 'proj-1',
  title: '第1章',
  file_type: 'draft',
  content: '正文初稿',
  order: 0,
  parent_id: 'folder-drafts',
  revision: 1,
  created_at: '2026-12-05T00:00:00Z',
  updated_at: '2026-12-05T00:00:00Z',
};

describe('workbenchSwrCache split-key storage (Wave 2)', () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  it('stores project+tree and initial_file under separate keys and skips rewriting the tree key on chapter save', () => {
    const store = new Map<string, string>();
    const setItemSpy = vi.fn((key: string, value: string) => {
      store.set(key, value);
    });
    const getItemSpy = vi.fn((key: string) => store.get(key) ?? null);
    const instrumentedStorage: Storage = {
      get length() {
        return store.size;
      },
      clear: () => store.clear(),
      getItem: getItemSpy,
      key: (index: number) => Array.from(store.keys())[index] ?? null,
      removeItem: (key: string) => {
        store.delete(key);
      },
      setItem: setItemSpy,
    };
    const originalDescriptor = Object.getOwnPropertyDescriptor(window, 'sessionStorage');
    Object.defineProperty(window, 'sessionStorage', {
      configurable: true,
      value: instrumentedStorage,
    });
    try {
      const now = Date.now();
      const treeKey = getWorkbenchSwrKey('u1', 'proj-1');
      const fileKey = getWorkbenchSwrFileKey('u1', 'proj-1');

      expect(treeKey).not.toBe(fileKey);
      expect(
        writeWorkbenchSwr('u1', 'proj-1', {
          project: sampleProject,
          files: largeTree,
          initial_file: sampleFile,
        }, now),
      ).toBe(true);

      expect(window.sessionStorage.getItem(treeKey)).not.toBeNull();
      expect(window.sessionStorage.getItem(fileKey)).not.toBeNull();
      expect(JSON.parse(window.sessionStorage.getItem(treeKey)!)).not.toHaveProperty('initial_file');

      setItemSpy.mockClear();
      getItemSpy.mockClear();

      updateWorkbenchSwrInitialFile('u1', 'proj-1', {
        ...sampleFile,
        content: '正文已修改保存',
        revision: 2,
        updated_at: '2026-12-05T00:05:00Z',
      });

      // Tree key MUST NOT be read or rewritten on chapter save!
      const treeWrites = setItemSpy.mock.calls.filter(([k]) => k === treeKey);
      const fileWrites = setItemSpy.mock.calls.filter(([k]) => k === fileKey);
      const treeReads = getItemSpy.mock.calls.filter(([k]) => k === treeKey);
      expect(treeWrites).toHaveLength(0);
      expect(treeReads).toHaveLength(0);
      expect(fileWrites).toHaveLength(1);

      const readBack = readWorkbenchSwr('u1', 'proj-1', now + 1000);
      expect(readBack?.initial_file?.content).toBe('正文已修改保存');
      expect(readBack?.files[0].children).toHaveLength(200);
    } finally {
      if (originalDescriptor) {
        Object.defineProperty(window, 'sessionStorage', originalDescriptor);
      }
    }
  });

  it('invalidates only the file key without rewriting the tree key, and cleans up legacy v1 keys', () => {
    const now = Date.now();
    const treeKey = getWorkbenchSwrKey('u1', 'proj-1');
    const fileKey = getWorkbenchSwrFileKey('u1', 'proj-1');
    const legacyKey = `${LEGACY_WORKBENCH_SWR_PREFIX}u1:proj-legacy`;

    sessionStorage.setItem(
      legacyKey,
      JSON.stringify({
        schema: 1,
        userId: 'u1',
        projectId: 'proj-legacy',
        cachedAt: now,
        project: { ...sampleProject, id: 'proj-legacy' },
        files: [],
        initial_file: null,
      }),
    );
    expect(readWorkbenchSwr('u1', 'proj-legacy', now)?.project.id).toBe('proj-legacy');

    writeWorkbenchSwr('u1', 'proj-1', {
      project: sampleProject,
      files: largeTree,
      initial_file: sampleFile,
    }, now);

    const setItemSpy = vi.spyOn(Object.getPrototypeOf(window.sessionStorage) as Storage, 'setItem');
    invalidateWorkbenchSwrInitialFile('u1', 'proj-1', 'chap-1');
    expect(setItemSpy).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(fileKey)).toBeNull();
    expect(sessionStorage.getItem(treeKey)).not.toBeNull();
    expect(readWorkbenchSwr('u1', 'proj-1', now)?.initial_file).toBeNull();

    removeWorkbenchSwr('u1', 'proj-1');
    expect(sessionStorage.getItem(treeKey)).toBeNull();

    clearWorkbenchSwrCache();
    expect(sessionStorage.getItem(legacyKey)).toBeNull();
  });
});
