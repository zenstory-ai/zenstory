import { useCallback, useContext, useState, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { QueryClientContext } from "@tanstack/react-query";
import { Book, Plus } from "../components/icons";
import { DashboardSearchBar } from "../components/dashboard/DashboardSearchBar";
import { DashboardEmptyState } from "../components/dashboard/DashboardEmptyState";
import { ProjectCard } from "../components/dashboard/ProjectCard";
import { ProjectDeleteConfirmDialog } from "../components/dashboard/ProjectDeleteConfirmDialog";
import { filterAndSortProjects, useProjectDeleteDialog } from "../hooks/useProjectList";
import { PROJECT_TYPE_STYLES, SUPPORTED_PROJECT_TYPES } from "../components/dashboard/projectTypeStyles";
import { Button } from "../components/ui/Button";
import { useOptionalAuth } from "../contexts/AuthContext";
import { useProject } from "../contexts/ProjectContext";
import { useProjectsProgress } from "../hooks/useProjectsProgress";
import { preloadRoute } from "../hooks/usePreloadRoute";
import { getLastOpenedFile } from "../lib/lastOpenedFile";
import {
  BOOTSTRAP_DEFAULT_CHAT_LIMIT,
  isProjectBootstrapAvailable,
  startProjectBootstrap,
} from "../lib/workbenchBootstrap";
import type { ProjectType } from "../types";
import { useIsMobile, useIsTablet } from "../hooks/useMediaQuery";
import { DashboardPageHeader } from "../components/dashboard/DashboardPageHeader";
import { DashboardFilterPills, type FilterPillOption } from "../components/dashboard/DashboardFilterPills";

export default function DashboardProjects() {
  const { t } = useTranslation(['dashboard', 'common']);
  const navigate = useNavigate();
  const queryClient = useContext(QueryClientContext);
  const auth = useOptionalAuth();
  const userId = auth?.user?.id ?? null;
  const {
    projects,
    loading,
    error,
    refreshProjects,
    deleteProject: contextDeleteProject,
  } = useProject();
  const projectProgress = useProjectsProgress(projects.length);

  const isMobile = useIsMobile();
  const isTablet = useIsTablet();
  const showDeleteAction = isMobile || isTablet;

  const [searchQuery, setSearchQuery] = useState("");
  const [filterType, setFilterType] = useState<ProjectType | "all">("all");
  const {
    pendingDeleteProjectId,
    setPendingDeleteProjectId,
    deletingProject,
    closeDeleteDialog,
    confirmDelete,
  } = useProjectDeleteDialog(contextDeleteProject);

  const handleOpenProject = useCallback((projectId?: string) => {
    if (projectId) navigate(`/project/${projectId}`);
  }, [navigate]);

  const handleDeleteProject = useCallback((projectId?: string) => {
    setPendingDeleteProjectId(projectId || null);
  }, [setPendingDeleteProjectId]);

  const handlePrefetchProject = useCallback((projectId: string) => {
    preloadRoute(() => import("./ProjectEditor"), "/project");
    if (userId && queryClient && isProjectBootstrapAvailable()) {
      void startProjectBootstrap(queryClient, {
        userId,
        projectId,
        fileId: getLastOpenedFile(userId, projectId),
        chatLimit: BOOTSTRAP_DEFAULT_CHAT_LIMIT,
      }).catch(() => {});
    }
  }, [queryClient, userId]);

  // Filter options for DashboardFilterPills
  const filterOptions: FilterPillOption<ProjectType | "all">[] = useMemo(() => {
    return [
      { value: "all", label: t('projects.filterAll') },
      ...SUPPORTED_PROJECT_TYPES.map((type) => ({
        value: type,
        label: t(PROJECT_TYPE_STYLES[type].labelKey),
        icon: PROJECT_TYPE_STYLES[type].icon,
      })),
    ];
  }, [t]);

  const filteredProjects = useMemo(
    () => filterAndSortProjects(projects, searchQuery, filterType),
    [projects, searchQuery, filterType],
  );

  return (
    <>
      {/* Header */}
      <DashboardPageHeader
        title={t('projects.all')}
        action={
          <Button
            size={isMobile ? "touch" : "md"}
            onClick={() => navigate('/dashboard')}
            leftIcon={<Plus className="w-4 h-4" />}
          >
            {t('projects.new')}
          </Button>
        }
      />

      {/* Search and Filter — progressive disclosure: only show when there are projects to filter */}
      {!loading && !error && projects.length > 0 && <div className={`flex ${isMobile ? "flex-col gap-3" : "items-center gap-4"} mb-6`}>
        <DashboardSearchBar
          value={searchQuery}
          onChange={setSearchQuery}
          placeholder={t('projects.searchPlaceholder')}
          className="flex-1"
        />
        <DashboardFilterPills
          options={filterOptions}
          value={filterType}
          onChange={setFilterType}
        />
      </div>}

      {/* Projects Count */}
      {!loading && !error && projects.length > 0 && <div className="text-sm tabular-nums text-[hsl(var(--text-secondary))] mb-4">
        {t('projects.count', { count: filteredProjects.length })}
      </div>}

      {loading && (
        <div role="status" data-testid="projects-loading" aria-label={t('common.loading')} className="grid gap-3.5 md:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((item) => (
            <div key={item} className="h-32 skeleton-shimmer rounded-2xl border border-[hsl(var(--border-color))]" />
          ))}
        </div>
      )}

      {!loading && error && (
        <div role="alert" className="rounded-2xl border border-[hsl(var(--error)/0.3)] bg-[hsl(var(--error)/0.08)] p-6 text-center">
          <p className="mb-4 text-[hsl(var(--text-primary))]">{error}</p>
          <Button variant="secondary" size={isMobile ? "touch" : "md"} onClick={() => void refreshProjects()}>
            {t('common.retry')}
          </Button>
        </div>
      )}

      {/* Empty State */}
      {!loading && !error && filteredProjects.length === 0 && (
        <DashboardEmptyState
          icon={Book}
          title={searchQuery || filterType !== "all" ? t('projects.noMatch') : t('projects.empty')}
          description={searchQuery || filterType !== "all" ? t('projects.tryDifferent') : t('projects.emptyHintProjectsPage')}
          action={
            searchQuery || filterType !== "all" ? (
              <Button
                variant="secondary"
                size={isMobile ? "touch" : "md"}
                onClick={() => {
                  setSearchQuery("");
                  setFilterType("all");
                }}
              >
                {t('projects.clearFilters')}
              </Button>
            ) : undefined
          }
        />
      )}

      {/* Project Cards Grid */}
      {!loading && !error && filteredProjects.length > 0 && (
        <div className={`grid ${isMobile ? "grid-cols-1" : isTablet ? "grid-cols-2" : "lg:grid-cols-3"} gap-3.5 motion-content-reveal`}>
          {filteredProjects.map((project) => (
            <ProjectCard
              key={project.id}
              project={project}
              progress={project.id ? projectProgress.get(project.id) : undefined}
              onOpen={handleOpenProject}
              onDelete={handleDeleteProject}
              onPrefetch={handlePrefetchProject}
              alwaysShowDelete={showDeleteAction}
            />
          ))}
        </div>
      )}

      <ProjectDeleteConfirmDialog
        open={pendingDeleteProjectId !== null}
        loading={deletingProject}
        onClose={closeDeleteDialog}
        onConfirm={confirmDelete}
      />
    </>
  );
}
