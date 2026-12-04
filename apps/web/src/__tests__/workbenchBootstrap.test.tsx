import React, { StrictMode, createContext, useContext } from "react";
import { QueryClient, QueryClientContext, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, clearAuthStorage } from "../lib/apiClient";
import { setLastOpenedFile } from "../lib/lastOpenedFile";
import { createEditorDraftSnapshot, writeEditorDraftSnapshot } from "../lib/editorDraftRecovery";
import {
  AUTH_SESSION_USER_KEY, MAX_WORKBENCH_SWR_ENTRY_CHARS, MAX_WORKBENCH_SWR_PROJECTS, WORKBENCH_SWR_TTL_MS,
  clearAuthSessionUserSnapshot, clearWorkbenchSwrCache, getWorkbenchSwrKey, invalidateWorkbenchSwrInitialFile,
  readAuthSessionUserSnapshot, readWorkbenchSwr, removeWorkbenchSwr, updateWorkbenchSwrInitialFile,
  writeAuthSessionUserSnapshot, writeWorkbenchSwr,
} from "../lib/workbenchSwrCache";
import type { ProjectBootstrapResponse } from "../lib/api";
import type { File, FileTreeNode, Project, SelectedItem } from "../types";

const ProjectRevContext = createContext(0);

const mocks = vi.hoisted(() => ({
  getBootstrap: vi.fn(), projectGet: vi.fn(), projectGetAll: vi.fn(),
  fileGet: vi.fn(), fileGetTree: vi.fn(), fileUpdate: vi.fn(), getRecentMessages: vi.fn(),
  refreshProjects: vi.fn(), setCurrentProjectId: vi.fn(), setSelectedItem: vi.fn(), hydrateProject: vi.fn(),
  user: {
    id: "user-1", username: "writer1", email: "writer1@example.com",
    email_verified: true, is_active: true, is_superuser: false,
    created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-01T00:00:00Z",
  },
  project: {
    projects: [] as Project[], currentProject: null as Project | null, currentProjectId: null as string | null,
    loading: true, error: null as string | null, selectedItem: null as SelectedItem | null,
  },
}));

vi.mock("../lib/api", () => ({
  authApi: { login: vi.fn(), register: vi.fn(), verifyEmail: vi.fn(), resendVerification: vi.fn() },
  projectApi: { getBootstrap: mocks.getBootstrap, get: mocks.projectGet, getAll: mocks.projectGetAll, getProgress: vi.fn().mockResolvedValue([]) },
  fileApi: { get: mocks.fileGet, getTree: mocks.fileGetTree, create: vi.fn(), update: mocks.fileUpdate, delete: vi.fn(), upload: vi.fn() },
  fileVersionApi: { getVersions: vi.fn().mockResolvedValue({ total: 0, versions: [] }) },
}));
vi.mock("../lib/chatApi", () => ({ getRecentMessages: mocks.getRecentMessages, createNewSession: vi.fn(), submitMessageFeedback: vi.fn() }));
vi.mock("../lib/analytics", () => ({ identifyUser: vi.fn(), resetAnalytics: vi.fn(), trackEvent: vi.fn(), captureException: vi.fn() }));
vi.mock("../lib/upgradeAnalytics", () => ({ trackUpgradeExpose: vi.fn(), trackUpgradeClick: vi.fn(), clearPendingUpgradeFunnelEvents: vi.fn() }));
vi.mock("../lib/activationEvents", () => ({ rearmAiFileOpened: vi.fn(), reportActivationEvent: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../lib/toast", () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }));
vi.mock("../lib/logger", () => ({ logger: { log: vi.fn(), warn: vi.fn(), error: vi.fn() } }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: "zh" } }) }));
vi.mock("../components/FirstWorkGuidance", () => ({ FirstWorkOpenTracker: () => null, FirstWorkGuidance: () => null }));
vi.mock("../components/PageLoader", () => ({ PageLoader: () => <div data-testid="page-loader">Loading</div> }));
vi.mock("../contexts/MaterialLibraryContext", () => ({ useMaterialLibraryContext: () => ({ preview: null }) }));
vi.mock("../contexts/MaterialAttachmentContext", () => ({
  useMaterialAttachment: () => ({ addMaterial: vi.fn(), isMaterialAttached: () => false, isAtLimit: false, maxMaterials: 5 }),
}));
vi.mock("../contexts/TextQuoteContext", () => ({ useTextQuote: () => ({ addQuote: vi.fn() }) }));
vi.mock("../contexts/AuthContext", async () => ({
  ...(await vi.importActual<typeof import("../contexts/AuthContext")>("../contexts/AuthContext")),
  useAuth: () => ({ user: mocks.user, loading: false }),
  useOptionalAuth: () => ({ user: mocks.user, loading: false }),
}));
vi.mock("../contexts/ProjectContext", () => ({
  useProject: () => {
    useContext(ProjectRevContext);
    return {
      ...mocks.project,
      setCurrentProjectId: mocks.setCurrentProjectId, setSelectedItem: mocks.setSelectedItem,
      refreshProjects: mocks.refreshProjects, hydrateProject: mocks.hydrateProject,
      fileTreeVersion: 0, triggerFileTreeRefresh: vi.fn(), editorRefreshVersion: 0,
      lastEditedFileId: null, aiEditingFileId: null, isChatStreaming: false, requestAgentUiAction: vi.fn(),
      streamingFileId: null, streamingContent: "", diffReviewState: null,
      enterDiffReview: vi.fn(), acceptEdit: vi.fn(), rejectEdit: vi.fn(), resetEdit: vi.fn(),
      acceptAllEdits: vi.fn(), rejectAllEdits: vi.fn(), exitDiffReview: vi.fn(), applyDiffReviewChanges: () => "",
    };
  },
}));

function FileTreeProbe() {
  const { tree, isInitialLoad } = useFileTree();
  return (
    <div data-testid="file-tree-probe" data-initial-load={String(isInitialLoad)}>
      {tree.map((node) => <span key={node.id}>{node.title}</span>)}
    </div>
  );
}

