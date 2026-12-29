import { StrictMode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FileSearchProvider } from '../../../contexts/FileSearchContext';
import { ApiError } from '../../../lib/apiClient';
import { FileTreePane } from '../FileTreePane';

const mocks = vi.hoisted(() => ({
  select: vi.fn(),
  refreshTree: vi.fn(),
  uploadDraft: vi.fn(),
  uploadFile: vi.fn(),
  switchToEditor: vi.fn(),
  clearSearch: vi.fn(),
  getTree: vi.fn(),
  getFile: vi.fn(),
  loggerError: vi.fn(),
  createFile: vi.fn(),
  deleteFile: vi.fn(),
  toastError: vi.fn(),
  toastInfo: vi.fn(),
  addMaterial: vi.fn(() => true),
  isAtLimit: false,
  projectId: 'project-1' as string | null,
  fileTreeVersion: 0,
  selectedItem: null as { id: string; type: string; title: string } | null,
  results: [{ id: 'draft-1', fileType: 'draft', title: 'Draft' }],
  isMobile: false,
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { chars?: string; limit?: string; folder?: string }) =>
      options?.chars ? [key, options.chars, options.limit, options.folder].join('|') : key,
  }),
}));
vi.mock('../../../contexts/ProjectContext', () => ({
  useProject: () => ({ currentProjectId: mocks.projectId, selectedItem: mocks.selectedItem, setSelectedItem: mocks.select, fileTreeVersion: mocks.fileTreeVersion, triggerFileTreeRefresh: mocks.refreshTree }),
}));
vi.mock('../../../contexts/MobileLayoutContext', () => ({
  useMobileLayout: () => ({ isMobile: mocks.isMobile, switchToEditor: mocks.switchToEditor }),
}));
vi.mock('../../../contexts/MaterialAttachmentContext', () => ({
  MAX_ATTACHED_MATERIALS: 5,
  useMaterialAttachment: () => ({ addMaterial: mocks.addMaterial, removeMaterial: vi.fn(), isMaterialAttached: () => false, isAtLimit: mocks.isAtLimit }),
}));
vi.mock('../../../lib/api', () => ({
  fileApi: { get: mocks.getFile, getTree: mocks.getTree, create: mocks.createFile, delete: mocks.deleteFile, uploadDraft: mocks.uploadDraft, upload: mocks.uploadFile },
}));
vi.mock('../../../lib/toast', () => ({ toast: { error: mocks.toastError, success: vi.fn(), info: mocks.toastInfo } }));
vi.mock('../../../lib/logger', () => ({ logger: { error: mocks.loggerError } }));
vi.mock('../../../hooks/useFileSearch', () => ({
  useFileSearch: () => ({ results: mocks.results, isSearching: false, clearSearch: mocks.clearSearch }),
}));
vi.mock('../../SearchResultsDropdown', () => ({
  default: ({ onClose }: { onClose: () => void }) => <div data-testid="search-results"><button onClick={onClose}>Close results</button></div>,
}));

async function openSearch() {
  render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
  const input = await screen.findByRole('searchbox');
  fireEvent.change(input, { target: { value: 'Draft' } });
  expect(screen.getByTestId('search-results')).toBeInTheDocument();
  return input;
}

describe('FileTreePane search navigation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.getTree.mockResolvedValue({ tree: [{ id: 'draft-1', title: 'Draft', file_type: 'draft', children: [] }] });
  });

  it('does not focus/open search merely because a project is loaded', async () => {
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    expect(await screen.findByRole('searchbox')).not.toHaveFocus();
  });

  it.each([{ isComposing: true }, { keyCode: 229 }])('ignores native composition navigation %o without cancelling IME', async (flags) => {
    await openSearch();
    const event = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...flags });
    fireEvent(window, event);
    expect(event.defaultPrevented).toBe(false);
    expect(mocks.select).not.toHaveBeenCalled();
    expect(screen.getByTestId('search-results')).toBeInTheDocument();
  });

  it('only selects after composition ends and closes results', async () => {
    const input = await openSearch();
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(mocks.select).not.toHaveBeenCalled();
    fireEvent.compositionEnd(input);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(mocks.select).toHaveBeenCalledTimes(1);
    expect(mocks.select).toHaveBeenCalledWith({ id: 'draft-1', type: 'draft', title: 'Draft' });
    expect(screen.queryByTestId('search-results')).not.toBeInTheDocument();
  });

  it.each(['escape', 'clear', 'close'])('closes results via %s', async (action) => {
    const input = await openSearch();
    if (action === 'escape') fireEvent.keyDown(input, { key: 'Escape' });
    if (action === 'clear') fireEvent.click(screen.getByRole('button', { name: 'common:clearSearch' }));
    if (action === 'close') fireEvent.click(screen.getByRole('button', { name: 'Close results' }));
    expect(screen.queryByTestId('search-results')).not.toBeInTheDocument();
  });

  it('closes and clears search on Escape even when search returns zero results', async () => {
    mocks.results = [];
    const input = await openSearch();
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByTestId('search-results')).not.toBeInTheDocument();
    expect(input).toHaveValue('');
    mocks.results = [{ id: 'draft-1', fileType: 'draft', title: 'Draft' }];
  });
});

