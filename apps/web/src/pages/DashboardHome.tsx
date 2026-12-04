import React, { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { logger } from "../lib/logger";
import { Book, FileText, Clapperboard, Sparkles } from "../components/icons";
import { DashboardPageHeader } from "../components/dashboard/DashboardPageHeader";
import { DashboardSearchBar } from "../components/dashboard/DashboardSearchBar";
import { DashboardEmptyState } from "../components/dashboard/DashboardEmptyState";
import { ProjectCard } from "../components/dashboard/ProjectCard";
import { ProjectDeleteConfirmDialog } from "../components/dashboard/ProjectDeleteConfirmDialog";
import { filterAndSortProjects, useProjectDeleteDialog } from "../hooks/useProjectList";
import { PROJECT_TYPE_STYLES } from "../components/dashboard/projectTypeStyles";
import { Button } from "../components/ui/Button";
import { projectApi } from "../lib/api";
import type { ProjectTemplate } from "../lib/api";
import { ApiError } from "../lib/apiClient";
import { handleApiError } from "../lib/errorHandler";
import { toast } from "../lib/toast";
import { useAuth } from "../contexts/AuthContext";
import { useProject } from "../contexts/ProjectContext";
import { useProjectsProgress } from "../hooks/useProjectsProgress";
import { preloadRoute } from "../hooks/usePreloadRoute";
import { getLastOpenedFile } from "../lib/lastOpenedFile";
import {
  BOOTSTRAP_DEFAULT_CHAT_LIMIT,
  isProjectBootstrapAvailable,
  startProjectBootstrap,
} from "../lib/workbenchBootstrap";
import type { Project, ProjectType } from "../types";
import { useIsMobile, useIsTablet } from "../hooks/useMediaQuery";
import { useSlidingIndicator } from "../hooks/useSlidingIndicator";
import { QuotaBadge } from "../components/subscription/QuotaBadge";
import { UpgradePromptModal } from "../components/subscription/UpgradePromptModal";
import { IdeaQuotaWallModal } from "../components/subscription/IdeaQuotaWallModal";
import { reportActivationEvent } from "../lib/activationEvents";
import { useAiMessageQuota } from "../hooks/useAiMessageQuota";
import { readHeldDashboardIdea, useHeldDashboardIdea } from "../hooks/useHeldDashboardIdea";
import { getUpgradePromptDefinition } from "../config/upgradeExperience";
import { FirstWorkEntry } from "../components/dashboard/FirstWorkEntry";
import { untouchedFirstWork, useFirstWork } from "../hooks/useFirstWork";
import { firstWorkQueryKey, type FirstWorkState } from "../lib/firstWorkApi";
import { useDashboardProjectType } from "../hooks/useDashboardProjectType";
import { MAX_AGENT_MESSAGE_CHARS } from "../lib/agentLimits";
import { DRAFT_IMPORT_ACCEPT, useDraftImport } from "../hooks/useDraftImport";
import { requestChatOnOpen } from "../lib/pendingInspiration";
import { Upload } from "lucide-react";
import { DashboardBannerSlot } from "../components/announcements/DashboardBannerSlot";
import { PREFERABLE_PROJECT_TYPES, isPreferableProjectType } from "../lib/preferredProjectType";

const TEMPLATES_STALE_TIME_MS = 30 * 60 * 1000;

/** A default name the author already uses gets the next number (「我的小说 2」), so the list never shows twins. */
function uniqueWorkName(base: string, projects: ReadonlyArray<{ name: string }>): string {
  const taken = new Set(projects.map((project) => project.name.trim()));
  if (!taken.has(base)) return base;
  let number = 2;
  while (taken.has(`${base} ${number}`)) number += 1;
  return `${base} ${number}`;
}

interface ProjectTypeConfigItem {
  icon: React.ComponentType<{ className?: string }>;
  labelKey: string;
  colorClass: string;
  bgClass: string;
  gradientFrom: string;
  gradientTo: string;
  placeholderKey: string;
  descriptionKey: string;
}

const PROJECT_TYPE_CONFIG: Record<ProjectType, ProjectTypeConfigItem> = {
  novel: {
    icon: Book,
    labelKey: 'projectType.novel.name',
    colorClass: PROJECT_TYPE_STYLES.novel.colorClass,
    bgClass: PROJECT_TYPE_STYLES.novel.bgClass,
    gradientFrom: PROJECT_TYPE_STYLES.novel.gradientFrom,
    gradientTo: PROJECT_TYPE_STYLES.novel.gradientTo,
    placeholderKey: 'inspiration.novelPlaceholder',
    descriptionKey: 'inspiration.novelDesc',
  },
  short: {
    icon: FileText,
    labelKey: 'projectType.short.name',
    colorClass: PROJECT_TYPE_STYLES.short.colorClass,
    bgClass: PROJECT_TYPE_STYLES.short.bgClass,
    gradientFrom: PROJECT_TYPE_STYLES.short.gradientFrom,
    gradientTo: PROJECT_TYPE_STYLES.short.gradientTo,
    placeholderKey: 'inspiration.shortPlaceholder',
    descriptionKey: 'inspiration.shortDesc',
  },
  screenplay: {
    icon: Clapperboard,
    labelKey: 'projectType.screenplay.name',
    colorClass: PROJECT_TYPE_STYLES.screenplay.colorClass,
    bgClass: PROJECT_TYPE_STYLES.screenplay.bgClass,
    gradientFrom: PROJECT_TYPE_STYLES.screenplay.gradientFrom,
    gradientTo: PROJECT_TYPE_STYLES.screenplay.gradientTo,
    placeholderKey: 'inspiration.screenplayPlaceholder',
    descriptionKey: 'inspiration.screenplayDesc',
  },
};

interface DashboardInspirationComposerProps {
  userId: string | null;
  isMobile: boolean;
  projects: Project[];
  templates: Record<string, ProjectTemplate> | null;
  availableProjectTypes: readonly ProjectType[];
  activeTab: ProjectType;
  setActiveTab: (type: ProjectType) => void;
  rememberCreatedType: (type: ProjectType) => void;
  startInFirstWork: { projectId: string; fileId: string } | null;
  contextCreateProject: (name: string, description?: string, projectType?: ProjectType) => Promise<Project>;
  onQuotaProjectsExceeded: () => void;
}

/**
 * Isolated composer holding `inspiration` keystroke state so typing in the
 * textarea never re-renders the Dashboard header, QuotaBadge, or ProjectCard grid.
 */
const DashboardInspirationComposer = React.memo(function DashboardInspirationComposer({
  userId,
  isMobile,
  projects,
  templates,
  availableProjectTypes,
  activeTab,
  setActiveTab,
  rememberCreatedType,
  startInFirstWork,
  contextCreateProject,
  onQuotaProjectsExceeded,
}: DashboardInspirationComposerProps) {
  const { t, i18n } = useTranslation(['dashboard', 'home', 'common', 'chat']);
  const navigate = useNavigate();
  const projectQuotaUpgradePrompt = getUpgradePromptDefinition("project_quota_blocked");

  const [isQuickCreating, setIsQuickCreating] = useState(false);
  const draftInputRef = useRef<HTMLInputElement>(null);
  const { importFiles: importDrafts, isImporting: isImportingDrafts } = useDraftImport();
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // An idea held back while today's AI messages were used up comes back after a reload.
  const [inspiration, setInspiration] = useState(() => readHeldDashboardIdea(userId ?? undefined));
  const inspirationTooLong = inspiration.length > MAX_AGENT_MESSAGE_CHARS;
  const aiMessageQuota = useAiMessageQuota();
  useHeldDashboardIdea(userId ?? undefined, inspiration, aiMessageQuota.exhausted);
  const [showIdeaQuotaModal, setShowIdeaQuotaModal] = useState(false);

  const getTranslatedConfig = (type: string | undefined) => {
    const rawType = type ?? "";
    const safeType = isPreferableProjectType(rawType) ? rawType : "novel";
    const config = PROJECT_TYPE_CONFIG[safeType];
    return {
      ...config,
      label: t(config.labelKey),
      placeholder: t(config.placeholderKey),
      description: t(config.descriptionKey),
    };
  };

  /**
   * 「已有稿子？导入」: a new work of the selected type named after the file, its chapters
   * imported (no model call), opened on chapter 1. Picking happens first, so cancelling the
   * file picker creates nothing.
   */
  const handleImportDrafts = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (picked.length === 0 || isQuickCreating || isImportingDrafts) return;
    setIsQuickCreating(true);
    const stem = picked[0].name.replace(/\.(txt|md)$/i, "").trim().slice(0, 40);
    const name = uniqueWorkName(stem || templates?.[activeTab]?.default_project_name || t(`defaults.${activeTab}`) || t('defaults.untitled'), projects);
    try {
      const project = await contextCreateProject(name, undefined, activeTab);
      if (!project.id) {
        logger.error("Create project succeeded but missing project id:", project);
        toast.error(t('common:operationFailed'));
        return;
      }
      rememberCreatedType(activeTab);
      const { files: created } = await importDrafts(project.id, picked, "dashboard");
      // The author already went elsewhere: do not pull them back to the new work.
      if (!mountedRef.current) return;
      // A failed upload still opens the new work, where the empty state offers the import again.
      navigate(created.length ? `/project/${project.id}?file=${encodeURIComponent(created[0].id)}` : `/project/${project.id}`);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) {
        if (
          error instanceof ApiError &&
          error.errorCode === "ERR_QUOTA_PROJECTS_EXCEEDED" &&
          projectQuotaUpgradePrompt.surface === "modal"
        ) {
          onQuotaProjectsExceeded();
        } else {
          toast.error(handleApiError(error));
        }
      }
    } finally {
      setIsQuickCreating(false);
    }
  };

  /** ChatPanel sends this as the work's first message when it opens (see lib/pendingInspiration). */
  const storeInspiration = (projectId: string, content: string) => {
    localStorage.setItem(
      `zenstory_inspiration_${projectId}`,
      JSON.stringify({ content, projectType: activeTab, timestamp: Date.now() })
    );
  };

  const handleQuickCreate = async () => {
    if (isQuickCreating || inspirationTooLong) return;

    const insp = inspiration.trim();
    if (insp && aiMessageQuota.exhausted) {
      void reportActivationEvent(userId, { event_name: "ai_send_blocked_quota", surface: "dashboard", is_mobile: isMobile });
      setShowIdeaQuotaModal(true);
      return;
    }

    if (startInFirstWork) {
      const { projectId, fileId } = startInFirstWork;
      try {
        if (insp) storeInspiration(projectId, insp);
        else if (isMobile) requestChatOnOpen(projectId);
      } catch (error) {
        // Storage full or blocked: keep the idea in the box rather than open without it.
        toast.error(handleApiError(error));
        return;
      }
      setInspiration("");
      navigate(`/project/${projectId}?file=${encodeURIComponent(fileId)}`);
      return;
    }

    setIsQuickCreating(true);
    const defaultName = uniqueWorkName(
      templates?.[activeTab]?.default_project_name || t(`defaults.${activeTab}`) || t('defaults.untitled'),
      projects,
    );

    try {
      // Use ProjectContext's createProject for unified state management
      const project = await contextCreateProject(defaultName, undefined, activeTab);
      const projectId = project.id;

      if (!projectId) {
        logger.error("Create project succeeded but missing project id:", project);
        toast.error(t('common:operationFailed'));
        return;
      }

      // No idea: phones open the new work on the AI tab, where its starter cards are.
      if (!insp && isMobile) requestChatOnOpen(projectId);

      // Store inspiration to localStorage for ChatPanel auto-send (if provided)
      if (insp) storeInspiration(projectId, insp);

      rememberCreatedType(activeTab);

      // Clean up form state
      setInspiration("");

      navigate(`/project/${projectId}`);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) {
        if (
          error instanceof ApiError &&
          error.errorCode === "ERR_QUOTA_PROJECTS_EXCEEDED" &&
          projectQuotaUpgradePrompt.surface === "modal"
        ) {
          onQuotaProjectsExceeded();
        } else {
          toast.error(handleApiError(error));
        }
      }
    } finally {
      setIsQuickCreating(false);
    }
  };

  const { containerRef: typeTabsRef, indicatorRef: typeTabsIndicatorRef } = useSlidingIndicator<HTMLDivElement>(
    activeTab,
    [isMobile, availableProjectTypes.join(","), i18n.language],
  );

  // One example premise, marked 「例如：」 so it never reads as text already filled in; the first
  // reply writes an opening from even a vague idea, so it needs no instructions about what to produce.
  const resolvedInspirationPlaceholder = t(`dashboard:inspiration.example.${activeTab}`);

  return (
    <>
      {/* One surface owns the idea, its format and the creation action. */}
      <div className="dashboard-composer" data-testid="dashboard-composer">
        <textarea
          placeholder={resolvedInspirationPlaceholder}
          data-testid="dashboard-inspiration-input"
          disabled={isQuickCreating}
          aria-label={t('inspiration.title')}
          aria-invalid={inspirationTooLong}
          aria-describedby={inspirationTooLong ? 'dashboard-inspiration-too-long' : undefined}
          className="dashboard-idea w-full resize-none bg-transparent text-base leading-7 text-[hsl(var(--text-primary))] placeholder:text-[hsl(var(--text-secondary))] disabled:cursor-not-allowed disabled:opacity-60"
          value={inspiration}
          onChange={(e) => setInspiration(e.target.value)}
          onKeyDown={(e) => {
            // Phones: the keyboard's return key adds a line instead of creating a half-written work.
            if (!isMobile && e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) {
              e.preventDefault();
              void handleQuickCreate();
            }
          }}
        />
        {inspirationTooLong && (
          <p id="dashboard-inspiration-too-long" role="alert" className="px-1 pb-3 text-sm tabular-nums text-[hsl(var(--error-text))] motion-error-shake">
            {t('chat:input.tooLong', { count: inspiration.length, max: MAX_AGENT_MESSAGE_CHARS })}
          </p>
        )}
        <div className="dashboard-composer-footer">
          <div ref={typeTabsRef} className="group/seg relative flex flex-wrap items-center gap-1" data-testid="dashboard-project-type-tabs">
            <span
              ref={typeTabsIndicatorRef}
              aria-hidden="true"
              data-animate="false"
              data-testid="dashboard-type-indicator"
              className="pointer-events-none absolute top-0 left-0 rounded-lg bg-[hsl(var(--accent-primary)/0.15)] opacity-0 motion-segmented-indicator"
            />
            {availableProjectTypes.map((type) => {
              const config = getTranslatedConfig(type);
              const isActive = activeTab === type;
              return (
                <button
                  key={type}
                  type="button"
                  onClick={() => setActiveTab(type)}
                  aria-pressed={isActive}
                  data-segment-active={isActive ? "true" : undefined}
                  className={`
                    relative z-10 dashboard-type-button flex items-center gap-2 rounded-lg font-medium transition-[color,transform] duration-[var(--duration-instant)] ease-[var(--ease-standard)] active:scale-[0.975] motion-reduce:active:scale-100 border-transparent! border touch-target
                    ${isMobile
                      ? "px-2.5 py-2 text-xs"
                      : "px-3 py-2 text-sm"
                    }
                    ${isActive
                      ? "bg-[hsl(var(--accent-primary)/0.15)] group-data-[indicator-ready=true]/seg:bg-transparent text-[hsl(var(--accent-primary))] border-transparent!"
                      : "text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-secondary)/0.5)] border-transparent"
                    }
                  `}
                >
                  <config.icon className={isMobile ? "w-3.5 h-3.5" : "w-4 h-4"} />
                  {config.label}
                </button>
              );
            })}
          </div>
          <Button
            onClick={() => void handleQuickCreate()}
            isLoading={isQuickCreating}
            disabled={inspirationTooLong}
            loadingText={t('common.creatingProject', { defaultValue: '正在创建项目…' })}
            size={isMobile ? "touch" : "md"}
            leftIcon={<Sparkles className="h-4 w-4" />}
            className="dashboard-create-action shrink-0 min-w-[128px]"
            data-testid="create-project-button"
          >
            {t('common.createButton')}
          </Button>
        </div>
      </div>

      {/* Authors who arrive with a manuscript start from it instead of an idea. */}
      <div className="mt-3 mb-8 flex items-center justify-start">
        <input
          ref={draftInputRef}
          type="file"
          accept={DRAFT_IMPORT_ACCEPT}
          multiple
          className="hidden"
          aria-label={t('importDrafts')}
          data-testid="dashboard-import-input"
          onChange={(event) => { void handleImportDrafts(event); }}
        />
        <button
          type="button"
          data-testid="dashboard-import-drafts"
          onClick={() => draftInputRef.current?.click()}
          disabled={isQuickCreating || isImportingDrafts}
          className="inline-flex min-h-[44px] md:min-h-0 md:py-1.5 items-center gap-1.5 rounded-lg px-2 text-xs text-[hsl(var(--text-secondary))] hover:bg-[hsl(var(--bg-tertiary))] hover:text-[hsl(var(--text-primary))] transition-colors disabled:opacity-50"
        >
          <Upload className="h-3.5 w-3.5 shrink-0" />
          {t('importDrafts')}
        </button>
      </div>

      <IdeaQuotaWallModal
        open={showIdeaQuotaModal}
        onClose={() => setShowIdeaQuotaModal(false)}
        resetAt={aiMessageQuota.resetAt}
        lifetimeExhausted={aiMessageQuota.lifetimeExhausted}
        lifetimeLimit={aiMessageQuota.lifetimeLimit}
      />
    </>
  );
});