vi.mock("../components/ChatPanel", () => ({
  ChatPanel: function ChatBootstrapProbe() {
    const queryClient = useContext(QueryClientContext);
    const [messages, setMessages] = React.useState<Array<{ id: string; content: string }>>([]);
    const [hasMore, setHasMore] = React.useState(false);
    React.useEffect(() => {
      let cancelled = false;
      const pending = peekBootstrappedChat(queryClient, mocks.user.id, "project-1");
      if (!pending) return;
      void pending.promise.then((res) => {
        if (cancelled || !res?.chatReady) return;
        markBootstrappedChatConsumed(queryClient, mocks.user.id, "project-1", pending);
        setMessages(res.data.recent_messages.map((m) => ({ id: m.id, content: m.content })));
        setHasMore(res.data.has_more_messages);
      });
      return () => { cancelled = true; };
    }, [queryClient]);
    return (
      <div data-testid="chat-panel" data-has-more={String(hasMore)}>
        {messages.map((m) => <span key={m.id}>{m.content}</span>)}
      </div>
    );
  },
}));

vi.mock("../components/Layout", () => ({
  Layout: ({ middle, right }: { middle: React.ReactNode; right: React.ReactNode }) => (
    <div data-testid="workbench-layout"><FileTreeProbe />{middle}{right}</div>
  ),
}));

import ProjectEditor from "../pages/ProjectEditor";
import { useFileTree } from "../hooks/useFileTree";
import {
  BOOTSTRAP_HANDOFF_MAX_AGE_MS, WORKBENCH_BOOTSTRAP_FAILED_EVENT, WORKBENCH_FRESH_FILE_EVENT,
  clearWorkbenchSwrSyncRequired, consumeWorkbenchSwrSyncRequired, evictProjectBootstrapHandoff,
  fetchProjectBootstrapWithFallback, isBootstrapEndpointMissingError, isValidProjectBootstrapResponse,
  markBootstrappedChatConsumed, markBootstrappedFileTreeConsumed, markWorkbenchSwrSyncRequired,
  peekBootstrappedChat, peekBootstrappedFileTree, startProjectBootstrap,
} from "../lib/workbenchBootstrap";