describe('FileTreePane request cancellation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
  });

  it('handles the AbortError raised by an in-flight tree request on unmount', async () => {
    let requestSignal: AbortSignal | undefined;
    const abortError = new DOMException('The operation was aborted', 'AbortError');
    mocks.getTree.mockImplementation((_projectId: string, options: { signal: AbortSignal }) => {
      requestSignal = options.signal;
      return new Promise((_resolve, reject) => {
        options.signal.addEventListener('abort', () => reject(abortError), { once: true });
      });
    });
    const unhandled = vi.fn();
    window.addEventListener('unhandledrejection', unhandled);

    try {
      const view = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
      await waitFor(() => expect(mocks.getTree).toHaveBeenCalledTimes(1));
      view.unmount();
      await waitFor(() => expect(requestSignal?.aborted).toBe(true));
      await act(async () => {
        await Promise.resolve();
      });

      expect(mocks.loggerError).not.toHaveBeenCalled();
      expect(unhandled).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener('unhandledrejection', unhandled);
    }
  });

  it('aborts StrictMode and project-change requests without logging their rejections', async () => {
    const requests: Array<{
      projectId: string;
      signal: AbortSignal;
      resolve: (value: { tree: Array<{ id: string; title: string; file_type: string; children: never[] }> }) => void;
    }> = [];
    mocks.getTree.mockImplementation((projectId: string, options: { signal: AbortSignal }) => {
      return new Promise((resolve, reject) => {
        requests.push({ projectId, signal: options.signal, resolve });
        options.signal.addEventListener(
          'abort',
          () => reject(new DOMException('The operation was aborted', 'AbortError')),
          { once: true },
        );
      });
    });
    const unhandled = vi.fn();
    window.addEventListener('unhandledrejection', unhandled);

    try {
      const view = render(
        <StrictMode><FileSearchProvider><FileTreePane /></FileSearchProvider></StrictMode>,
      );
      await waitFor(() => expect(requests.length).toBeGreaterThanOrEqual(2));
      expect(requests[0].signal.aborted).toBe(true);

      mocks.projectId = 'project-2';
      view.rerender(
        <StrictMode><FileSearchProvider><FileTreePane /></FileSearchProvider></StrictMode>,
      );
      await waitFor(() => expect(requests.some((request) => request.projectId === 'project-2')).toBe(true));
      const currentRequest = [...requests].reverse().find((request) => request.projectId === 'project-2');
      expect(currentRequest).toBeDefined();
      expect(requests.filter((request) => request.projectId === 'project-1').every((request) => request.signal.aborted)).toBe(true);
      await act(async () => {
        currentRequest?.resolve({
          tree: [{ id: 'project-2-file', title: 'Project Two File', file_type: 'draft', children: [] }],
        });
      });

      expect(await screen.findByText('Project Two File')).toBeInTheDocument();
      expect(mocks.loggerError).not.toHaveBeenCalled();
      expect(unhandled).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener('unhandledrejection', unhandled);
    }
  });

  it('does not let a stale response overwrite the current project tree', async () => {
    const pending: Array<{
      projectId: string;
      resolve: (value: { tree: Array<{ id: string; title: string; file_type: string; children: never[] }> }) => void;
    }> = [];
    mocks.getTree.mockImplementation((projectId: string) => new Promise((resolve) => {
      pending.push({ projectId, resolve });
    }));

    const view = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await waitFor(() => expect(pending).toHaveLength(1));
    mocks.projectId = 'project-2';
    view.rerender(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await waitFor(() => expect(pending).toHaveLength(2));

    await act(async () => {
      pending[1].resolve({
        tree: [{ id: 'new-file', title: 'Current Project File', file_type: 'draft', children: [] }],
      });
    });
    expect(await screen.findByText('Current Project File')).toBeInTheDocument();
    await act(async () => {
      pending[0].resolve({
        tree: [{ id: 'old-file', title: 'Stale Project File', file_type: 'draft', children: [] }],
      });
      await Promise.resolve();
    });

    expect(screen.queryByText('Stale Project File')).not.toBeInTheDocument();
    expect(screen.getByText('Current Project File')).toBeInTheDocument();
    expect(mocks.loggerError).not.toHaveBeenCalled();
  });
});

