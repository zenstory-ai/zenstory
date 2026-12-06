import React, { useState, useEffect, useCallback, useRef, useMemo, useContext } from "react";
import { QueryClientContext } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { useOptionalAuth } from "../../contexts/AuthContext";
import { useMobileLayout } from "../../contexts/MobileLayoutContext";
import { useMaterialAttachment, MAX_ATTACHED_MATERIALS } from "../../contexts/MaterialAttachmentContext";
import { fileApi } from "../../lib/api";
import { FILE_REMOVED_EVENT, isFileRemoved, type FileRemovedDetail } from "../../lib/fileRemovalEvents";
import {
  getPreloadedFileEpoch,
  invalidatePreloadedFile,
  peekPreloadedFile,
  seedPreloadedFile,
} from "../../lib/preloadedFileCache";
import { toast } from "../../lib/toast";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { Button } from "../ui/Button";
import { AnimatedCollapse } from "../ui/AnimatedCollapse";
import type { FileTreeNode } from "../../types";
import { useFileSearch, type FileSearchResult } from "../../hooks/useFileSearch";
import { useAnimatedPresence } from "../../hooks/useAnimatedPresence";
import { DRAFT_IMPORT_ACCEPT, useDraftImport } from "../../hooks/useDraftImport";
import { getCreateFileType, isMaterialFolder, useFileTree } from "../../hooks/useFileTree";
import { useFileSearchContext } from "../../contexts/FileSearchContext";
import { FileSearchInput } from "../FileSearchInput";
import SearchResultsDropdown from "../SearchResultsDropdown";
import {
  ChevronRight, FileText, Users, BookOpen, Sparkles, FolderOpen,
  Plus, Upload, Trash2, Folder, Search, MessageSquarePlus, Check, X,
} from "lucide-react";

const DRAFT_FOLDER_NAMES = [
  "正文",
  "Drafts",
  "Draft",
  "Naskah",
  "Manuscritos",
  "下書き",
  "초고",
  "Bản thảo",
];
const FILE_PREFETCH_DEBOUNCE_MS = 100;

interface FileTreeLeafRowProps {
  node: FileTreeNode;
  depth: number;
  isMobileVariant: boolean;
  isSelected: boolean;
  attached: boolean;
  onSelect: (id: string, fileType: string, title: string) => void;
  onPrefetch?: (fileId: string) => void;
  onCancelPrefetch?: (fileId: string) => void;
  onToggleSnippet: (e: React.MouseEvent, node: FileTreeNode) => void;
  onDelete: (e: React.MouseEvent, fileId: string, fileTitle: string) => void;
  addToChatLabel: string;
  removeFromChatLabel: string;
  deleteLabel: string;
}