const sampleProject: Project = {
  id: "project-1", name: "加速测试小说", project_type: "novel",
  created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-26T00:00:00Z",
};
const sampleTree: FileTreeNode[] = [{
  id: "folder-drafts", title: "正文", file_type: "folder", parent_id: null, order: 1, metadata: null,
  children: [{ id: "file-7", title: "第七章", file_type: "draft", parent_id: "folder-drafts", order: 1, content: "", metadata: null, children: [] }],
}];
const sampleFile: File = {
  id: "file-7", project_id: "project-1", title: "第七章", content: "服务端第七章正文。",
  file_type: "draft", parent_id: "folder-drafts", order: 1, file_metadata: null,
  created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-26T08:00:00Z",
};
const sampleBootstrap: ProjectBootstrapResponse = {
  project: sampleProject, files: sampleTree, initial_file: sampleFile,
  chat_session: { id: "session-1", user_id: "user-1", project_id: "project-1", title: "AI 助手对话", is_active: true, message_count: 20, created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-26T08:00:00Z" },
  recent_messages: [{ id: "msg-1", session_id: "session-1", role: "assistant", content: "上次我们写到第七章转折点。", tool_calls: null, metadata: null, created_at: "2026-11-26T07:59:00Z" }],
  has_more_messages: true,
};

const makeQC = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
const editorInput = () => screen.getByPlaceholderText("editor:placeholder.contentPlaceholder");
const findEditorInput = () => screen.findByPlaceholderText("editor:placeholder.contentPlaceholder");
const resetProjectState = () => {
  Object.assign(mocks.project, { projects: [], currentProject: null, currentProjectId: null, loading: true, error: null, selectedItem: null });
};
const seedSwr = (initial_file: File | null = sampleFile, userId = "user-1", projectId = "project-1") =>
  writeWorkbenchSwr(userId, projectId, { project: sampleProject, files: sampleTree, initial_file });

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe("Workbench /bootstrap single-call boot, 404 fallback, and SWR cache", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    resetProjectState();
    mocks.getBootstrap.mockReset();
    mocks.projectGet.mockReset();
    mocks.fileGet.mockReset();
    mocks.fileGetTree.mockReset();
    mocks.getRecentMessages.mockReset();
  });

  afterEach(() => { localStorage.clear(); sessionStorage.clear(); });

  function mountEditor(queryClient = makeQC(), options: { strict?: boolean; path?: string; clearSelectionOnSwitch?: boolean } = {}) {
    const listeners = new Set<() => void>();
    const notify = () => listeners.forEach((l) => l());
    let navigateFn: ((to: string) => void) | null = null;

    function NavHarness() {
      const nav = useNavigate();
      React.useLayoutEffect(() => { navigateFn = (to: string) => nav(to); }, [nav]);
      return null;
    }

    function StatefulHost() {
      const [rev, setRev] = React.useState(0);
      React.useLayoutEffect(() => {
        const l = () => setRev((v) => v + 1);
        listeners.add(l);
        return () => { listeners.delete(l); };
      }, []);
      const inner = (
        <QueryClientProvider client={queryClient}>
          <ProjectRevContext.Provider value={rev}>
            <MemoryRouter initialEntries={[options.path ?? "/project/project-1"]}>
              <NavHarness />
              <Routes><Route path="/project/:projectId" element={<ProjectEditor />} /></Routes>
            </MemoryRouter>
          </ProjectRevContext.Provider>
        </QueryClientProvider>
      );
      return options.strict ? <StrictMode>{inner}</StrictMode> : inner;
    }

    mocks.setCurrentProjectId.mockImplementation((id: string | null) => {
      const prev = mocks.project.currentProjectId;
      mocks.project.currentProjectId = id;
      mocks.project.currentProject = mocks.project.projects.find((p) => p.id === id) ?? null;
      if (options.clearSelectionOnSwitch && prev !== id) mocks.project.selectedItem = null;
      notify();
    });
    mocks.hydrateProject.mockImplementation((project: Project) => {
      mocks.project.projects = [...mocks.project.projects.filter((p) => p.id !== project.id), project];
      mocks.project.currentProjectId = project.id ?? null;
      mocks.project.currentProject = project;
      mocks.project.loading = false;
      notify();
    });
    mocks.setSelectedItem.mockImplementation((item: SelectedItem | null) => { mocks.project.selectedItem = item; notify(); });

    const view = render(<StatefulHost />);
    return { view, notify, navigate: (to: string) => navigateFn?.(to) };
  }

  it.each([
    { label: "cold boot", preHydrated: false },
    { label: "navigating from Dashboard to already-active project (P1-4)", preHydrated: true },
  ])("loads project, tree, file, and chat in ONE /bootstrap call with zero duplicate GETs ($label, StrictMode)", async ({ preHydrated }) => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    if (preHydrated) {
      Object.assign(mocks.project, { projects: [sampleProject], currentProject: sampleProject, currentProjectId: sampleProject.id, loading: false });
    }
    mocks.getBootstrap.mockResolvedValueOnce(sampleBootstrap);
    mountEditor(makeQC(), { strict: true });

    await waitFor(() => {
      expect(screen.getByTestId("workbench-layout")).toBeInTheDocument();
      expect(editorInput()).toHaveValue(sampleFile.content);
      expect(screen.getByText("正文")).toBeInTheDocument();
      expect(screen.getByText("上次我们写到第七章转折点。")).toBeInTheDocument();
      expect(screen.getByTestId("chat-panel")).toHaveAttribute("data-has-more", "true");
    });

    expect(mocks.getBootstrap).toHaveBeenCalledTimes(1);
    expect(mocks.getBootstrap).toHaveBeenCalledWith("project-1", { fileId: sampleFile.id, chatLimit: 15 });
    expect(mocks.projectGet).not.toHaveBeenCalled();
    expect(mocks.fileGetTree).not.toHaveBeenCalled();
    expect(mocks.fileGet).not.toHaveBeenCalled();
    expect(mocks.getRecentMessages).not.toHaveBeenCalled();

    const swr = readWorkbenchSwr("user-1", "project-1");
    expect(swr?.project.id).toBe("project-1");
    expect(swr?.initial_file?.updated_at).toBe(sampleFile.updated_at);
  });

  it.each([
    { label: "404 (old Railway backend)", setup: () => mocks.getBootstrap.mockRejectedValue(new ApiError(404, "Not Found")) },
    { label: "invalid payload shape", setup: () => mocks.getBootstrap.mockResolvedValue(sampleProject as unknown as ProjectBootstrapResponse) },
  ])("gracefully falls back to parallel legacy endpoints when /bootstrap returns $label", async ({ setup }) => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    setup();
    mocks.projectGet.mockResolvedValue(sampleProject);
    mocks.fileGetTree.mockResolvedValue({ tree: sampleTree });
    mocks.fileGet.mockResolvedValue(sampleFile);
    mocks.getRecentMessages.mockResolvedValue(sampleBootstrap.recent_messages);

    mountEditor();
    await waitFor(() => {
      expect(screen.getByTestId("workbench-layout")).toBeInTheDocument();
      expect(editorInput()).toHaveValue(sampleFile.content);
      expect(screen.getByText("正文")).toBeInTheDocument();
      expect(screen.getByText("上次我们写到第七章转折点。")).toBeInTheDocument();
    });

    expect(mocks.getBootstrap).toHaveBeenCalledTimes(1);
    expect(mocks.projectGet).toHaveBeenCalledWith("project-1");
    expect(mocks.fileGetTree).toHaveBeenCalledWith("project-1");
    expect(mocks.fileGet).toHaveBeenCalledWith(sampleFile.id);
    expect(mocks.getRecentMessages).toHaveBeenCalledWith("project-1", 16);
  });

  it("paints cached SWR immediately and reconciles fresh server version both asynchronously and before Editor mounts (P1-2)", async () => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    const staleFile: File = { ...sampleFile, content: "缓存里的旧版第七章。", updated_at: "2026-11-26T07:00:00Z" };
    seedSwr(staleFile);

    const pendingBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValueOnce(pendingBootstrap.promise);
    const { view } = mountEditor();

    await waitFor(() => {
      expect(screen.getByTestId("workbench-layout")).toBeInTheDocument();
      expect(screen.getByText("正文")).toBeInTheDocument();
      expect(editorInput()).toHaveValue("缓存里的旧版第七章。");
    });

    await act(async () => { pendingBootstrap.resolve(sampleBootstrap); await pendingBootstrap.promise; });
    await waitFor(() => expect(editorInput()).toHaveValue(sampleFile.content));
    expect(mocks.fileGet).not.toHaveBeenCalled();
    view.unmount();

    // Immediate microtask resolution before Editor finishes mounting SWR V1
    resetProjectState();
    seedSwr(staleFile);
    mocks.getBootstrap.mockResolvedValueOnce(sampleBootstrap);
    mountEditor();
    await waitFor(() => expect(editorInput()).toHaveValue(sampleFile.content));
    expect(mocks.fileGet).not.toHaveBeenCalled();
  });

  it("NEVER resolves an unsaved draft against stale SWR data; waits for authoritative /bootstrap and shows conflict recovery", async () => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    const staleFile: File = { ...sampleFile, content: "旧版正文 T1", updated_at: "2026-11-26T07:00:00Z" };
    seedSwr(staleFile);
    writeEditorDraftSnapshot(localStorage, createEditorDraftSnapshot({
      userId: "user-1", projectId: "project-1", fileId: sampleFile.id,
      title: sampleFile.title, content: "作者在 T1 上未保存的草稿。", baseUpdatedAt: staleFile.updated_at, reason: "page-exit",
    }));

    const pendingBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValue(pendingBootstrap.promise);
    mountEditor();

    await waitFor(() => expect(screen.getByTestId("workbench-layout")).toBeInTheDocument());
    expect(screen.queryByPlaceholderText("editor:placeholder.contentPlaceholder")).not.toBeInTheDocument();

    await act(async () => { pendingBootstrap.resolve(sampleBootstrap); await pendingBootstrap.promise; });
    await waitFor(() => {
      expect(editorInput()).toHaveValue(sampleFile.content);
      expect(screen.getByRole("button", { name: "editor:draftRecovery.restore" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "editor:draftRecovery.discard" })).toBeInTheDocument();
    });
    expect(mocks.fileGet).not.toHaveBeenCalled();
  });

  it("scopes SWR cache by userId, tolerates storage quota errors, and evicts all entries on logout", () => {
    seedSwr(sampleFile, "user-a", "project-1");
    writeAuthSessionUserSnapshot(mocks.user);

    expect(readWorkbenchSwr("user-b", "project-1")).toBeNull();
    expect(readWorkbenchSwr("user-a", "project-1")?.project.id).toBe("project-1");
    expect(readAuthSessionUserSnapshot()?.id).toBe("user-1");

    clearAuthStorage("user_initiated");
    expect(readWorkbenchSwr("user-a", "project-1")).toBeNull();
    expect(readAuthSessionUserSnapshot()).toBeNull();
    expect(sessionStorage.getItem(AUTH_SESSION_USER_KEY)).toBeNull();

    const originalSessionStorage = window.sessionStorage;
    vi.stubGlobal("sessionStorage", {
      length: 0, clear: vi.fn(), getItem: vi.fn(() => null), key: vi.fn(() => null), removeItem: vi.fn(),
      setItem: vi.fn(() => { throw new DOMException("QuotaExceededError", "QuotaExceededError"); }),
    } as Storage);
    try {
      expect(seedSwr(sampleFile, "user-a", "project-1")).toBe(false);
    } finally {
      vi.stubGlobal("sessionStorage", originalSessionStorage);
      clearWorkbenchSwrCache();
    }
  });

  it("never rolls back a newer saved edit T3 when slow /bootstrap returns T1, even across file-1 -> file-2 -> file-1 (P1-1)", async () => {
    const file1T1: File = { ...sampleFile, id: "file-1", title: "第一章", content: "旧正文 T1。", updated_at: "2026-11-26T07:00:00Z" };
    const file1T3: File = { ...file1T1, content: "慢速 bootstrap 返回前已保存的正文 T3。", updated_at: "2026-11-26T09:00:00Z" };
    const file2: File = { ...sampleFile, id: "file-2", title: "第二章", content: "第二章正文。", updated_at: "2026-11-26T08:30:00Z" };

    setLastOpenedFile("user-1", "project-1", file1T1.id);
    seedSwr(file1T1);
    const slowBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValueOnce(slowBootstrap.promise);
    mocks.fileUpdate.mockResolvedValueOnce(file1T3);
    mocks.fileGet.mockImplementation(async (id: string) => {
      if (id === file2.id) return file2;
      if (id === file1T1.id) return file1T3;
      throw new ApiError(404, "ERR_FILE_NOT_FOUND");
    });

    mountEditor();
    const input = await findEditorInput();
    expect(input).toHaveValue(file1T1.content);

    fireEvent.change(input, { target: { value: file1T3.content } });
    fireEvent.click(screen.getByRole("button", { name: "editor:save" }));
    await waitFor(() => expect(mocks.fileUpdate).toHaveBeenCalledTimes(1));

    await act(async () => { slowBootstrap.resolve({ ...sampleBootstrap, initial_file: file1T1 }); await slowBootstrap.promise; });
    await act(async () => Promise.resolve());
    expect(editorInput()).toHaveValue(file1T3.content);
    expect(screen.queryByRole("button", { name: "editor:draftRecovery.restore" })).not.toBeInTheDocument();

    act(() => mocks.setSelectedItem({ id: file2.id, title: file2.title, type: "draft" }));
    await waitFor(() => expect(editorInput()).toHaveValue(file2.content));
    act(() => mocks.setSelectedItem({ id: file1T1.id, title: file1T1.title, type: "draft" }));
    await waitFor(() => expect(editorInput()).toHaveValue(file1T3.content));
  });

  it("refetches fresh /bootstrap on A->B->A project revisit and clears stale selection on switch (P1-3)", async () => {
    const projectB: Project = { id: "project-2", name: "第二个作品", project_type: "short", created_at: "2026-11-02T00:00:00Z", updated_at: "2026-11-26T08:00:00Z" };
    const fileB: File = { ...sampleFile, id: "file-b1", project_id: "project-2", title: "B 第一章", content: "作品 B 正文。", parent_id: null };
    const updatedFileA: File = { ...sampleFile, content: "回到作品 A 后拉到的最新正文 V2。", updated_at: "2026-11-26T10:00:00Z" };

    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    setLastOpenedFile("user-1", "project-2", fileB.id);
    mocks.getBootstrap
      .mockResolvedValueOnce(sampleBootstrap)
      .mockResolvedValueOnce({ project: projectB, files: [], initial_file: fileB, chat_session: null, recent_messages: [], has_more_messages: false })
      .mockResolvedValueOnce({ ...sampleBootstrap, initial_file: updatedFileA });

    const { navigate } = mountEditor(makeQC(), { clearSelectionOnSwitch: true });
    await waitFor(() => expect(editorInput()).toHaveValue(sampleFile.content));
    expect(mocks.getBootstrap).toHaveBeenCalledTimes(1);

    await act(async () => navigate("/project/project-2"));
    await waitFor(() => expect(editorInput()).toHaveValue(fileB.content));
    expect(mocks.getBootstrap).toHaveBeenCalledTimes(2);

    await act(async () => navigate("/project/project-1"));
    await waitFor(() => expect(editorInput()).toHaveValue(updatedFileA.content));
    expect(mocks.getBootstrap).toHaveBeenCalledTimes(3);
  });

  it("writes through saved edits to workbenchSwrCache so reload within 15m never flashes pre-save text (P0-3a)", async () => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    const v1File: File = { ...sampleFile, content: "旧版正文 V1。", updated_at: "2026-11-26T07:00:00Z" };
    const v2SavedFile: File = { ...sampleFile, content: "保存后的最新正文 V2。", updated_at: "2026-11-26T09:30:00Z" };

    mocks.getBootstrap.mockResolvedValueOnce({ ...sampleBootstrap, initial_file: v1File });
    mocks.fileUpdate.mockResolvedValueOnce(v2SavedFile);
    const firstMount = mountEditor();

    const input = await findEditorInput();
    expect(input).toHaveValue("旧版正文 V1。");
    fireEvent.change(input, { target: { value: "保存后的最新正文 V2。" } });
    fireEvent.click(screen.getByRole("button", { name: "editor:save" }));
    await waitFor(() => expect(mocks.fileUpdate).toHaveBeenCalledTimes(1));

    const cached = readWorkbenchSwr("user-1", "project-1");
    expect(cached?.initial_file?.content).toBe("保存后的最新正文 V2。");
    expect(cached?.initial_file?.updated_at).toBe(v2SavedFile.updated_at);

    firstMount.view.unmount();
    resetProjectState();
    mocks.getBootstrap.mockReturnValueOnce(deferred<ProjectBootstrapResponse>().promise);
    mountEditor();
    await waitFor(() => expect(editorInput()).toHaveValue("保存后的最新正文 V2。"));
  });

  it("triggers fresh server sync and surfaces serverSyncIssue banner when /bootstrap fails transiently after SWR paint (P0-3b)", async () => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    const staleFile: File = { ...sampleFile, content: "缓存里的旧版正文。", updated_at: "2026-11-26T07:00:00Z" };
    seedSwr(staleFile);

    const pendingBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValueOnce(pendingBootstrap.promise);
    mocks.fileGet.mockResolvedValueOnce(sampleFile);
    const firstView = mountEditor();
    await waitFor(() => expect(editorInput()).toHaveValue("缓存里的旧版正文。"));

    await act(async () => { pendingBootstrap.reject(new ApiError(502, "Bad Gateway")); await Promise.resolve(); });
    await waitFor(() => {
      expect(mocks.fileGet).toHaveBeenCalledWith(sampleFile.id);
      expect(editorInput()).toHaveValue(sampleFile.content);
    });
    expect(readWorkbenchSwr("user-1", "project-1")?.initial_file?.content).toBe(sampleFile.content);
    firstView.view.unmount();

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      resetProjectState();
      seedSwr(staleFile);
      mocks.getBootstrap.mockRejectedValueOnce(new ApiError(503, "Service Unavailable"));
      mocks.fileGet.mockRejectedValue(new ApiError(503, "Service Unavailable"));
      const retryView = mountEditor();
      try {
        await waitFor(() => expect(editorInput()).toHaveValue("缓存里的旧版正文。"));
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        await waitFor(() => {
          expect(screen.getByText("editor:serverSyncFailed.message")).toBeInTheDocument();
          expect(screen.getByRole("button", { name: "editor:serverSyncFailed.retry" })).toBeInTheDocument();
        });
      } finally {
        retryView.view.unmount();
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("evicts SWR cache on /bootstrap 404 ERR_PROJECT_NOT_FOUND and clears auth on 400 ERR_AUTH_INACTIVE_USER", async () => {
    setLastOpenedFile("user-1", "project-1", sampleFile.id);
    seedSwr(sampleFile);
    const pendingBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValueOnce(pendingBootstrap.promise);
    const { view } = mountEditor();

    await waitFor(() => expect(screen.getByTestId("workbench-layout")).toBeInTheDocument());
    await act(async () => { pendingBootstrap.reject(new ApiError(404, "ERR_PROJECT_NOT_FOUND")); await Promise.resolve(); });
    await waitFor(() => expect(screen.getByText("projectNotFound")).toBeInTheDocument());
    expect(screen.queryByTestId("workbench-layout")).not.toBeInTheDocument();
    expect(readWorkbenchSwr("user-1", "project-1")).toBeNull();
    view.unmount();

    resetProjectState();
    localStorage.setItem("access_token", "deactivated-token");
    writeAuthSessionUserSnapshot(mocks.user);
    seedSwr(sampleFile);
    const logoutListener = vi.fn();
    window.addEventListener("auth:logout", logoutListener);
    try {
      mocks.getBootstrap.mockRejectedValueOnce(new ApiError(400, "ERR_AUTH_INACTIVE_USER"));
      mountEditor();
      await waitFor(() => expect(logoutListener).toHaveBeenCalledTimes(1));
      expect(localStorage.getItem("access_token")).toBeNull();
      expect(readAuthSessionUserSnapshot()).toBeNull();
      expect(readWorkbenchSwr("user-1", "project-1")).toBeNull();
    } finally {
      window.removeEventListener("auth:logout", logoutListener);
    }
  });

  it("consumes preloadedFileCache on fresh-file reconciliation and save so file-1 -> file-2 -> file-1 within 10s never rolls back T3", async () => {
    const file1T1: File = { ...sampleFile, id: "file-1", title: "第一章", content: "SWR 缓存里的旧正文 T1。", updated_at: "2026-11-26T07:00:00Z" };
    const file1T2: File = { ...file1T1, content: "Bootstrap 返回的权威正文 T2。", updated_at: "2026-11-26T08:00:00Z" };
    const file1T3: File = { ...file1T1, content: "作者新保存的最新正文 T3。", updated_at: "2026-11-26T09:00:00Z" };
    const file2: File = { ...sampleFile, id: "file-2", title: "第二章", content: "第二章正文。", updated_at: "2026-11-26T08:30:00Z" };

    setLastOpenedFile("user-1", "project-1", file1T1.id);
    seedSwr(file1T1);
    const pendingBootstrap = deferred<ProjectBootstrapResponse>();
    mocks.getBootstrap.mockReturnValueOnce(pendingBootstrap.promise);
    mocks.fileUpdate.mockResolvedValueOnce(file1T3);
    mocks.fileGet.mockImplementation(async (id: string) => {
      if (id === file2.id) return file2;
      if (id === file1T1.id) return file1T3;
      throw new ApiError(404, "ERR_FILE_NOT_FOUND");
    });

    mountEditor();
    await waitFor(() => expect(editorInput()).toHaveValue(file1T1.content));

    await act(async () => { pendingBootstrap.resolve({ ...sampleBootstrap, initial_file: file1T2 }); await pendingBootstrap.promise; });
    await waitFor(() => expect(editorInput()).toHaveValue(file1T2.content));

    fireEvent.change(editorInput(), { target: { value: file1T3.content } });
    fireEvent.click(screen.getByRole("button", { name: "editor:save" }));
    await waitFor(() => expect(mocks.fileUpdate).toHaveBeenCalledTimes(1));

    act(() => mocks.setSelectedItem({ id: file2.id, title: file2.title, type: "draft" }));
    await waitFor(() => expect(editorInput()).toHaveValue(file2.content));
    act(() => mocks.setSelectedItem({ id: file1T1.id, title: file1T1.title, type: "draft" }));
    await waitFor(() => expect(editorInput()).toHaveValue(file1T3.content));
    expect(mocks.fileGet).toHaveBeenCalledWith(file1T1.id);
  });

  it("keeps SWR fresh-file reconciliation and error recovery alive when /me refreshes user object while /bootstrap is in flight (A3)", async () => {
    const file1T1: File = { ...sampleFile, id: "file-1", title: "第一章", content: "SWR 缓存里的旧正文 T1。", updated_at: "2026-11-26T07:00:00Z" };
    const file1T2: File = { ...file1T1, content: "Bootstrap 返回的新鲜正文 T2。", updated_at: "2026-11-26T08:00:00Z" };
    const originalUser = mocks.user;
    const originalSetId = mocks.setCurrentProjectId;
    const freshEvents: Event[] = [];
    const failedEvents: Event[] = [];
    const onFresh = (e: Event) => freshEvents.push(e);
    const onFailed = (e: Event) => failedEvents.push(e);
    window.addEventListener(WORKBENCH_FRESH_FILE_EVENT, onFresh);
    window.addEventListener(WORKBENCH_BOOTSTRAP_FAILED_EVENT, onFailed);

    const simulateMeRefresh = (notify: () => void, ts: string) => {
      const prevImpl = mocks.setCurrentProjectId.getMockImplementation();
      mocks.user = { ...originalUser, updated_at: ts };
      mocks.setCurrentProjectId = vi.fn((id: string | null) => prevImpl?.(id));
      act(() => notify());
    };

    try {
      setLastOpenedFile("user-1", "project-1", file1T1.id);
      seedSwr(file1T1);
      const pending = deferred<ProjectBootstrapResponse>();
      mocks.getBootstrap.mockReturnValueOnce(pending.promise);
      const { view, notify } = mountEditor();
      await waitFor(() => expect(editorInput()).toHaveValue(file1T1.content));
      simulateMeRefresh(notify, "2026-11-27T12:00:00Z");

      await act(async () => { pending.resolve({ ...sampleBootstrap, initial_file: file1T2 }); await pending.promise; });
      await waitFor(() => { expect(freshEvents).toHaveLength(1); expect(editorInput()).toHaveValue(file1T2.content); });
      view.unmount();

      resetProjectState();
      mocks.setCurrentProjectId = originalSetId;
      mocks.user = originalUser;
      seedSwr(file1T1);
      const failing = deferred<ProjectBootstrapResponse>();
      mocks.getBootstrap.mockReturnValueOnce(failing.promise);
      mocks.fileGet.mockResolvedValueOnce(file1T2);
      const { view: view2, notify: notify2 } = mountEditor();
      await waitFor(() => expect(editorInput()).toHaveValue(file1T1.content));
      simulateMeRefresh(notify2, "2026-11-27T12:05:00Z");

      await act(async () => { failing.reject(new ApiError(503, "Service Unavailable")); await failing.promise.catch(() => {}); });
      await waitFor(() => { expect(failedEvents).toHaveLength(1); expect(editorInput()).toHaveValue(file1T2.content); });
      view2.unmount();
    } finally {
      window.removeEventListener(WORKBENCH_FRESH_FILE_EVENT, onFresh);
      window.removeEventListener(WORKBENCH_BOOTSTRAP_FAILED_EVENT, onFailed);
      mocks.user = originalUser;
      mocks.setCurrentProjectId = originalSetId;
    }
  });
});