describe('FileTreePane create placeholder', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
  });

  it('labels a new file in the script folder as a script, not a project', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'folder-script', title: '剧本', file_type: 'folder', children: [] }],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    fireEvent.click(await screen.findByTitle('common:create common:fileTypes.script'));
    expect(screen.getByPlaceholderText('editor:fileTree.newScript')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('editor:fileTree.newProject')).not.toBeInTheDocument();
  });
});

describe('FileTreePane English project template folders', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.createFile.mockResolvedValue({ id: 'outline-new' });
  });

  it.each(['Concept', 'Episode Outlines'])('creates outlines inside the %s template folder', async (title) => {
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'outline-folder', title, file_type: 'folder', children: [] }],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    fireEvent.click(await screen.findByTitle('common:create common:fileTypes.outline'));
    const input = screen.getByPlaceholderText('editor:fileTree.newOutline');
    fireEvent.change(input, { target: { value: 'Scene plan' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(mocks.createFile).toHaveBeenCalledWith('project-1', {
      title: 'Scene plan', file_type: 'outline', parent_id: 'outline-folder', content: '',
    }));
  });
});

describe('FileTreePane create/delete failures', () => {
  const tree = [{
    id: 'folder-characters',
    title: '角色',
    file_type: 'folder',
    children: [{ id: 'char-1', title: 'Lin Feng', file_type: 'character', children: [] }],
  }];

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.getTree.mockResolvedValue({ tree });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps a body-sized name and explains the limit without creating a file', async () => {
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    fireEvent.click(await screen.findByTitle('common:create common:fileTypes.character'));
    const input = screen.getByPlaceholderText('editor:fileTree.newCharacter');
    const title = '设定'.repeat(1600);
    fireEvent.change(input, { target: { value: title } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(mocks.createFile).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalledWith('editor:fileTree.titleTooLong');
    expect(input).toHaveValue(title);
  });

  it('shows the createFailed toast and keeps the typed name when creating a file fails', async () => {
    mocks.createFile.mockRejectedValue(new Error('server error'));
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    fireEvent.click(await screen.findByTitle('common:create common:fileTypes.character'));
    const input = screen.getByPlaceholderText('editor:fileTree.newCharacter');
    fireEvent.change(input, { target: { value: '  Su Yan  ' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalledWith('editor:fileTree.createFailed'));
    expect(mocks.createFile).toHaveBeenCalledWith('project-1', {
      title: 'Su Yan',
      file_type: 'character',
      parent_id: 'folder-characters',
      content: '',
    });
    // The create input stays open with the author's text so they can retry.
    expect(screen.getByPlaceholderText('editor:fileTree.newCharacter')).toHaveValue('  Su Yan  ');
    expect(mocks.getTree).toHaveBeenCalledTimes(1);
  });

  it('shows the deleteFailed toast and keeps the file in the tree when deleting fails', async () => {
    const nativeConfirm = vi.fn(() => true);
    vi.stubGlobal('confirm', nativeConfirm);
    mocks.deleteFile.mockRejectedValue(new Error('server error'));
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    expect(await screen.findByText('Lin Feng')).toBeInTheDocument();
    fireEvent.click(screen.getByTitle('common:delete'));

    const dialog = await screen.findByRole('dialog');
    expect(nativeConfirm).not.toHaveBeenCalled();
    expect(within(dialog).getByText('common:confirmDelete')).toBeInTheDocument();
    // The dialog names the file that is about to go.
    expect(within(dialog).getByText('Lin Feng')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'common:delete' }));

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalledWith('editor:fileTree.deleteFailed'));
    expect(mocks.deleteFile).toHaveBeenCalledWith('char-1');
    expect(mocks.select).not.toHaveBeenCalled();
    expect(screen.getByText('Lin Feng')).toBeInTheDocument();
    expect(mocks.getTree).toHaveBeenCalledTimes(1);
  });

  it('deletes only after the dialog is confirmed and keeps the file when cancelled', async () => {
    mocks.deleteFile.mockResolvedValue(undefined);
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    expect(await screen.findByText('Lin Feng')).toBeInTheDocument();

    fireEvent.click(screen.getByTitle('common:delete'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'common:cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mocks.deleteFile).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTitle('common:delete'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'common:delete' }));
    await waitFor(() => expect(mocks.deleteFile).toHaveBeenCalledWith('char-1'));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(mocks.getTree).toHaveBeenCalledTimes(2));
  });
});