export default function DashboardHome() {
  const { t, i18n } = useTranslation(['dashboard', 'home', 'common', 'chat']);
  const projectQuotaUpgradePrompt = getUpgradePromptDefinition("project_quota_blocked");
  const navigate = useNavigate();
  const { user } = useAuth();
  const {
    projects,
    loading: projectsLoading,
    error: projectsError,
    createProject: contextCreateProject,
    deleteProject: contextDeleteProject,
    refreshProjects,
  } = useProject();
  const projectProgress = useProjectsProgress(projects.length);

  // Mobile and tablet detection
  const isMobile = useIsMobile();
  const isTablet = useIsTablet();
  const showDeleteAction = isMobile || isTablet;
  const userId = user?.id ?? null;

  // New-user funnel: the account reached the home page. The helper sends it once per account
  // (a later layout change does not resend) and stays silent on failure.
  useEffect(() => {
    void reportActivationEvent(userId, { event_name: "dashboard_viewed", is_mobile: isMobile });
  }, [userId, isMobile]);

  const queryClient = useQueryClient();
  const { data: templates = null } = useQuery<Record<string, ProjectTemplate> | null>({
    queryKey: ["project-templates", i18n.language],
    queryFn: async () => {
      try {
        return (await projectApi.getTemplates()) ?? null;
      } catch (error) {
        logger.error("Failed to load templates:", error);
        return null;
      }
    },
    staleTime: TEMPLATES_STALE_TIME_MS,
  });

  // The landing page type card (or a short-story / screenwriter onboarding answer)
  // decides which tab a new author starts on.
  // While the auto-created first work is untouched and of the selected type, 「开始创作」 opens
  // it (with the idea, if any) rather than leaving it behind as a second, empty work.
  const firstWork = useFirstWork(userId);
  const untouched = untouchedFirstWork(firstWork.data);
  // The server's type for the first work decides, so a click right after initialization (before
  // the project list has refreshed) still opens it; older servers omit it and the list decides.
  const untouchedType = untouched
    ? untouched.projectType ?? projects.find((project) => project.id === untouched.projectId)?.project_type ?? null
    : null;
  const { activeTab, hasChoice, setActiveTab, rememberCreatedType } = useDashboardProjectType(projects, untouchedType);
  const startInFirstWork = untouched && untouchedType === activeTab ? untouched : null;
  const [searchQuery, setSearchQuery] = useState("");
  const [showProjectQuotaUpgradeModal, setShowProjectQuotaUpgradeModal] = useState(false);
  const {
    pendingDeleteProjectId,
    setPendingDeleteProjectId,
    deletingProject,
    closeDeleteDialog,
    confirmDelete,
  } = useProjectDeleteDialog(contextDeleteProject, {
    onDeleted: (projectId) => {
      if (firstWork.data?.project_id === projectId) {
        // A deleted first work must not keep 「开始创作」 pointing at it; the server state follows.
        queryClient.setQueryData<FirstWorkState>(firstWorkQueryKey(userId), (state) =>
          state ? { ...state, available: false } : state);
        void queryClient.invalidateQueries({ queryKey: firstWorkQueryKey(userId) });
      }
    },
    onError: (error) => {
      if (
        error instanceof ApiError &&
        error.errorCode === "ERR_QUOTA_PROJECTS_EXCEEDED" &&
        projectQuotaUpgradePrompt.surface === "modal"
      ) {
        setShowProjectQuotaUpgradeModal(true);
        return true;
      }
    },
  });

  const availableProjectTypes = useMemo(() => {
    if (!templates) {
      return PREFERABLE_PROJECT_TYPES;
    }
    const available = Object.keys(templates).filter(isPreferableProjectType);
    return available.length > 0 ? available : PREFERABLE_PROJECT_TYPES;
  }, [templates]);

  const recentProjects = useMemo(
    () => filterAndSortProjects(projects, searchQuery),
    [projects, searchQuery],
  );

  useEffect(() => {
    if (!availableProjectTypes.includes(activeTab)) {
      setActiveTab(availableProjectTypes[0] ?? "novel");
    }
  }, [activeTab, availableProjectTypes, setActiveTab]);

  const handleOpenProject = useCallback((projectId?: string) => {
    if (projectId) navigate(`/project/${projectId}`);
  }, [navigate]);

  const handleDeleteProject = useCallback((projectId?: string) => {
    if (projectId) {
      setPendingDeleteProjectId(projectId);
    }
  }, [setPendingDeleteProjectId]);

  const handlePrefetchProject = useCallback((projectId: string) => {
    preloadRoute(() => import("./ProjectEditor"), "/project");
    if (userId && isProjectBootstrapAvailable()) {
      void startProjectBootstrap(queryClient, {
        userId,
        projectId,
        fileId: getLastOpenedFile(userId, projectId),
        chatLimit: BOOTSTRAP_DEFAULT_CHAT_LIMIT,
      }).catch(() => {});
    }
  }, [queryClient, userId]);

  const handleQuotaProjectsExceeded = useCallback(() => {
    setShowProjectQuotaUpgradeModal(true);
  }, []);

  return (
    <>
      <section className="dashboard-start" aria-label={t("inspiration.title")}>
        {userId && <DashboardBannerSlot accountId={userId} />}
        {/* Header Section */}
        <DashboardPageHeader
          title={t('hero.greeting', { name: user?.nickname || user?.username || t('hero.defaultName') })}
          subtitle={t('hero.question')}
          action={<QuotaBadge />}
        />

        {/* No stored or picked type on this device: the server chooses from the onboarding persona. */}
        <FirstWorkEntry key={userId} userId={userId} preferredType={hasChoice ? activeTab : null}
          ideaGoesHere={Boolean(startInFirstWork)} onCreated={refreshProjects} />

        <DashboardInspirationComposer
          userId={userId}
          isMobile={isMobile}
          projects={projects}
          templates={templates}
          availableProjectTypes={availableProjectTypes}
          activeTab={activeTab}
          setActiveTab={setActiveTab}
          rememberCreatedType={rememberCreatedType}
          startInFirstWork={startInFirstWork}
          contextCreateProject={contextCreateProject}
          onQuotaProjectsExceeded={handleQuotaProjectsExceeded}
        />
      </section>

      {/* Recent Projects Section */}
      <div className="mb-7">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold text-[hsl(var(--text-primary))]">
              {t('projects.recent')}
            </h2>
            <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-[hsl(var(--accent-primary)/0.1)] text-[hsl(var(--accent-primary))]">
              {searchQuery ? recentProjects.length : projects.length}
            </span>
          </div>
        </div>

        {projectsLoading ? (
          <div className={`grid ${isMobile ? "grid-cols-1" : isTablet ? "grid-cols-2" : "lg:grid-cols-3"} gap-3.5`}>
            {Array.from({ length: isMobile ? 2 : 3 }).map((_, index) => (
              <div
                key={`project-skeleton-${index}`}
                className="rounded-2xl border border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))] p-4"
              >
                <div className="h-4 w-2/3 rounded bg-[hsl(var(--bg-tertiary))] animate-pulse mb-3" />
                <div className="h-3 w-full rounded bg-[hsl(var(--bg-tertiary))] animate-pulse mb-2" />
                <div className="h-3 w-4/5 rounded bg-[hsl(var(--bg-tertiary))] animate-pulse" />
              </div>
            ))}
          </div>
        ) : projectsError ? (
          // A failed load must not read as "no projects yet" and invite a duplicate.
          <div role="alert" className="rounded-2xl border border-[hsl(var(--error)/0.3)] bg-[hsl(var(--error)/0.08)] p-6 text-center">
            <p className="mb-4 text-[hsl(var(--text-primary))]">{projectsError}</p>
            <Button variant="secondary" size={isMobile ? "touch" : "md"} onClick={() => void refreshProjects()}>
              {t('common.retry')}
            </Button>
          </div>
        ) : projects.length === 0 ? (
          <DashboardEmptyState
            icon={Book}
            title={t('projects.empty')}
            description={t('projects.emptyHint')}
          />
        ) : (
          <>
            {/* Search Bar (only show if more than 6 projects) */}
            {projects.length > 6 && (
              <DashboardSearchBar
                value={searchQuery}
                onChange={setSearchQuery}
                placeholder={t('projects.searchPlaceholder')}
                className="mb-5"
              />
            )}

            {recentProjects.length === 0 && (
              <DashboardEmptyState
                icon={Book}
                title={t('projects.noMatch')}
                description={t('projects.tryDifferent')}
                action={
                  searchQuery ? (
                    <Button
                      variant="secondary"
                      size={isMobile ? "touch" : "md"}
                      onClick={() => setSearchQuery("")}
                    >
                      {t('common:clearSearch')}
                    </Button>
                  ) : undefined
                }
              />
            )}

            {/* Project Cards Grid */}
            <div className={`grid ${isMobile ? "grid-cols-1" : isTablet ? "grid-cols-2" : "lg:grid-cols-3"} gap-3.5`}>
              {recentProjects.map((project) => (
                <ProjectCard
                  key={project.id}
                  project={project}
                  progress={project.id ? projectProgress.get(project.id) : undefined}
                  onOpen={handleOpenProject}
                  onDelete={handleDeleteProject}
                  onPrefetch={handlePrefetchProject}
                  alwaysShowDelete={showDeleteAction}
                  data-testid="project-card"
                />
              ))}
            </div>
          </>
        )}
      </div>

      <ProjectDeleteConfirmDialog
        open={pendingDeleteProjectId !== null}
        loading={deletingProject}
        onClose={closeDeleteDialog}
        onConfirm={confirmDelete}
      />

      <UpgradePromptModal
        open={showProjectQuotaUpgradeModal}
        onClose={() => setShowProjectQuotaUpgradeModal(false)}
        promptId="project_quota_blocked"
        title={t('projects.quotaExceededTitle', {
          defaultValue: '项目数已达上限',
        })}
        description={t('projects.quotaExceededDesc', {
          defaultValue: '当前套餐的项目数已用完。升级 Pro 可以建更多项目，也可以先删除不再需要的项目。',
        })}
        primaryLabel={t('dashboard:billing.ctaUpgradePro', '开通 Pro')}
        secondaryLabel={t('home:pricingTeaser.viewPricing', '查看套餐权益')}
      />
    </>
  );
}