const FileTreeLeafRow = React.memo<FileTreeLeafRowProps>(({
  node,
  depth,
  isMobileVariant,
  isSelected,
  attached,
  onSelect,
  onPrefetch,
  onCancelPrefetch,
  onToggleSnippet,
  onDelete,
  addToChatLabel,
  removeFromChatLabel,
  deleteLabel,
}) => {
  const activateNode = () => onSelect(node.id, node.file_type, node.title);
  const handleIntentStart = () => {
    if (!isSelected) onPrefetch?.(node.id);
  };
  const handleIntentEnd = () => {
    onCancelPrefetch?.(node.id);
  };

  const fileActions = (
    <>
      {node.file_type === "snippet" && (
        <>
          <button
            type="button"
            onClick={(e) => onToggleSnippet(e, node)}
            className={`${isMobileVariant ? "p-2 rounded-lg active:bg-[hsl(var(--bg-tertiary))] touch-target" : "p-2 md:p-1 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 flex items-center justify-center"} ${
              attached ? "text-[hsl(var(--accent-primary))]" : "text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--accent-primary))]"
            }`}
            title={attached ? removeFromChatLabel : addToChatLabel}
            aria-label={attached ? removeFromChatLabel : addToChatLabel}
          >
            {attached ? (
              <Check key="attached" size={isMobileVariant ? 18 : 14} className="motion-icon-pop" />
            ) : (
              <MessageSquarePlus key="attach" size={isMobileVariant ? 18 : 14} className="motion-icon-pop" />
            )}
          </button>
          <span aria-hidden="true" className={`mx-0.5 ${isMobileVariant ? "h-4 shrink-0" : "h-3.5"} w-px bg-[hsl(var(--separator-color))]`} />
        </>
      )}
      <button
        type="button"
        onClick={(e) => onDelete(e, node.id, node.title)}
        className={isMobileVariant
          ? "p-2 rounded-lg text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--error-text))] active:bg-[hsl(var(--bg-tertiary))] touch-target"
          : "p-2 md:p-1 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 flex items-center justify-center text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--error-text))]"}
        title={deleteLabel}
        aria-label={deleteLabel}
      >
        <Trash2 size={isMobileVariant ? 18 : 12} />
      </button>
    </>
  );

  return (
    <div
      className={isMobileVariant ? "select-none cv-auto-row" : "cv-auto-row"}
      style={!isMobileVariant && depth > 0 ? { marginLeft: 12 } : undefined}
    >
      <div
        data-testid={isMobileVariant ? undefined : "file-tree-node"}
        data-file-id={isMobileVariant ? undefined : node.id}
        data-file-type={isMobileVariant ? undefined : node.file_type}
        data-file-title={isMobileVariant ? undefined : node.title}
        role="treeitem"
        tabIndex={isMobileVariant ? undefined : 0}
        aria-level={isMobileVariant ? undefined : depth + 1}
        aria-selected={isSelected}
        className={isMobileVariant
          ? `flex items-center gap-3 px-4 cursor-pointer transition-colors min-h-[44px] ${
              isSelected
                ? "bg-[hsl(var(--accent-primary)/0.12)] text-[hsl(var(--accent-primary))] font-medium"
                : "text-[hsl(var(--text-primary))] active:bg-[hsl(var(--bg-tertiary))]"
            }`
          : `flex items-center gap-2 px-2 py-1.5 rounded-lg cursor-pointer group transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[hsl(var(--accent-primary))] ${
              isSelected
                ? "bg-[hsl(var(--accent-primary)/0.12)] text-[hsl(var(--accent-primary))] font-medium"
                : "text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))]"
            }`}
        style={isMobileVariant ? { paddingLeft: `${12 + depth * 16}px` } : undefined}
        onClick={activateNode}
        onPointerEnter={handleIntentStart}
        onPointerLeave={handleIntentEnd}
        onFocus={handleIntentStart}
        onBlur={handleIntentEnd}
        onKeyDown={isMobileVariant ? undefined : (e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activateNode(); }
          else if (moveTreeFocus(e.currentTarget, e.key)) { e.preventDefault(); }
        }}
      >
        <span className={isMobileVariant ? "w-5" : "w-3.5 shrink-0"} />
        <span className={`shrink-0 ${isSelected ? "text-[hsl(var(--accent-primary))]" : "text-[hsl(var(--text-secondary))]"}`}>
          {renderFileIcon(node.file_type, isMobileVariant ? 20 : 16)}
        </span>
        <span className={`flex-1 min-w-0 truncate ${isMobileVariant ? "text-base font-medium" : ""}`}>{node.title}</span>

        {isMobileVariant ? (
          fileActions
        ) : (
          <div className="opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 flex items-center gap-0.5 shrink-0 transition-opacity">
            {fileActions}
          </div>
        )}
      </div>
    </div>
  );
});

function renderFileIcon(fileType: string, size: number): React.ReactNode {
  switch (fileType) {
    case "folder": return <Folder size={size} />;
    case "lore": return <Sparkles size={size} />;
    case "character": return <Users size={size} />;
    case "outline": return <FileText size={size} />;
    case "snippet": return <FolderOpen size={size} />;
    case "draft": return <BookOpen size={size} />;
    default: return <FileText size={size} />;
  }
}

function moveTreeFocus(row: HTMLElement, key: string): boolean {
  const rows = Array.from(row.closest('[role="tree"]')?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? [])
    .filter((item) => !item.closest('[data-exiting="true"]'));
  const index = rows.indexOf(row);
  const level = (item: HTMLElement | undefined) => Number(item?.getAttribute("aria-level"));
  let target: HTMLElement | undefined;
  switch (key) {
    case "ArrowDown": target = rows[index + 1]; break;
    case "ArrowUp": target = rows[index - 1]; break;
    case "Home": target = rows[0]; break;
    case "End": target = rows[rows.length - 1]; break;
    case "ArrowRight": target = level(rows[index + 1]) === level(row) + 1 ? rows[index + 1] : undefined; break;
    case "ArrowLeft": target = rows.slice(0, index).reverse().find((item) => level(item) === level(row) - 1); break;
    default: return false;
  }
  target?.focus();
  return true;
}

function filterTreeNodes(nodes: FileTreeNode[], query: string): FileTreeNode[] {
  const lower = query.toLowerCase();
  return nodes.reduce<FileTreeNode[]>((acc, node) => {
    const matches = node.title.toLowerCase().includes(lower);
    if (node.file_type === "folder") {
      const filteredChildren = filterTreeNodes(node.children || [], query);
      if (filteredChildren.length > 0 || matches) acc.push({ ...node, children: filteredChildren });
    } else if (matches) {
      acc.push(node);
    }
    return acc;
  }, []);
}

export interface FileTreePaneProps {
  variant?: "desktop" | "mobile";
  className?: string;
}