describe('FileTreePane material attachment limit', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.isAtLimit = true;
    mocks.addMaterial.mockReturnValue(false);
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'snippet-1', title: 'Clue', file_type: 'snippet', children: [] }],
    });
  });

  afterEach(() => {
    mocks.isAtLimit = false;
    mocks.addMaterial.mockReturnValue(true);
    vi.unstubAllGlobals();
  });

  it('explains the limit in a toast instead of a native alert', async () => {
    const nativeAlert = vi.fn();
    vi.stubGlobal('alert', nativeAlert);
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    expect(await screen.findByText('Clue')).toBeInTheDocument();

    fireEvent.click(screen.getByTitle('editor:fileTree.addToChat'));

    expect(nativeAlert).not.toHaveBeenCalled();
    expect(mocks.toastInfo).toHaveBeenCalledWith('editor:fileTree.maxMaterials');
  });
});

describe('FileTreePane reveals the selected file', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
  });

  afterEach(() => {
    mocks.selectedItem = null;
  });

  it('expands nested folders down to a restored file, once', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [{
        id: 'folder-drafts',
        title: '正文',
        file_type: 'folder',
        children: [{
          id: 'folder-vol-2',
          title: '第二卷',
          file_type: 'folder',
          children: [{ id: 'draft-9', title: '第九章', file_type: 'draft', children: [] }],
        }],
      }],
    });
    mocks.selectedItem = { id: 'draft-9', type: 'draft', title: '第九章' };

    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);

    expect(await screen.findByText('第九章')).toBeInTheDocument();

    // The author can still collapse the folder afterwards.
    fireEvent.click(screen.getByText('第二卷'));
    await waitFor(() => expect(screen.queryByText('第九章')).not.toBeInTheDocument());
  });
});


describe('FileTreePane deletion validation', () => {
  const tree = [{ id: 'folder', title: 'Folder', file_type: 'folder', children: [
    { id: 'draft-1', title: 'Draft', file_type: 'draft', children: [] },
    { id: 'draft-2', title: 'Other draft', file_type: 'draft', children: [] },
  ] }];
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.fileTreeVersion = 0;
    mocks.selectedItem = { id: 'draft-1', type: 'draft', title: 'Draft' };
    mocks.getTree.mockResolvedValue({ tree });
  });
  afterEach(() => { mocks.selectedItem = null; mocks.fileTreeVersion = 0; });

  it('clears a selected descendant when its containing folder disappears on a successful refresh', async () => {
    const view = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await screen.findByText('Folder');
    mocks.getTree.mockResolvedValue({ tree: [] });
    mocks.fileTreeVersion = 1;
    view.rerender(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await waitFor(() => expect(mocks.select).toHaveBeenCalledWith(null));
  });

  it('keeps the selected survivor through a successful tree refresh', async () => {
    const view = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await screen.findByText('Folder');
    mocks.fileTreeVersion = 1;
    view.rerender(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await waitFor(() => expect(mocks.getTree).toHaveBeenCalledTimes(2));
    expect(mocks.select).not.toHaveBeenCalled();
  });

  it('does not clear a newer selection based on a tree request started for the previous selection', async () => {
    const view = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await screen.findByText('Folder');
    let resolve!: (value: { tree: unknown[] }) => void;
    mocks.getTree.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    mocks.fileTreeVersion = 1;
    view.rerender(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await waitFor(() => expect(mocks.getTree).toHaveBeenCalledTimes(2));
    mocks.selectedItem = { id: 'draft-2', type: 'draft', title: 'Other draft' };
    view.rerender(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await act(async () => resolve({ tree: [] }));
    expect(mocks.select).not.toHaveBeenCalled();
  });
});

describe('FileTreePane draft import on phones', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.getTree.mockResolvedValue({ tree: [{ id: 'drafts', title: '正文', file_type: 'folder', children: [] }] });
  });
  afterEach(() => {
    mocks.isMobile = false;
  });

  it.each([
    ['phone', true, 'opacity-100'],
    ['desktop', false, 'opacity-0'],
  ])('on a %s, the draft folder import button is always visible: %s', async (_name, isMobile, visibility) => {
    mocks.isMobile = isMobile;
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    const button = await screen.findByTestId('file-tree-upload-draft');
    expect(button.parentElement).toHaveClass(visibility);
  });
});