describe("AuthContext non-blocking session snapshot boot and 401/inactive eviction", () => {
  const originalFetch = global.fetch;
  beforeEach(() => { localStorage.clear(); sessionStorage.clear(); });
  afterEach(() => { global.fetch = originalFetch; localStorage.clear(); sessionStorage.clear(); });

  async function renderRealAuth() {
    const { AuthProvider, useAuth } = await vi.importActual<typeof import("../contexts/AuthContext")>("../contexts/AuthContext");
    return renderHook(() => useAuth(), { wrapper: ({ children }: { children: React.ReactNode }) => <AuthProvider>{children}</AuthProvider> });
  }

  it.each([
    { label: "401 unauthorized", makeResp: () => new Response(null, { status: 401 }) },
    {
      label: "400 ERR_AUTH_INACTIVE_USER",
      makeResp: () => new Response(JSON.stringify({ detail: "ERR_AUTH_INACTIVE_USER", error_code: "ERR_AUTH_INACTIVE_USER", error_detail: "ERR_AUTH_INACTIVE_USER" }), { status: 400, headers: { "Content-Type": "application/json" } }),
    },
  ])("unblocks immediately from session snapshot past 5m TTL and evicts tokens + SWR on $label", async ({ makeResp }) => {
    localStorage.setItem("access_token", "expired-access-token");
    localStorage.setItem("refresh_token", "expired-refresh-token");
    localStorage.setItem("user", JSON.stringify(mocks.user));
    localStorage.setItem("auth_validated_at", String(Date.now() - 10 * 60 * 1000));
    writeAuthSessionUserSnapshot(mocks.user);
    seedSwr(sampleFile, mocks.user.id, "project-1");

    const meResponse = deferred<Response>();
    global.fetch = vi.fn().mockReturnValue(meResponse.promise) as unknown as typeof fetch;
    const { result, unmount } = await renderRealAuth();

    expect(result.current.loading).toBe(false);
    expect(result.current.user?.id).toBe(mocks.user.id);

    await act(async () => { meResponse.resolve(makeResp()); await meResponse.promise; });
    await waitFor(() => expect(result.current.user).toBeNull());
    expect(localStorage.getItem("access_token")).toBeNull();
    expect(localStorage.getItem("refresh_token")).toBeNull();
    expect(localStorage.getItem("user")).toBeNull();
    expect(readAuthSessionUserSnapshot()).toBeNull();
    expect(readWorkbenchSwr(mocks.user.id, "project-1")).toBeNull();
    unmount();
  });

  it("clears mismatched snapshot on cross-tab switch, rejects orphan snapshot, and clears tokens on cold-init 400 inactive", async () => {
    const userB = { ...mocks.user, id: "user-b", username: "writerB", email: "b@example.com" };
    writeAuthSessionUserSnapshot(mocks.user);
    seedSwr(sampleFile, mocks.user.id, "project-1");
    localStorage.setItem("access_token", "user-b-token");
    localStorage.setItem("user", JSON.stringify(userB));
    localStorage.setItem("auth_validated_at", String(Date.now()));
    global.fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(userB), { status: 200 })) as unknown as typeof fetch;

    const tabView = await renderRealAuth();
    expect(tabView.result.current.user?.id).toBe("user-b");
    expect(readWorkbenchSwr(mocks.user.id, "project-1")).toBeNull();
    tabView.unmount();

    // Orphan sessionStorage snapshot without localStorage.user must not bypass /api/auth/me
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem("access_token", "orphan-token");
    writeAuthSessionUserSnapshot(mocks.user);
    const pendingMe = deferred<Response>();
    global.fetch = vi.fn().mockReturnValue(pendingMe.promise) as unknown as typeof fetch;

    const orphanView = await renderRealAuth();
    expect(orphanView.result.current.loading).toBe(true);
    expect(orphanView.result.current.user).toBeNull();
    expect(readAuthSessionUserSnapshot()).toBeNull();
    await act(async () => { pendingMe.resolve(new Response(JSON.stringify(mocks.user), { status: 200 })); await pendingMe.promise; });
    await waitFor(() => expect(orphanView.result.current.loading).toBe(false));
    orphanView.unmount();

    // Cache-miss cold init -> 400 ERR_AUTH_INACTIVE_USER clears tokens
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem("access_token", "deactivated-user-token-2");
    localStorage.setItem("refresh_token", "deactivated-user-refresh-2");
    global.fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "ERR_AUTH_INACTIVE_USER", error_code: "ERR_AUTH_INACTIVE_USER" }), { status: 400, headers: { "Content-Type": "application/json" } })) as unknown as typeof fetch;

    const coldInit = await renderRealAuth();
    await waitFor(() => expect(coldInit.result.current.loading).toBe(false));
    expect(coldInit.result.current.user).toBeNull();
    expect(localStorage.getItem("access_token")).toBeNull();
    expect(localStorage.getItem("refresh_token")).toBeNull();
    coldInit.unmount();
  });
});