const NOOP = () => {};

const DesktopFileTreePane: React.FC<{ className?: string }> = ({ className }) => {
  const { isSearchOpen, openSearch, closeSearch } = useFileSearchContext();
  return (
    <FileTreePaneInner
      variant="desktop"
      className={className}
      isFileSearchOpen={isSearchOpen}
      openSearch={openSearch}
      closeSearch={closeSearch}
    />
  );
};

export const FileTreePane: React.FC<FileTreePaneProps> = ({ variant = "desktop", className }) =>
  variant === "mobile" ? (
    <FileTreePaneInner
      variant="mobile"
      className={className}
      isFileSearchOpen={false}
      openSearch={NOOP}
      closeSearch={NOOP}
    />
  ) : (
    <DesktopFileTreePane className={className} />
  );

const FileTreePaneInner: React.FC<{
  variant: "desktop" | "mobile";
  className?: string;
  isFileSearchOpen: boolean;
  openSearch: () => void;
  closeSearch: () => void;
}> = ({ variant, className, isFileSearchOpen, openSearch, closeSearch }) => {
  const isMobileVariant = variant === "mobile";
  const { t } = useTranslation(["editor", "common"]);
  const queryClient = useContext(QueryClientContext);
  const auth = useOptionalAuth();
  const userId = auth?.user?.id ?? null;
  const { switchToEditor, isMobile } = useMobileLayout();
  const { addMaterial, removeMaterial, isMaterialAttached, isAtLimit } = useMaterialAttachment();
  const isMaterialAttachedRef = useRef(isMaterialAttached);
  const isAtLimitRef = useRef(isAtLimit);
  useEffect(() => {
    isMaterialAttachedRef.current = isMaterialAttached;
    isAtLimitRef.current = isAtLimit;
  }, [isMaterialAttached, isAtLimit]);

  const {
    currentProjectId, selectedItem, triggerFileTreeRefresh, activeProjectIdRef, mountedRef,
    tree, loading, isInitialLoad, loadError, expandedFolders, isCreating, newItemName, setNewItemName,
    newItemType, pendingDelete, setPendingDelete, deletingFile, isUploading, uploadError, fileInputRef,
    loadData, toggleFolder, handleSelect, startCreate, cancelCreate, handleCreate, handleDelete,
    handleConfirmDelete, getPlaceholder, triggerUpload, handleFileUpload,
  } = useFileTree({
    uploadErrorMode: isMobileVariant ? "inline" : "toast",
    onSelectItem: (_id, fileType) => {
      if (isMobileVariant ? fileType !== "folder" : isMobile) switchToEditor();
    },
  });

  const treeHasFiles = useMemo(() => {
    const hasFile = (nodes: FileTreeNode[]): boolean =>
      nodes.some((node) => node.file_type !== "folder" || hasFile(node.children ?? []));
    return hasFile(tree);
  }, [tree]);

  // Desktop draft import
  const { importFiles: importDrafts, isImporting: isImportingDrafts } = useDraftImport();
  const draftFileInputRef = useRef<HTMLInputElement>(null);

  // Mobile local focus state + search query state
  const [searchQueryState, setSearchQueryState] = useState<{ projectId: string | null; query: string }>({
    projectId: currentProjectId,
    query: "",
  });
  const [isSearchFocused, setIsSearchFocused] = useState(false);
  const [searchSelection, setSearchSelection] = useState<{ projectId: string | null; index: number }>({
    projectId: currentProjectId,
    index: 0,
  });

  const searchQuery = isMobileVariant
    ? searchQueryState.query
    : searchQueryState.projectId === currentProjectId ? searchQueryState.query : "";
  const setSearchQuery = useCallback(
    (query: string) => setSearchQueryState({ projectId: currentProjectId, query }),
    [currentProjectId],
  );
  const selectedSearchIndex = isMobileVariant
    ? searchSelection.index
    : searchSelection.projectId === currentProjectId ? searchSelection.index : 0;
  const setSelectedSearchIndex = useCallback(
    (updater: number | ((prev: number) => number)) => {
      setSearchSelection((prev) => {
        const current = isMobileVariant || prev.projectId === currentProjectId ? prev.index : 0;
        return { projectId: currentProjectId, index: typeof updater === "function" ? updater(current) : updater };
      });
    },
    [currentProjectId, isMobileVariant],
  );

  const { results: searchResults, isSearching, clearSearch } = useFileSearch(
    isMobileVariant
      ? { tree, query: searchQuery, debounceMs: 300, maxResults: 20 }
      : { tree, query: searchQuery },
  );

  const showSearchDropdown = isMobileVariant
    ? isSearchFocused && searchQuery.trim().length > 0
    : isFileSearchOpen && searchQuery.length > 0;
  const { isMounted: isSearchDropdownMounted } = useAnimatedPresence(showSearchDropdown, 130);

  useEffect(() => {
    if (isMobileVariant) return;
    clearSearch();
    closeSearch();
  }, [currentProjectId, clearSearch, closeSearch, isMobileVariant]);

  useEffect(() => {
    if (isMobileVariant) return;
    const searchInput = document.querySelector<HTMLInputElement>('[data-testid="file-search-input"]');
    if (!searchInput) return;
    if (isFileSearchOpen) searchInput.focus();
    else if (document.activeElement === searchInput) searchInput.blur();
  }, [isFileSearchOpen, isMobileVariant]);

  const handleSearchSelect = useCallback(
    (result: Pick<FileSearchResult, "id" | "fileType" | "title">) => {
      handleSelect(result.id, result.fileType, result.title);
      setSearchQuery("");
      if (isMobileVariant) {
        setIsSearchFocused(false);
        setSelectedSearchIndex(0);
      } else {
        closeSearch();
        clearSearch();
      }
    },
    [clearSearch, closeSearch, handleSelect, isMobileVariant, setSearchQuery, setSelectedSearchIndex],
  );

  const handleClearSearch = useCallback(() => {
    setSearchQuery("");
    setSelectedSearchIndex(0);
    if (!isMobileVariant) closeSearch();
    clearSearch();
  }, [clearSearch, closeSearch, isMobileVariant, setSearchQuery, setSelectedSearchIndex]);

  // Desktop window-level keyboard nav for search dropdown
  useEffect(() => {
    if (isMobileVariant || !isFileSearchOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") {
        e.preventDefault();
        handleClearSearch();
        return;
      }
      if (searchResults.length === 0) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedSearchIndex((prev) => (prev < searchResults.length - 1 ? prev + 1 : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedSearchIndex((prev) => (prev > 0 ? prev - 1 : searchResults.length - 1));
      } else if (e.key === "Enter" && searchResults[selectedSearchIndex]) {
        e.preventDefault();
        handleSearchSelect(searchResults[selectedSearchIndex]);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isMobileVariant, isFileSearchOpen, searchResults, selectedSearchIndex, setSelectedSearchIndex, handleSearchSelect, handleClearSearch]);

  const handleMobileSearchKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") {
        e.preventDefault();
        if (isSearchFocused) setIsSearchFocused(false);
        else if (searchQuery) handleClearSearch();
        return;
      }
      if (!showSearchDropdown || searchResults.length === 0) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedSearchIndex((prev) => (prev < searchResults.length - 1 ? prev + 1 : prev));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedSearchIndex((prev) => (prev > 0 ? prev - 1 : 0));
      } else if (e.key === "Enter" && searchResults[selectedSearchIndex]) {
        e.preventDefault();
        handleSearchSelect(searchResults[selectedSearchIndex]);
      }
    },
    [isSearchFocused, searchQuery, handleClearSearch, showSearchDropdown, searchResults, selectedSearchIndex, setSelectedSearchIndex, handleSearchSelect],
  );

  const visibleTree = useMemo(() => {
    if (!isMobileVariant || showSearchDropdown || !searchQuery.trim()) return tree;
    return filterTreeNodes(tree, searchQuery);
  }, [isMobileVariant, showSearchDropdown, searchQuery, tree]);

  const isDraftFolder = (node: FileTreeNode) =>
    !isMobileVariant &&
    node.file_type === "folder" &&
    (node.id.endsWith("-draft-folder") || DRAFT_FOLDER_NAMES.includes(node.title));

  const handleDraftUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files || files.length === 0 || !currentProjectId) return;
    const projectId = currentProjectId;
    const picked = Array.from(files);
    e.target.value = "";
    const { files: created, failed } = await importDrafts(projectId, picked, "file_tree");
    if ((!failed || created.length > 0) && mountedRef.current && projectId === activeProjectIdRef.current) {
      triggerFileTreeRefresh();
    }
  };

  const handleToggleSnippet = useCallback((e: React.MouseEvent, node: FileTreeNode) => {
    e.stopPropagation();
    if (isMaterialAttachedRef.current(node.id)) {
      removeMaterial(node.id);
      return;
    }
    const success = addMaterial(node.id, node.title);
    if (!success && isAtLimitRef.current) {
      toast.info(t("editor:fileTree.maxMaterials", { max: MAX_ATTACHED_MATERIALS }));
    }
  }, [addMaterial, removeMaterial, t]);

  // Debounced hover/focus intent prefetch into preloadedFileCache (user/project-scoped, 10s TTL).
  const prefetchTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const prefetchInFlightRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    const timers = prefetchTimersRef.current;
    const inFlight = prefetchInFlightRef.current;
    return () => {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
      inFlight.clear();
    };
  }, [currentProjectId]);

  const cancelPrefetchFile = useCallback((fileId: string) => {
    const timer = prefetchTimersRef.current.get(fileId);
    if (timer !== undefined) {
      clearTimeout(timer);
      prefetchTimersRef.current.delete(fileId);
    }
  }, []);

  useEffect(() => {
    const handleFileRemoved = (event: Event) => {
      const detail = (event as CustomEvent<FileRemovedDetail>).detail;
      if (!detail?.fileId) return;
      cancelPrefetchFile(detail.fileId);
      invalidatePreloadedFile(queryClient, userId, detail.projectId, detail.fileId);
    };
    window.addEventListener(FILE_REMOVED_EVENT, handleFileRemoved);
    return () => window.removeEventListener(FILE_REMOVED_EVENT, handleFileRemoved);
  }, [cancelPrefetchFile, queryClient, userId]);

  const schedulePrefetchFile = useCallback((fileId: string) => {
    if (!queryClient || !currentProjectId || typeof fileApi?.get !== "function") return;
    if (isFileRemoved(currentProjectId, fileId)) return;
    if (peekPreloadedFile(queryClient, userId, currentProjectId, fileId)) return;
    if (prefetchInFlightRef.current.has(fileId) || prefetchTimersRef.current.has(fileId)) return;

    const projectIdAtSchedule = currentProjectId;
    const timer = setTimeout(() => {
      prefetchTimersRef.current.delete(fileId);
      if (!mountedRef.current || activeProjectIdRef.current !== projectIdAtSchedule) return;
      if (isFileRemoved(projectIdAtSchedule, fileId)) return;
      if (peekPreloadedFile(queryClient, userId, projectIdAtSchedule, fileId)) return;
      if (prefetchInFlightRef.current.has(fileId)) return;

      const epochAtFetch = getPreloadedFileEpoch(projectIdAtSchedule, fileId);
      prefetchInFlightRef.current.add(fileId);
      void fileApi.get(fileId)
        .then((file) => {
          if (!mountedRef.current || activeProjectIdRef.current !== projectIdAtSchedule) return;
          if (isFileRemoved(projectIdAtSchedule, fileId)) return;
          if (file && file.project_id === projectIdAtSchedule) {
            seedPreloadedFile(queryClient, userId, projectIdAtSchedule, file, Date.now(), epochAtFetch);
          }
        })
        .catch(() => {
          // Intent prefetch is best-effort; click load surfaces real errors.
        })
        .finally(() => {
          prefetchInFlightRef.current.delete(fileId);
        });
    }, FILE_PREFETCH_DEBOUNCE_MS);
    prefetchTimersRef.current.set(fileId, timer);
  }, [activeProjectIdRef, currentProjectId, mountedRef, queryClient, userId]);

  const addToChatLabel = t("editor:fileTree.addToChat");
  const removeFromChatLabel = t("editor:fileTree.removeFromChat");
  const deleteLabel = t("common:delete");

  const renderCreateRow = (node: FileTreeNode, depth: number) => {
    if (isCreating !== node.id) return null;
    const onInputKeyDown = (e: React.KeyboardEvent) => {
      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") handleCreate(node.id);
      else if (e.key === "Escape") cancelCreate();
    };
    if (isMobileVariant) {
      return (
        <div className="flex items-center gap-2 px-4 py-2 bg-[hsl(var(--bg-tertiary))]" style={{ paddingLeft: `${28 + depth * 16}px` }}>
          <input
            type="text"
            value={newItemName}
            onChange={(e) => setNewItemName(e.target.value)}
            onKeyDown={onInputKeyDown}
            placeholder={getPlaceholder(newItemType)}
            autoFocus
            className="flex-1 min-w-0 bg-[hsl(var(--bg-primary))] border border-[hsl(var(--accent-primary))] rounded-lg px-3 py-2 text-base text-[hsl(var(--text-primary))] placeholder-[hsl(var(--text-secondary))] focus:outline-none min-h-[44px]"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => handleCreate(node.id)}
            disabled={!newItemName.trim()}
            aria-label={t("common:confirm")}
            title={t("common:confirm")}
            className="min-h-[44px] min-w-[44px] shrink-0 flex items-center justify-center rounded-lg bg-[hsl(var(--primary))] text-[hsl(var(--primary-foreground))] hover:bg-[hsl(var(--primary-hover))] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            <Check size={18} />
          </button>
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={cancelCreate}
            aria-label={t("common:cancel")}
            title={t("common:cancel")}
            className="min-h-[44px] min-w-[44px] shrink-0 flex items-center justify-center rounded-lg border border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))] text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] transition-colors"
          >
            <X size={18} />
          </button>
        </div>
      );
    }
    return (
      <div className="flex items-center gap-2 px-2 py-1" style={{ marginLeft: 12 }}>
        <input
          data-testid="file-tree-new-item-input"
          type="text"
          value={newItemName}
          onChange={(e) => setNewItemName(e.target.value)}
          onBlur={cancelCreate}
          onKeyDown={onInputKeyDown}
          placeholder={getPlaceholder(newItemType)}
          autoFocus
          className="flex-1 bg-[hsl(var(--bg-tertiary))] border border-[hsl(var(--accent-primary))] rounded px-2 py-1 text-sm text-[hsl(var(--text-primary))] placeholder-[hsl(var(--text-secondary))] focus:outline-none"
        />
      </div>
    );
  };

  const renderNode = (node: FileTreeNode, depth = 0): React.ReactNode => {
    const isFolder = node.file_type === "folder";
    const isSelected = selectedItem?.id === node.id;
    const attached = isMaterialAttached(node.id);

    if (!isFolder) {
      return (
        <FileTreeLeafRow
          key={node.id}
          node={node}
          depth={depth}
          isMobileVariant={isMobileVariant}
          isSelected={isSelected}
          attached={attached}
          onSelect={handleSelect}
          onPrefetch={schedulePrefetchFile}
          onCancelPrefetch={cancelPrefetchFile}
          onToggleSnippet={handleToggleSnippet}
          onDelete={handleDelete}
          addToChatLabel={addToChatLabel}
          removeFromChatLabel={removeFromChatLabel}
          deleteLabel={deleteLabel}
        />
      );
    }

    const isExpanded = expandedFolders.has(node.id);
    const createFileType = getCreateFileType(node.title, node.id);
    const folderCreateLabel = `${t("common:create")} ${t(`common:fileTypes.${createFileType}`, { defaultValue: createFileType })}`;
    const activateNode = () => toggleFolder(node.id);
    const actionBtnClass = isMobileVariant
      ? "min-h-[44px] min-w-[44px] p-2 rounded-lg flex items-center justify-center text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--accent-primary))] active:bg-[hsl(var(--bg-tertiary))] touch-target"
      : "p-2 md:p-1 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 flex items-center justify-center text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--accent-primary))]";

    const folderActions = (
      <>
        <button
          type="button"
          data-testid="file-tree-create-child"
          onClick={(e) => { e.stopPropagation(); startCreate(node.id, createFileType); }}
          className={actionBtnClass}
          title={folderCreateLabel}
          aria-label={folderCreateLabel}
        >
          <Plus size={isMobileVariant ? 20 : 14} />
        </button>
        {isDraftFolder(node) && (
          <button
            type="button"
            data-testid="file-tree-upload-draft"
            onClick={(e) => { e.stopPropagation(); draftFileInputRef.current?.click(); }}
            disabled={isImportingDrafts}
            className={`${actionBtnClass} ${isImportingDrafts ? "opacity-50 cursor-not-allowed" : ""}`}
            title={t("editor:fileTree.uploadDraft")}
            aria-label={t("editor:fileTree.uploadDraft")}
          >
            <Upload size={14} />
          </button>
        )}
        {isMaterialFolder(node) && (
          <button
            type="button"
            data-testid="file-tree-upload-material"
            onClick={triggerUpload}
            disabled={isUploading}
            className={`${actionBtnClass} ${isUploading ? "opacity-50 cursor-not-allowed" : ""}`}
            title={t("editor:fileTree.uploadMaterial")}
            aria-label={t("editor:fileTree.uploadMaterial")}
          >
            <Upload size={isMobileVariant ? 18 : 14} />
          </button>
        )}
      </>
    );

    const emptyFolderLabel = isMaterialFolder(node)
      ? t("editor:fileTree.emptyMaterialFolder")
      : t("editor:fileTree.emptyFolder");

    return (
      <div
        key={node.id}
        className={isMobileVariant ? "select-none" : undefined}
        style={!isMobileVariant && depth > 0 ? { marginLeft: 12 } : undefined}
      >
        <div
          data-testid={isMobileVariant ? undefined : "file-tree-node"}
          data-file-id={isMobileVariant ? undefined : node.id}
          data-file-type={isMobileVariant ? undefined : node.file_type}
          data-file-title={isMobileVariant ? undefined : node.title}
          role="treeitem"
          tabIndex={isMobileVariant ? undefined : 0}
          aria-level={isMobileVariant ? undefined : depth + 1}
          aria-expanded={isExpanded}
          className={isMobileVariant
            ? "flex items-center gap-3 px-4 cursor-pointer transition-colors min-h-[44px] text-[hsl(var(--text-primary))] active:bg-[hsl(var(--bg-tertiary))]"
            : "flex items-center gap-2 px-2 py-1.5 rounded-lg cursor-pointer group transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[hsl(var(--accent-primary))] text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))]"}
          style={isMobileVariant ? { paddingLeft: `${12 + depth * 16}px` } : undefined}
          onClick={activateNode}
          onKeyDown={isMobileVariant ? undefined : (e) => {
            if (e.target !== e.currentTarget) return;
            if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activateNode(); }
            else if ((e.key === "ArrowRight" && !isExpanded) || (e.key === "ArrowLeft" && isExpanded)) { e.preventDefault(); toggleFolder(node.id); }
            else if (moveTreeFocus(e.currentTarget, e.key)) { e.preventDefault(); }
          }}
        >
          <ChevronRight size={isMobileVariant ? 20 : 14} aria-hidden="true" className={`text-[hsl(var(--text-secondary))] shrink-0 motion-chevron ${isExpanded ? "rotate-90" : ""}`} />
          <span className="shrink-0 text-[hsl(var(--text-secondary))]">
            {renderFileIcon(node.file_type, isMobileVariant ? 20 : 16)}
          </span>
          <span className={`flex-1 min-w-0 truncate ${isMobileVariant ? "text-base font-medium" : ""}`}>{node.title}</span>

          {isMobileVariant ? (
            <>
              <div className="flex items-center gap-0.5 shrink-0">{folderActions}</div>
              <span data-testid="file-tree-folder-count" className="min-w-[1.5rem] shrink-0 text-right text-sm tabular-nums text-[hsl(var(--text-secondary))]">
                {node.children?.length || 0}
              </span>
            </>
          ) : (
            <>
              <div className={`${isMobile && (isDraftFolder(node) || isMaterialFolder(node)) ? "opacity-100" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100"} flex items-center gap-0.5 shrink-0 transition-opacity`}>
                {folderActions}
              </div>
              <span data-testid="file-tree-folder-count" className="min-w-[1.5rem] shrink-0 text-right text-xs tabular-nums text-[hsl(var(--text-secondary))]">
                {node.children?.length || 0}
              </span>
            </>
          )}
        </div>

        {isMobileVariant && renderCreateRow(node, depth)}

        <AnimatedCollapse open={isExpanded} fast role={isMobileVariant ? undefined : "group"} className={isMobileVariant ? undefined : "mt-0.5"}>
          {() => (
            <>
              {!isMobileVariant && renderCreateRow(node, depth)}
              {node.children && node.children.length > 0 ? (
                isMobileVariant ? <div>{node.children.map((child) => renderNode(child, depth + 1))}</div> : node.children.map((child) => renderNode(child, depth + 1))
              ) : (isMobileVariant || treeHasFiles) && isCreating !== node.id ? (
                <div
                  className={isMobileVariant ? "px-4 py-3 text-[hsl(var(--text-secondary))] text-sm italic" : "px-2 py-2 text-[hsl(var(--text-secondary))] text-xs italic"}
                  style={isMobileVariant ? { paddingLeft: `${28 + depth * 16}px` } : { marginLeft: 12 }}
                >
                  {emptyFolderLabel}
                </div>
              ) : null}
            </>
          )}
        </AnimatedCollapse>
      </div>
    );
  };

  const loadErrorNotice = loadError ? (
    <div role="alert" className="p-3 text-sm text-[hsl(var(--text-secondary))]">
      <p>{t("editor:fileTree.loadFailed")}</p>
      <Button type="button" variant="secondary" size="touch" className="mt-2" disabled={loading} aria-busy={loading} onClick={() => void loadData(true)}>
        {t(loading ? "common:loading" : "common:retry")}
      </Button>
    </div>
  ) : null;

  const renderDisabledMobileSearch = (placeholder: string) =>
    isMobileVariant ? (
      <div className="p-3 border-b border-[hsl(var(--border-color))]">
        <FileSearchInput value="" onChange={() => {}} onClear={() => {}} placeholder={placeholder} className="w-full opacity-50 pointer-events-none" disabled />
      </div>
    ) : null;

  if (loading && isInitialLoad && tree.length === 0) {
    return (
      <div className={isMobileVariant ? `flex flex-col h-full ${className || ""}` : "w-full h-full flex items-center justify-center text-[hsl(var(--text-secondary))]"}>
        {renderDisabledMobileSearch(t("common:loading"))}
        <div className={isMobileVariant ? "flex-1 flex items-center justify-center text-[hsl(var(--text-secondary))]" : undefined}>
          {t("common:loading")}
        </div>
      </div>
    );
  }

  if (tree.length === 0) {
    return (
      <div className={isMobileVariant ? `flex flex-col h-full ${className || ""}` : "w-full h-full flex flex-col items-center justify-center text-[hsl(var(--text-secondary))] p-4"}>
        {renderDisabledMobileSearch(t("editor:fileTree.searchPlaceholder"))}
        <div className={isMobileVariant ? "flex-1 flex flex-col items-center justify-center text-[hsl(var(--text-secondary))] p-4" : "flex flex-col items-center justify-center"}>
          {loadErrorNotice || (
            <>
              <Folder size={48} className="mb-4 opacity-30" />
              <p className="text-sm">{t("editor:fileTree.folderEmpty")}</p>
              <p className="text-xs mt-1">{t("editor:fileTree.createWithAI")}</p>
            </>
          )}
        </div>
      </div>
    );
  }

  const deleteDialog = (
    <ConfirmDialog
      open={pendingDelete !== null && pendingDelete.projectId === currentProjectId}
      onClose={() => { if (!deletingFile) setPendingDelete(null); }}
      onConfirm={handleConfirmDelete}
      title={t("common:confirmDelete")}
      message={pendingDelete?.title ?? ""}
      variant="danger"
      loading={deletingFile}
      confirmLabel={t("common:delete")}
      cancelLabel={t("common:cancel")}
    />
  );

  return (
    <div
      data-testid={isMobileVariant ? "file-tree" : undefined}
      className={isMobileVariant ? `flex flex-col h-full overflow-hidden ${className || ""}` : "w-full h-full text-sm overflow-auto p-2"}
    >
      <input type="file" ref={fileInputRef} onChange={handleFileUpload} accept=".txt,.md" className="hidden" />
      {!isMobileVariant && (
        <input type="file" ref={draftFileInputRef} onChange={handleDraftUpload} accept={DRAFT_IMPORT_ACCEPT} multiple className="hidden" />
      )}

      <div className={isMobileVariant ? "p-3 border-b border-[hsl(var(--border-color))] shrink-0" : "mb-2 px-2 relative"}>
        <div className={isMobileVariant ? "relative" : "flex items-center gap-2"}>
          <FileSearchInput
            value={searchQuery}
            onChange={(value) => {
              setSearchQuery(value);
              if (!isMobileVariant) { openSearch(); setSelectedSearchIndex(0); }
            }}
            onClear={handleClearSearch}
            onFocus={() => (isMobileVariant ? setIsSearchFocused(true) : openSearch())}
            onBlur={isMobileVariant ? () => setTimeout(() => setIsSearchFocused(false), 150) : undefined}
            onKeyDown={isMobileVariant ? handleMobileSearchKeyDown : undefined}
            placeholder={t("editor:fileTree.searchPlaceholder")}
            className={isMobileVariant ? "w-full" : "flex-1"}
          />
          {isMobileVariant && (
            <SearchResultsDropdown
              results={searchResults}
              selectedIndex={selectedSearchIndex}
              onSelect={handleSearchSelect}
              onHover={setSelectedSearchIndex}
              visible={showSearchDropdown}
              loading={isSearching}
              onClose={() => setIsSearchFocused(false)}
            />
          )}
        </div>
        {!isMobileVariant && isSearchDropdownMounted && (
          <SearchResultsDropdown
            results={searchResults}
            selectedIndex={selectedSearchIndex}
            onSelect={handleSearchSelect}
            onHover={setSelectedSearchIndex}
            visible={showSearchDropdown}
            loading={isSearching}
            onClose={closeSearch}
          />
        )}
      </div>

      {loadErrorNotice}
      {isMobileVariant && uploadError && (
        <div className="mx-3 mt-2 px-3 py-2 bg-[hsl(var(--error)/0.1)] border border-[hsl(var(--error)/0.3)] rounded text-[hsl(var(--error-text))] text-xs">
          {uploadError}
        </div>
      )}
      {isMobileVariant && isUploading && (
        <div className="mx-3 mt-2 px-3 py-2 bg-[hsl(var(--accent-primary)/0.1)] border border-[hsl(var(--accent-primary)/0.3)] rounded text-[hsl(var(--accent-primary))] text-xs">
          {t("editor:fileTree.uploading")}
        </div>
      )}

      <div className={isMobileVariant ? "flex-1 overflow-y-auto overflow-x-hidden -webkit-overflow-scrolling-touch" : undefined}>
        {isMobileVariant && visibleTree.length === 0 && searchQuery && !showSearchDropdown ? (
          <div className="flex flex-col items-center justify-center gap-3 py-12 px-4 text-center text-[hsl(var(--text-secondary))]">
            <Search size={32} className="opacity-30" />
            <p className="text-sm">{t("editor:fileTree.noSearchResults")}</p>
            <Button type="button" variant="secondary" size="touch" onClick={handleClearSearch}>
              {t("common:clearSearch")}
            </Button>
          </div>
        ) : (
          <div role="tree" aria-label={t("editor:sidebar.files")}>
            {visibleTree.map((node) => renderNode(node, 0))}
          </div>
        )}
      </div>

      {deleteDialog}
    </div>
  );
};