describe('FileTreePane draft import', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.getTree.mockResolvedValue({ tree: [{ id: 'drafts', title: '正文', file_type: 'folder', children: [] }] });
  });

  const pick = async () => {
    const { container } = render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await screen.findByTestId('file-tree-upload-draft');
    const input = container.querySelector('input[type="file"][multiple]') as HTMLInputElement;
    const file = new File(['第一章 开端\n正文'], 'book.txt', { type: 'text/plain' });
    await act(async () => { fireEvent.change(input, { target: { files: [file] } }); });
  };

  it('refreshes the shared file tree after importing chapters, so the rest of the workbench follows', async () => {
    mocks.uploadDraft.mockResolvedValue({ files: [{ id: 'draft-1', title: '第一章 开端', file_type: 'draft' }], total: 1, errors: [] });
    await pick();

    await waitFor(() => expect(mocks.refreshTree).toHaveBeenCalledTimes(1));
    expect(mocks.uploadDraft).toHaveBeenCalledWith('project-1', expect.any(File));
  });

  it('asks for no refresh when the import failed outright', async () => {
    mocks.uploadDraft.mockRejectedValue(new Error('offline'));
    await pick();

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalled());
    expect(mocks.refreshTree).not.toHaveBeenCalled();
  });
});

describe('FileTreePane empty folder hints', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
  });

  it.each([
    ['a brand-new work with no file', [], 0],
    ['a work that already has a chapter', [{ id: 'draft-1', title: '第一章', file_type: 'draft', children: [] }], 1],
  ])('in %s, shows %s empty-folder hints', async (_name, drafts, hints) => {
    mocks.getTree.mockResolvedValue({
      tree: [
        { id: 'drafts', title: '正文', file_type: 'folder', children: drafts },
        { id: 'outlines', title: '大纲', file_type: 'folder', children: [] },
      ],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);

    expect(await screen.findByText('大纲')).toBeInTheDocument();
    expect(screen.queryAllByText('editor:fileTree.emptyFolder')).toHaveLength(hints);
  });
});

describe('FileTreePane keyboard tree navigation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
  });

  it('moves between visible rows and opens, closes and leaves folders with the arrow keys', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [
        { id: 'outlines', title: '大纲', file_type: 'folder', children: [] },
        { id: 'drafts', title: '正文', file_type: 'folder', children: [{ id: 'draft-1', title: '第一章', file_type: 'draft', children: [] }] },
      ],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    const row = async (title: string) => (await screen.findByText(title)).closest<HTMLElement>('[role="treeitem"]')!;
    const outlines = await row('大纲');
    const drafts = await row('正文');

    outlines.focus();
    fireEvent.keyDown(outlines, { key: 'ArrowDown' });
    expect(drafts).toHaveFocus();
    fireEvent.keyDown(drafts, { key: 'ArrowRight' });
    expect(await row('第一章')).toHaveFocus();
    fireEvent.keyDown(await row('第一章'), { key: 'ArrowLeft' });
    expect(drafts).toHaveFocus();
    fireEvent.keyDown(drafts, { key: 'ArrowLeft' });
    await waitFor(() => expect(drafts).toHaveAttribute('aria-expanded', 'false'));
    expect(screen.queryByText('第一章')).not.toBeInTheDocument();
    fireEvent.keyDown(drafts, { key: 'ArrowRight' });
    await waitFor(() => expect(drafts).toHaveAttribute('aria-expanded', 'true'));
    expect(drafts).toHaveFocus();
    fireEvent.keyDown(drafts, { key: 'End' });
    expect(await row('第一章')).toHaveFocus();
    fireEvent.keyDown(await row('第一章'), { key: 'Home' });
    expect(outlines).toHaveFocus();
    fireEvent.keyDown(outlines, { key: 'ArrowUp' });
    expect(outlines).toHaveFocus();
    // Moving focus never opens a file.
    expect(mocks.select).not.toHaveBeenCalled();
  });
});

