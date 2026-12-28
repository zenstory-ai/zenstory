import React, { useState, useEffect, useCallback, useLayoutEffect, useRef } from "react";
import {
  History,
  RotateCcw,
  GitCompare,
  Feather,
  User,
  Settings,
  Clock,
  X,
  Plus,
  Minus,
  FileText,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { fileVersionApi } from "../lib/api";
import { ApiError } from "../lib/apiClient";
import { handleApiError } from "../lib/errorHandler";
import { toast } from "../lib/toast";
import { formatRelativeTime } from "../lib/dateUtils";
import { describeVersionSummary } from "../lib/versionSummary";
import type { FileVersion, VersionComparison } from "../types";
import { DiffViewer } from "./DiffViewer";
import { Modal } from "./ui/Modal";
import { Button } from "./ui/Button";
import { Badge } from "./ui/Badge";
import { IconButton } from "./ui/IconButton";
import { ConfirmDialog } from "./ui/ConfirmDialog";
import { logger } from "../lib/logger";
import { UpgradePromptModal } from "./subscription/UpgradePromptModal";
import { useIsMobile } from "../hooks/useMediaQuery";
import { usePaidPlanWhenOpen } from "../hooks/usePaidPlanWhenOpen";
import { useUpgradeExposure } from "../hooks/useUpgradeExposure";
import { trackUpgradeClick } from "../lib/upgradeAnalytics";
import { buildUpgradeUrl, getUpgradePromptDefinition } from "../config/upgradeExperience";

const VERSION_PAGE_SIZE = 50;

/** A full history makes room for new versions, so a listed version can be gone. */
const isVersionGone = (err: unknown) =>
  err instanceof ApiError && err.errorCode === "ERR_VERSION_NOT_FOUND";

interface FileVersionHistoryProps {
  open?: boolean;
  fileId: string;
  fileTitle: string;
  hasUnsavedChanges?: boolean;
  onClose: () => void;
  onBeforeRollback?: () => void | Promise<void>;
  onRollback?: (versionNumber: number) => void | Promise<void>;
  onViewContent?: (content: string, versionNumber: number) => void;
}

interface VersionRowProps {
  version: FileVersion;
  isCurrent: boolean;
  canRollback: boolean;
  isSelected: boolean;
  isRollingBack: boolean;
  t: (key: string, params?: Record<string, unknown>) => string;
  onSelectVersion: (versionNumber: number) => void;
  onViewContent: (versionNumber: number) => void;
  onRollback: (versionNumber: number) => void;
}

function getChangeTypeIcon(_changeType: string, changeSource: string) {
  if (changeSource === "ai") {
    return <Feather size={14} className="text-[hsl(var(--text-secondary))]" />;
  }
  if (changeSource === "system") {
    return <Settings size={14} className="text-[hsl(var(--text-secondary))]" />;
  }
  return <User size={14} className="text-[hsl(var(--accent-primary))]" />;
}

function getChangeTypeLabel(
  changeType: string,
  changeSource: string,
  t: (key: string, params?: Record<string, unknown>) => string
) {
  // The author saved after reviewing AI changes (accept/reject per paragraph):
  // the text is theirs, so the badge must not read "AI 编辑".
  if (changeType === 'ai_edit' && changeSource === 'user') return t('types.reviewed');
  const typeMap: Record<string, string> = {
    create: 'types.created',
    edit: 'types.edited',
    ai_edit: 'types.aiEdited',
    restore: 'types.rolledBack',
    auto_save: 'types.autoSave',
  };
  // 未知类型不露出内部取值，按普通编辑显示。
  return t(typeMap[changeType] ?? 'types.edited');
}

const VersionRow: React.FC<VersionRowProps> = ({
  version,
  isCurrent,
  canRollback,
  isSelected,
  isRollingBack,
  t,
  onSelectVersion,
  onViewContent,
  onRollback,
}) => {
  const summaryText = describeVersionSummary(version.change_summary, t);

  return (
    <div
      tabIndex={0}
      className={`px-4 py-3 border-l-2 cursor-pointer transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[hsl(var(--accent-primary)/0.6)] ${
        isSelected
          ? "bg-[hsl(var(--accent-primary)/0.1)] border-l-[hsl(var(--accent-primary))]"
          : "border-l-transparent hover:bg-[hsl(var(--bg-tertiary))]"
      }`}
      onClick={() => onSelectVersion(version.version_number)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onSelectVersion(version.version_number);
        }
      }}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 py-1">
          <span className="text-sm font-semibold text-[hsl(var(--text-primary))]">
            v{version.version_number}
          </span>
          <Badge icon={getChangeTypeIcon(version.change_type, version.change_source)} className="whitespace-nowrap">
            {getChangeTypeLabel(version.change_type, version.change_source, t)}
          </Badge>
          {isCurrent && (
            <Badge variant="success" className="whitespace-nowrap">
              {t('currentText')}
            </Badge>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <IconButton
            onClick={(e) => {
              e.stopPropagation();
              onViewContent(version.version_number);
            }}
            label={t('viewContent')}
            icon={<FileText size={16} />}
          />
          {canRollback && (
            <IconButton
              onClick={(e) => {
                e.stopPropagation();
                onRollback(version.version_number);
              }}
              label={t('rollback')}
              icon={<RotateCcw size={16} />}
              disabled={isRollingBack}
            />
          )}
        </div>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[hsl(var(--text-secondary))]">
        <span className="inline-flex items-center gap-1 whitespace-nowrap">
          <Clock size={12} className="shrink-0" />
          {formatRelativeTime(version.created_at)}
        </span>
        <span className="whitespace-nowrap">{t('wordCount', { count: version.word_count })}</span>
        {(version.lines_added > 0 ||
          version.lines_removed > 0) && (
          <span className="inline-flex flex-wrap items-center gap-2">
            {version.lines_added > 0 && (
              <span className="text-[hsl(var(--success-text))] inline-flex items-center whitespace-nowrap">
                <Plus size={12} />
                {t('linesAdded', { count: version.lines_added })}
              </span>
            )}
            {version.lines_removed > 0 && (
              <span className="text-[hsl(var(--error-text))] inline-flex items-center whitespace-nowrap">
                <Minus size={12} />
                {t('linesRemoved', { count: version.lines_removed })}
              </span>
            )}
          </span>
        )}
      </div>

      {summaryText && (
        <div className="mt-2 break-words text-xs text-[hsl(var(--text-secondary))]">
          {summaryText}
        </div>
      )}
    </div>
  );
};

export const FileVersionHistory: React.FC<FileVersionHistoryProps> = ({
  open = true,
  fileId,
  fileTitle,
  hasUnsavedChanges = false,
  onClose,
  onBeforeRollback,
  onRollback,
  onViewContent,
}) => {
  const { t } = useTranslation('versions');
  const fileVersionUpgradePrompt = getUpgradePromptDefinition("file_version_quota_blocked");
  const [versions, setVersions] = useState<FileVersion[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);
  const [total, setTotal] = useState(0);
  const [selectedVersions, setSelectedVersions] = useState<number[]>([]);
  const [comparison, setComparison] = useState<VersionComparison | null>(null);
  const [isComparing, setIsComparing] = useState(false);
  const [showComparison, setShowComparison] = useState(false);
  const [showUpgradeModal, setShowUpgradeModal] = useState(false);
  const [isRollingBack, setIsRollingBack] = useState(false);
  const [pendingRollback, setPendingRollback] = useState<number | null>(null);
  // Only the server can tell whether the live text is already in history.
  // A missing field (older server) leaves every row unmarked.
  const [currentVersionNumber, setCurrentVersionNumber] = useState<number | null>(null);
  // Manual versions the plan keeps per file; null while unknown or unlimited.
  const [userVersionLimit, setUserVersionLimit] = useState<number | null>(null);
  const showsVersionLimit = open && userVersionLimit !== null;
  const { isPaid, resolved: planResolved } = usePaidPlanWhenOpen(showsVersionLimit);
  const showsUpgradeEntry = showsVersionLimit && planResolved && !isPaid;
  const upgradeEntryRef = useUpgradeExposure({
    enabled: showsUpgradeEntry,
    source: fileVersionUpgradePrompt.source,
    surface: "card",
    placement: "version-history",
  });
  const rollbackInFlightRef = useRef(false);
  const [preview, setPreview] = useState<{ content: string; versionNumber: number } | null>(null);
  // Phones (<768px) hide the list (display:none) while a preview or comparison
  // is open, which drops its scroll position; remember it so closing returns to
  // the row. From 768px up the list stays visible beside the preview and the
  // author may keep scrolling it, so it is never treated as hidden there.
  const isMobile = useIsMobile();
  const listRef = useRef<HTMLDivElement>(null);
  const listScrollRef = useRef(0);
  const listHidden = isMobile && (showComparison || preview !== null);
  const listRequestGenerationRef = useRef(0);
  const fileContextGenerationRef = useRef(0);
  const translateRef = useRef(t);

  useEffect(() => {
    translateRef.current = t;
  }, [t]);

  const loadVersions = useCallback(async (offset = 0, append = false) => {
    const requestGeneration = ++listRequestGenerationRef.current;
    const fileContextGeneration = fileContextGenerationRef.current;
    if (append) {
      setLoadingMore(true);
      setPageError(null);
    } else {
      setLoading(true);
      setError(null);
      setPageError(null);
    }
    try {
      const response = await fileVersionApi.getVersions(fileId, {
        limit: VERSION_PAGE_SIZE,
        offset,
      });
      if (
        requestGeneration !== listRequestGenerationRef.current ||
        fileContextGeneration !== fileContextGenerationRef.current
      ) {
        return;
      }
      if (!append) {
        const limit = response.user_version_limit ?? -1;
        setCurrentVersionNumber(response.current_version_number ?? null);
        setUserVersionLimit(limit > 0 ? limit : null);
        // Deselect rows that are no longer listed. A preview closes only when its
        // version is certainly gone, not when it may sit on a later page.
        const listed = response.versions.map((version) => version.version_number);
        const isComplete = listed.length >= response.total;
        setSelectedVersions((current) => current.filter((number) => listed.includes(number)));
        setPreview((current) =>
          current &&
          !listed.includes(current.versionNumber) &&
          (isComplete || current.versionNumber > Math.min(...listed))
            ? null
            : current,
        );
      }
      setVersions((current) => {
        if (!append) return response.versions;
        const existing = new Set(current.map((version) => version.version_number));
        return [
          ...current,
          ...response.versions.filter((version) => !existing.has(version.version_number)),
        ];
      });
      setTotal(response.total);
    } catch (err) {
      if (
        requestGeneration !== listRequestGenerationRef.current ||
        fileContextGeneration !== fileContextGenerationRef.current
      ) {
        return;
      }
      if (append) setPageError(translateRef.current('loadFailed'));
      else setError(translateRef.current('loadFailed'));
      logger.error("Failed to load versions:", err);
    } finally {
      if (
        requestGeneration === listRequestGenerationRef.current &&
        fileContextGeneration === fileContextGenerationRef.current
      ) {
        setLoading(false);
        setLoadingMore(false);
      }
    }
  }, [fileId]);

  useEffect(() => {
    if (!open) return;
    fileContextGenerationRef.current += 1;
    setVersions([]);
    setTotal(0);
    setCurrentVersionNumber(null);
    setUserVersionLimit(null);
    setPendingRollback(null);
    setSelectedVersions([]);
    setComparison(null);
    setIsComparing(false);
    setShowComparison(false);
    setIsRollingBack(false);
    setPreview(null);
    setLoadingMore(false);
    listScrollRef.current = 0;
    void loadVersions(0, false);
    return () => {
      fileContextGenerationRef.current += 1;
      listRequestGenerationRef.current += 1;
    };
  }, [loadVersions, open]);

  useLayoutEffect(() => {
    if (listHidden) return;
    if (listRef.current) listRef.current.scrollTop = listScrollRef.current;
  }, [listHidden]);

  // Retrying cannot bring a replaced version back: say so and show what is left.
  const handleVersionGone = async (versionNumber?: number) => {
    toast.error(translateRef.current('versionGone'));
    if (versionNumber !== undefined) {
      setSelectedVersions((current) => current.filter((number) => number !== versionNumber));
      setPreview((current) => (current?.versionNumber === versionNumber ? null : current));
    }
    await loadVersions(0, false);
  };

  const handleSelectVersion = (versionNumber: number) => {
    if (selectedVersions.includes(versionNumber)) {
      setSelectedVersions(selectedVersions.filter((v) => v !== versionNumber));
    } else if (selectedVersions.length < 2) {
      setSelectedVersions([...selectedVersions, versionNumber]);
    } else {
      // Replace the older selection
      setSelectedVersions([selectedVersions[1], versionNumber]);
    }
  };

  const handleCompare = async () => {
    if (selectedVersions.length !== 2) return;

    const fileContextGeneration = fileContextGenerationRef.current;
    setIsComparing(true);
    try {
      const [v1, v2] = [...selectedVersions].sort((a, b) => a - b);
      const result = await fileVersionApi.compare(fileId, v1, v2);
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      setComparison(result);
      setPreview(null);
      setShowComparison(true);
    } catch (err) {
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      if (isVersionGone(err)) {
        // Either side may be the missing one; the reloaded list settles which.
        await handleVersionGone();
        return;
      }
      logger.error("Failed to compare versions:", err);
      toast.error(translateRef.current('compareFailed'));
    } finally {
      if (fileContextGeneration === fileContextGenerationRef.current) {
        setIsComparing(false);
      }
    }
  };

  const handleRollback = (versionNumber: number) => {
    if (rollbackInFlightRef.current) return;
    setPendingRollback(versionNumber);
  };

  const handleConfirmRollback = () => {
    const versionNumber = pendingRollback;
    setPendingRollback(null);
    if (versionNumber !== null) void performRollback(versionNumber);
  };

  const performRollback = async (versionNumber: number) => {
    if (rollbackInFlightRef.current) return;
    const fileContextGeneration = fileContextGenerationRef.current;
    let submitted = false;
    try {
      await onBeforeRollback?.();
      if (fileContextGeneration !== fileContextGenerationRef.current || rollbackInFlightRef.current) return;
      rollbackInFlightRef.current = true;
      submitted = true;
      setIsRollingBack(true);
      const result = await fileVersionApi.rollback(fileId, versionNumber);
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      if (!result.snapshot_created) {
        if (result.version_quota_exceeded) {
          if (fileVersionUpgradePrompt.surface === "modal") {
            setShowUpgradeModal(true);
          } else {
            toast.error(translateRef.current('quota.limitDescription'));
          }
        } else {
          toast.error(translateRef.current('rollbackHistoryNotSaved', {
            defaultValue: '正文已恢复，但本次恢复未能写入版本历史。',
          }));
        }
      }
      await loadVersions(0, false);
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      await onRollback?.(versionNumber);
    } catch (err) {
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      if (
        err instanceof ApiError &&
        err.errorCode === "ERR_QUOTA_FILE_VERSIONS_EXCEEDED"
      ) {
        if (fileVersionUpgradePrompt.surface === "modal") {
          setShowUpgradeModal(true);
        } else {
          toast.error(handleApiError(err));
        }
        return;
      }
      if (isVersionGone(err)) {
        await handleVersionGone(versionNumber);
        return;
      }
      logger.error("Failed to rollback:", err);
      toast.error(translateRef.current('rollbackFailed'));
    } finally {
      if (submitted) {
        rollbackInFlightRef.current = false;
        if (fileContextGeneration === fileContextGenerationRef.current) setIsRollingBack(false);
      }
    }
  };

  const handleClose = () => {
    // Before submission close still cancels via the generation guard. Once a
    // write starts, retain the dialog until the owning editor is reconciled.
    if (!rollbackInFlightRef.current) onClose();
  };

  const handleViewContent = async (versionNumber: number) => {
    const fileContextGeneration = fileContextGenerationRef.current;
    try {
      const response = await fileVersionApi.getVersionContent(
        fileId,
        versionNumber
      );
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      if (onViewContent) {
        onViewContent(response.content, versionNumber);
      } else {
        setComparison(null);
        setShowComparison(false);
        setPreview({ content: response.content, versionNumber });
      }
    } catch (err) {
      if (fileContextGeneration !== fileContextGenerationRef.current) return;
      if (isVersionGone(err)) {
        await handleVersionGone(versionNumber);
        return;
      }
      logger.error("Failed to get version content:", err);
      toast.error(translateRef.current('viewContentFailed', {
        defaultValue: '加载该版本失败，请重试',
      }));
    }
  };

  return (
    <>
      <Modal
        open={open}
        onClose={handleClose}
        size="xl"
        className={`${showComparison || preview ? 'h-[min(80vh,720px)]' : 'max-h-[min(80vh,720px)]'} p-0 overflow-hidden`}
        bodyClassName="p-0 flex flex-col overflow-hidden"
        ariaLabel={`${t('title')} - ${fileTitle}`}
        showCloseButton={false}
      >
      {/* Header */}
      <div className="px-4 py-4 shrink-0 border-b border-[hsl(var(--border-color))] flex items-start justify-between gap-3 bg-[hsl(var(--bg-secondary))]">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <History size={18} className="shrink-0 text-[hsl(var(--text-secondary))]" />
            <h2 className="text-base font-semibold text-[hsl(var(--text-primary))]">{t('title')}</h2>
          </div>
          <p className="mt-1 break-words text-sm text-[hsl(var(--text-secondary))]">{fileTitle}</p>
          {showsVersionLimit && (
            <div
              ref={upgradeEntryRef}
              data-testid="version-limit-note"
              className="mt-1 text-xs leading-relaxed text-[hsl(var(--text-secondary))]"
            >
              {t('quota.keepsLatest', { limit: userVersionLimit })}
              {showsUpgradeEntry && (
                <button
                  type="button"
                  className="ml-1 inline-flex items-center rounded-sm text-[hsl(var(--accent-primary))] hover:underline max-md:min-h-11 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)]"
                  onClick={() => {
                    trackUpgradeClick(fileVersionUpgradePrompt.source, "primary", "billing", "card");
                    window.location.assign(
                      buildUpgradeUrl(fileVersionUpgradePrompt.billingPath, fileVersionUpgradePrompt.source),
                    );
                  }}
                >
                  {t('quota.keepMore')}
                </button>
              )}
            </div>
          )}
        </div>
        <IconButton
          onClick={handleClose}
          disabled={isRollingBack}
          label={t('common:close')}
          icon={<X size={18} />}
        />
      </div>

      {/* Selection actions */}
      {selectedVersions.length > 0 && (
      <div className="px-4 py-2 shrink-0 border-b border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))] flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-medium text-[hsl(var(--accent-primary))]">
            {t('selectedVersions', { count: selectedVersions.length })}
          </span>
          {selectedVersions.length === 1 && (
            <span className="text-[hsl(var(--text-secondary))]">
              · {t('selectOneMoreToCompare', { defaultValue: '再选 1 个版本即可对比' })}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="ghost"
            size={isMobile ? 'touch' : 'sm'}
            onClick={() => setSelectedVersions([])}
          >
            {t('clearSelection', { defaultValue: '取消选择' })}
          </Button>
          {selectedVersions.length === 2 && (
            <Button
              type="button"
              variant="primary"
              size={isMobile ? 'touch' : 'sm'}
              onClick={handleCompare}
              disabled={isComparing}
              leftIcon={<GitCompare size={14} />}
            >
              {isComparing ? t('comparing') : t('compare')}
            </Button>
          )}
        </div>
      </div>
      )}

      {/* Content */}
      <div className="flex-1 min-h-0 overflow-hidden flex">
        {/* Version List */}
        <div
          ref={listRef}
          onScroll={(e) => {
            if (!listHidden) listScrollRef.current = e.currentTarget.scrollTop;
          }}
          data-testid="version-list"
          // Under 768px the list is too narrow beside a preview (one character per
          // line), so the preview takes the whole dialog and closing it returns here.
          className={`${
            showComparison || preview
              ? "hidden md:block md:w-1/3 md:border-r md:border-[hsl(var(--border-color))]"
              : "w-full"
          } min-h-0 overflow-y-auto bg-[hsl(var(--bg-primary))]`}
        >
          {loading && (
            <div className="p-8 text-center text-[hsl(var(--text-secondary))]">{t('loading')}</div>
          )}

          {error && (
            <div role="alert" className="p-8 flex flex-col items-center gap-3 text-center text-[hsl(var(--error-text))]">
              <span>{error}</span>
              <Button variant="secondary" size={isMobile ? 'touch' : 'sm'} onClick={() => void loadVersions(0, false)}>
                {t('common:retry')}
              </Button>
            </div>
          )}

          {!loading && !error && versions.length === 0 && (
            <div className="p-8 text-center text-[hsl(var(--text-secondary))]">
              {t('noVersions')}
            </div>
          )}

          {!loading && !error && versions.length > 0 && (
            <div
              data-testid="version-list-rows"
              className="divide-y divide-[hsl(var(--border-color))]"
            >
              {versions.map((version) => {
                const isCurrent = currentVersionNumber !== null && version.version_number === currentVersionNumber;
                return (
                  <VersionRow
                    key={version.version_number}
                    version={version}
                    isCurrent={isCurrent}
                    canRollback={!isCurrent || hasUnsavedChanges}
                    isSelected={selectedVersions.includes(version.version_number)}
                    isRollingBack={isRollingBack}
                    t={t}
                    onSelectVersion={handleSelectVersion}
                    onViewContent={handleViewContent}
                    onRollback={handleRollback}
                  />
                );
              })}
              {versions.length < total && (
                <div className="p-3 flex flex-col items-center gap-2">
                  {pageError && <span role="alert" className="text-xs text-[hsl(var(--error-text))]">{pageError}</span>}
                  <Button
                    type="button"
                    variant="secondary"
                    size={isMobile ? 'touch' : 'sm'}
                    disabled={loadingMore}
                    onClick={() => void loadVersions(versions.length, true)}
                  >
                    {loadingMore
                      ? t('loading')
                      : t('loadMore', { defaultValue: '加载更多' })}
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Comparison Panel */}
        {showComparison && comparison && (
          <div className="w-full md:w-2/3 min-w-0 flex flex-col bg-[hsl(var(--bg-primary))]">
            <div className="px-4 py-2 border-b border-[hsl(var(--border-color))] bg-[hsl(var(--bg-tertiary))] flex items-center justify-between">
              <span className="text-sm text-[hsl(var(--text-secondary))]">
                {t('versionTo', { v1: comparison.version1.number, v2: comparison.version2.number })}
              </span>
              <IconButton
                onClick={() => setShowComparison(false)}
                label={t('closePreview', { defaultValue: '关闭预览' })}
                icon={<X size={14} />}
              />
            </div>
            <div className="flex-1 overflow-auto">
              <DiffViewer comparison={comparison} />
            </div>
          </div>
        )}

        {preview && (
          <div data-testid="version-preview" className="w-full md:w-2/3 min-w-0 flex flex-col bg-[hsl(var(--bg-primary))]">
            <div className="px-4 py-2 border-b border-[hsl(var(--border-color))] bg-[hsl(var(--bg-tertiary))] flex items-center justify-between gap-2">
              <span className="text-sm text-[hsl(var(--text-secondary))]">
                {t('versionPreview', {
                  version: preview.versionNumber,
                  defaultValue: '版本 {{version}} 预览',
                })}
              </span>
              <div className="flex items-center gap-1">
                {(currentVersionNumber !== preview.versionNumber || hasUnsavedChanges) && (
                  <Button
                    type="button"
                    variant="secondary"
                    size={isMobile ? 'touch' : 'sm'}
                    onClick={() => handleRollback(preview.versionNumber)}
                    disabled={isRollingBack}
                    leftIcon={<RotateCcw size={14} />}
                  >
                    {t('rollback')}
                  </Button>
                )}
                <IconButton
                  onClick={() => setPreview(null)}
                  label={t('closePreview', { defaultValue: '关闭预览' })}
                  icon={<X size={14} />}
                />
              </div>
            </div>
            <pre className="flex-1 overflow-auto whitespace-pre-wrap break-words p-4 text-sm text-[hsl(var(--text-primary))] font-[family-name:var(--font-body)] leading-relaxed">
              {preview.content}
            </pre>
          </div>
        )}
      </div>
      </Modal>

      <ConfirmDialog
        open={pendingRollback !== null}
        onClose={() => setPendingRollback(null)}
        onConfirm={handleConfirmRollback}
        title={t('rollback')}
        message={t('rollbackConfirm', { version: pendingRollback ?? '' })}
        confirmLabel={t('rollbackConfirmButton')}
        cancelLabel={t('common:cancel')}
        variant="warning"
      />

      <UpgradePromptModal
        open={showUpgradeModal}
        onClose={() => setShowUpgradeModal(false)}
        promptId="file_version_quota_blocked"
        title={t("quota.limitTitle")}
        description={t("quota.limitDescription")}
        paidDescription={t("quota.paidLimitDescription", {
          defaultValue: "正文照常保存，只是这次没有生成新版本。",
        })}
        primaryLabel={t("quota.upgradePrimary")}
        secondaryLabel={t("quota.upgradeSecondary")}
      />
    </>
  );
};

export default FileVersionHistory;