describe("workbenchBootstrap and workbenchSwrCache edge branches", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.getBootstrap.mockReset();
    mocks.projectGet.mockReset();
    mocks.fileGet.mockReset();
    mocks.fileGetTree.mockReset();
    mocks.getRecentMessages.mockReset();
  });

  afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); sessionStorage.clear(); });

  it("classifies bootstrap missing errors and validates bootstrap payload shapes", () => {
    expect(isBootstrapEndpointMissingError(new Error("plain"))).toBe(false);
    expect(isBootstrapEndpointMissingError(new ApiError(405, "Method Not Allowed"))).toBe(true);
    expect(isBootstrapEndpointMissingError(new ApiError(404, "Not Found"))).toBe(true);
    expect(isBootstrapEndpointMissingError(new ApiError(404, "ERR_PROJECT_NOT_FOUND"))).toBe(false);
    expect(isBootstrapEndpointMissingError(new ApiError(500, "Internal"))).toBe(false);

    expect(isValidProjectBootstrapResponse(null)).toBe(false);
    expect(isValidProjectBootstrapResponse({ project: { id: "" }, files: [], recent_messages: [] })).toBe(false);
    expect(isValidProjectBootstrapResponse({ project: { id: "p-1" }, files: [], recent_messages: [] }, "p-2")).toBe(false);
    expect(isValidProjectBootstrapResponse({ project: { id: "p-1" }, files: "nope", recent_messages: [] })).toBe(false);
    expect(isValidProjectBootstrapResponse({ project: { id: "p-1" }, files: [], recent_messages: "nope" })).toBe(false);
    expect(isValidProjectBootstrapResponse({ project: { id: "p-1" }, files: [], recent_messages: [], initial_file: "invalid" as unknown as File })).toBe(false);
    expect(isValidProjectBootstrapResponse(sampleBootstrap, "project-1")).toBe(true);
  });

  it("handles legacy fallback partial failures, pagination trim, invalid file types, and 5xx rethrow", async () => {
    mocks.getBootstrap.mockRejectedValueOnce(new ApiError(502, "Bad Gateway"));
    await expect(fetchProjectBootstrapWithFallback("project-1")).rejects.toThrow("Bad Gateway");

    mocks.getBootstrap.mockRejectedValueOnce(new ApiError(405, "Method Not Allowed"));
    mocks.projectGet.mockResolvedValueOnce(sampleProject);
    mocks.fileGetTree.mockRejectedValueOnce(new Error("tree down"));
    mocks.getRecentMessages.mockRejectedValueOnce(new Error("chat down"));
    mocks.fileGet.mockResolvedValueOnce({ ...sampleFile, file_type: "folder" });
    const res1 = await fetchProjectBootstrapWithFallback("project-1", { fileId: sampleFile.id, chatLimit: 2 });
    expect(res1).toMatchObject({ usedFallback: true, fileTreeReady: false, chatReady: false, initialFileStatus: "missing" });
    expect(res1.data.initial_file).toBeNull();

    mocks.getBootstrap.mockRejectedValueOnce(new ApiError(404, "Not Found"));
    mocks.projectGet.mockResolvedValueOnce(sampleProject);
    mocks.fileGetTree.mockResolvedValueOnce({ tree: sampleTree });
    mocks.getRecentMessages.mockResolvedValueOnce(["m1", "m2", "m3"].map((id, i) => ({ ...sampleBootstrap.recent_messages[0], id, content: String(i + 1) })));
    mocks.fileGet.mockRejectedValueOnce(new ApiError(404, "ERR_FILE_NOT_FOUND"));
    const res2 = await fetchProjectBootstrapWithFallback("project-1", { fileId: "gone-file", chatLimit: 2 });
    expect(res2.data.has_more_messages).toBe(true);
    expect(res2.data.recent_messages.map((m) => m.id)).toEqual(["m2", "m3"]);
    expect(res2.initialFileStatus).toBe("missing");

    mocks.getBootstrap.mockRejectedValueOnce(new ApiError(404, "Not Found"));
    mocks.projectGet.mockResolvedValueOnce(sampleProject);
    mocks.fileGetTree.mockResolvedValueOnce({ tree: sampleTree });
    mocks.getRecentMessages.mockResolvedValueOnce([]);
    mocks.fileGet.mockRejectedValueOnce(new ApiError(503, "Unavailable"));
    expect((await fetchProjectBootstrapWithFallback("project-1", { fileId: "flaky-file" })).initialFileStatus).toBe("transient_error");

    mocks.getBootstrap.mockRejectedValueOnce(new ApiError(404, "Not Found"));
    mocks.projectGet.mockResolvedValueOnce(sampleProject);
    mocks.fileGetTree.mockResolvedValueOnce({ tree: sampleTree });
    mocks.getRecentMessages.mockResolvedValueOnce([]);
    const res4 = await fetchProjectBootstrapWithFallback("project-1");
    expect(res4.initialFileStatus).toBe("missing");
    expect(res4.data.initial_file).toBeNull();
  });

  it("handles handoff expiry, sync-required flags, consumption guards, and fresher SWR propagation", async () => {
    const queryClient = makeQC();
    expect(consumeWorkbenchSwrSyncRequired(undefined, "u", "p", "f")).toBe(false);
    expect(consumeWorkbenchSwrSyncRequired(queryClient, null, "p", "f")).toBe(false);
    markWorkbenchSwrSyncRequired(undefined, "u", "p", "f");
    clearWorkbenchSwrSyncRequired(undefined, "u", "p", "f");
    evictProjectBootstrapHandoff(undefined, "u", "p");
    expect(peekBootstrappedFileTree(undefined, "u", "p")).toBeNull();
    expect(peekBootstrappedChat(queryClient, "u", "p")).toBeNull();

    markWorkbenchSwrSyncRequired(queryClient, "user-1", "project-1", "file-1");
    expect(consumeWorkbenchSwrSyncRequired(queryClient, "user-1", "project-1", "file-1")).toBe(true);
    expect(consumeWorkbenchSwrSyncRequired(queryClient, "user-1", "project-1", "file-1")).toBe(false);

    mocks.getBootstrap.mockResolvedValueOnce(sampleBootstrap);
    await startProjectBootstrap(queryClient, { userId: "user-1", projectId: "project-1", now: Date.now() - BOOTSTRAP_HANDOFF_MAX_AGE_MS - 1_000 });
    expect(peekBootstrappedFileTree(queryClient, "user-1", "project-1")).toBeNull();

    const newerSwrFile: File = { ...sampleFile, content: "更晚保存的 SWR 内容", updated_at: "2026-11-26T12:00:00Z" };
    seedSwr(newerSwrFile);
    mocks.getBootstrap.mockResolvedValueOnce(sampleBootstrap);
    const bootPromise = startProjectBootstrap(queryClient, { userId: "user-1", projectId: "project-1", fileId: sampleFile.id });
    const entry = peekBootstrappedFileTree(queryClient, "user-1", "project-1");
    expect(entry).not.toBeNull();
    markBootstrappedFileTreeConsumed(queryClient, "user-1", "project-1", entry!);
    expect(peekBootstrappedFileTree(queryClient, "user-1", "project-1")).toBeNull();
    markBootstrappedChatConsumed(queryClient, "user-1", "project-1", entry!);
    expect(peekBootstrappedChat(queryClient, "user-1", "project-1")).toBeNull();

    const result = await bootPromise;
    expect(result?.data.initial_file?.content).toBe("更晚保存的 SWR 内容");
    expect(result?.data.initial_file?.updated_at).toBe(newerSwrFile.updated_at);
  });

  it("handles workbenchSwrCache corruption, expiry, oversized bodies, LRU pruning, title updates, invalidation, and auth snapshot edge cases", () => {
    expect(readWorkbenchSwr(null, "project-1")).toBeNull();
    expect(writeWorkbenchSwr(null, "project-1", { project: sampleProject, files: sampleTree, initial_file: null })).toBe(false);
    expect(writeWorkbenchSwr("user-1", "other-project", { project: sampleProject, files: sampleTree, initial_file: null })).toBe(false);
    removeWorkbenchSwr(null, "project-1");
    updateWorkbenchSwrInitialFile(null, "project-1", sampleFile);
    invalidateWorkbenchSwrInitialFile(null, "project-1");

    const key = getWorkbenchSwrKey("user-1", "project-1");
    sessionStorage.setItem(key, "{not-json");
    expect(readWorkbenchSwr("user-1", "project-1")).toBeNull();
    expect(sessionStorage.getItem(key)).toBeNull();

    const baseNow = Date.now();
    writeWorkbenchSwr("user-1", "project-1", { project: sampleProject, files: sampleTree, initial_file: sampleFile }, baseNow);
    expect(readWorkbenchSwr("user-1", "project-1", baseNow + WORKBENCH_SWR_TTL_MS + 1)).toBeNull();
    expect(sessionStorage.getItem(key)).toBeNull();

    const hugeFile: File = { ...sampleFile, content: "x".repeat(MAX_WORKBENCH_SWR_ENTRY_CHARS + 100) };
    expect(writeWorkbenchSwr("user-1", "project-1", { project: sampleProject, files: sampleTree, initial_file: hugeFile }, baseNow)).toBe(true);
    expect(readWorkbenchSwr("user-1", "project-1", baseNow)?.initial_file).toBeNull();

    const hugeTree: FileTreeNode[] = [{ ...sampleTree[0], title: "t".repeat(MAX_WORKBENCH_SWR_ENTRY_CHARS + 100) }];
    expect(writeWorkbenchSwr("user-1", "project-1", { project: sampleProject, files: hugeTree, initial_file: null }, baseNow)).toBe(false);

    writeWorkbenchSwr("user-1", "project-1", { project: sampleProject, files: sampleTree, initial_file: sampleFile }, baseNow);
    updateWorkbenchSwrInitialFile("user-1", "project-1", { ...sampleFile, title: "第七章（修订）" });
    expect(readWorkbenchSwr("user-1", "project-1", baseNow)?.files[0]?.children?.[0]?.title).toBe("第七章（修订）");

    invalidateWorkbenchSwrInitialFile("user-1", "project-1", "other-file");
    expect(readWorkbenchSwr("user-1", "project-1", baseNow)?.initial_file?.id).toBe(sampleFile.id);
    invalidateWorkbenchSwrInitialFile("user-1", "project-1", sampleFile.id);
    expect(readWorkbenchSwr("user-1", "project-1", baseNow)?.initial_file).toBeNull();

    clearWorkbenchSwrCache();
    sessionStorage.setItem(getWorkbenchSwrKey("user-1", "corrupt-proj"), "{bad");
    for (let i = 0; i < MAX_WORKBENCH_SWR_PROJECTS + 1; i += 1) {
      const pid = `project-lru-${i}`;
      writeWorkbenchSwr("user-1", pid, { project: { ...sampleProject, id: pid }, files: [], initial_file: null }, baseNow + i * 1000);
    }
    expect(sessionStorage.getItem(getWorkbenchSwrKey("user-1", "corrupt-proj"))).toBeNull();
    expect(readWorkbenchSwr("user-1", "project-lru-0", baseNow + 10_000)).toBeNull();
    expect(readWorkbenchSwr("user-1", `project-lru-${MAX_WORKBENCH_SWR_PROJECTS}`, baseNow + 10_000)?.project.id).toBe(`project-lru-${MAX_WORKBENCH_SWR_PROJECTS}`);

    expect(writeAuthSessionUserSnapshot(null)).toBe(false);
    expect(writeAuthSessionUserSnapshot({ id: "" })).toBe(false);
    sessionStorage.setItem(AUTH_SESSION_USER_KEY, "{bad-json");
    expect(readAuthSessionUserSnapshot()).toBeNull();
    expect(sessionStorage.getItem(AUTH_SESSION_USER_KEY)).toBeNull();

    writeAuthSessionUserSnapshot(mocks.user, baseNow);
    expect(readAuthSessionUserSnapshot(baseNow + 25 * 60 * 60 * 1000)).toBeNull();
    writeAuthSessionUserSnapshot(mocks.user, baseNow);
    clearAuthSessionUserSnapshot();
    expect(readAuthSessionUserSnapshot(baseNow)).toBeNull();
  });
});