describe('FileTreePane material and draft inline create vs upload split', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.createFile.mockResolvedValue({ id: 'new-file-1' });
    mocks.uploadFile.mockResolvedValue({ id: 'uploaded-snippet-1' });
  });

  it('supports inline snippet creation AND separate .txt/.md upload on the 素材 folder', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'project-1-material-folder', title: '素材', file_type: 'folder', children: [] }],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);

    const createBtn = await screen.findByTestId('file-tree-create-child');
    const uploadBtn = screen.getByTestId('file-tree-upload-material');
    expect(createBtn).toHaveAttribute('aria-label', 'common:create common:fileTypes.snippet');
    expect(uploadBtn).toHaveAttribute('aria-label', 'editor:fileTree.uploadMaterial');

    // Clicking + opens inline create for snippet
    fireEvent.click(createBtn);
    const input = screen.getByPlaceholderText('editor:fileTree.newSnippet');
    fireEvent.change(input, { target: { value: '海风歌词片段' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(mocks.createFile).toHaveBeenCalledWith('project-1', {
      title: '海风歌词片段',
      file_type: 'snippet',
      parent_id: 'project-1-material-folder',
      content: '',
    }));

    // Clicking the separate Upload button triggers the hidden .txt,.md file input
    const inputClickSpy = vi.spyOn(HTMLInputElement.prototype, 'click');
    fireEvent.click(uploadBtn);
    expect(inputClickSpy).toHaveBeenCalled();
    inputClickSpy.mockRestore();

    const fileInput = document.querySelector('input[type="file"][accept=".txt,.md"]') as HTMLInputElement;
    const file = new File(['诗句'], 'poem.md', { type: 'text/markdown' });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [file] } });
    });
    await waitFor(() => expect(mocks.uploadFile).toHaveBeenCalledWith('project-1', file));
  });

  it.each([
    ['points to the manuscript import when it can take the file', 234567, true, false,
      ['editor:fileTree.uploadTooLongUseImport|234,567|200,000|正文', { long: true }]],
    ['omits the import when the file is over that limit too', 2100000, true, false,
      ['editor:fileTree.uploadTooLong|2,100,000|200,000|', { long: true }]],
    ['omits the import when the project has no manuscript folder', 234567, false, false,
      ['editor:fileTree.uploadTooLong|234,567|200,000|', { long: true }]],
    ['omits the import in the mobile tree, which has no such button', 234567, true, true, null],
  ])('states the size and the limit of a too long upload: %s', async (_name, charCount, hasDrafts, mobile, toast) => {
    localStorage.setItem('zenstory-language', 'en');
    mocks.getTree.mockResolvedValue({
      tree: [
        { id: 'project-1-material-folder', title: '素材', file_type: 'folder', children: [] },
        ...(hasDrafts ? [{ id: 'project-1-draft-folder', title: '正文', file_type: 'folder', children: [] }] : []),
      ],
    });
    mocks.uploadFile.mockRejectedValue(
      new ApiError(400, 'ERR_FILE_CONTENT_TOO_LONG', { char_count: charCount, limit: 200000 }),
    );
    render(<FileSearchProvider><FileTreePane variant={mobile ? 'mobile' : undefined} /></FileSearchProvider>);
    await screen.findByTestId('file-tree-upload-material');

    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(['x'], 'book.txt', { type: 'text/plain' })] },
    });
    if (toast) {
      await waitFor(() => expect(mocks.toastError).toHaveBeenCalledWith(...toast));
    } else {
      expect(await screen.findByText('editor:fileTree.uploadTooLong|234,567|200,000|')).toBeInTheDocument();
      expect(mocks.toastError).not.toHaveBeenCalled();
    }
  });

  it('keeps the plain message when the server does not state the size and the limit', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'project-1-material-folder', title: '素材', file_type: 'folder', children: [] }],
    });
    const error = new ApiError(400, 'ERR_FILE_CONTENT_TOO_LONG');
    mocks.uploadFile.mockRejectedValue(error);
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);
    await screen.findByTestId('file-tree-upload-material');
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(['x'], 'book.txt', { type: 'text/plain' })] },
    });
    await waitFor(() => expect(mocks.toastError).toHaveBeenCalledWith(error.message));
  });

  it('supports inline chapter creation alongside draft upload on the desktop 正文 folder', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [{ id: 'project-1-draft-folder', title: '正文', file_type: 'folder', children: [] }],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);

    const createBtn = await screen.findByTestId('file-tree-create-child');
    expect(screen.getByTestId('file-tree-upload-draft')).toBeInTheDocument();

    fireEvent.click(createBtn);
    const input = screen.getByPlaceholderText('editor:fileTree.newDraft');
    fireEvent.change(input, { target: { value: '第一章 序幕' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(mocks.createFile).toHaveBeenCalledWith('project-1', {
      title: '第一章 序幕',
      file_type: 'draft',
      parent_id: 'project-1-draft-folder',
      content: '',
    }));
  });

  it('pins folder counts to the trailing edge after row actions so 1-action and 2-action folders align', async () => {
    mocks.getTree.mockResolvedValue({
      tree: [
        { id: 'f-lore', title: '设定', file_type: 'folder', children: [] },
        { id: 'f-material', title: '素材', file_type: 'folder', children: [{ id: 's-1', title: '灵感', file_type: 'snippet', children: [] }] },
        { id: 'f-draft', title: '正文', file_type: 'folder', children: [] },
      ],
    });
    render(<FileSearchProvider><FileTreePane /></FileSearchProvider>);

    const rows = await screen.findAllByTestId('file-tree-node');
    const folderRows = rows.filter((row) => row.getAttribute('data-file-type') === 'folder');
    expect(folderRows).toHaveLength(3);

    for (const row of folderRows) {
      const count = within(row).getByTestId('file-tree-folder-count');
      // Count is always the trailing element in the row so varying action counts never shift it.
      expect(row.lastElementChild).toBe(count);
      expect(count).toHaveClass('tabular-nums', 'text-right');
    }
  });
});

describe('FileTreePane pointer-down prefetch', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.projectId = 'project-1';
    mocks.selectedItem = null;
    mocks.getTree.mockResolvedValue({
      tree: [{
        id: 'folder-drafts',
        title: '正文',
        file_type: 'folder',
        children: [{ id: 'draft-prefetch-1', title: '第一章', file_type: 'draft', children: [] }],
      }],
    });
    mocks.getFile.mockResolvedValue({
      id: 'draft-prefetch-1',
      project_id: 'project-1',
      title: '第一章',
      content: '正文内容',
      file_type: 'draft',
      updated_at: '2026-12-06T00:00:00Z',
    });
  });

  it('prefetches on primary pointerDown and ignores hover, secondary clicks, and action buttons', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <FileSearchProvider><FileTreePane /></FileSearchProvider>
      </QueryClientProvider>,
    );

    const chapterLabel = await screen.findByText('第一章');
    const row = chapterLabel.closest('[role="treeitem"]')!;

    fireEvent.pointerEnter(row);
    fireEvent.focus(row);
    fireEvent.pointerDown(row, { button: 2 });
    fireEvent.pointerDown(within(row as HTMLElement).getByTitle('common:delete'), { button: 0 });
    expect(mocks.getFile).not.toHaveBeenCalled();

    fireEvent.pointerDown(row, { button: 0 });
    await waitFor(() => expect(mocks.getFile).toHaveBeenCalledTimes(1));
    expect(mocks.getFile).toHaveBeenCalledWith('draft-prefetch-1');
  });
});
