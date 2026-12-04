import { useState } from "react";
import { ApiError } from "../lib/apiClient";
import { handleApiError } from "../lib/errorHandler";
import { toast } from "../lib/toast";
import { parseUTCDate } from "../lib/dateUtils";
import type { Project, ProjectType } from "../types";

export function filterAndSortProjects(
  projects: Project[],
  searchQuery: string,
  filterType: ProjectType | "all" = "all",
): Project[] {
  const q = searchQuery.toLowerCase();
  return projects
    .filter((p) => {
      const matchesSearch =
        p.name.toLowerCase().includes(q) ||
        Boolean(p.description?.toLowerCase().includes(q));
      const matchesType = filterType === "all" || p.project_type === filterType;
      return matchesSearch && matchesType;
    })
    .sort((a, b) => {
      const tb = parseUTCDate(b.updated_at ?? "").getTime() || 0;
      const ta = parseUTCDate(a.updated_at ?? "").getTime() || 0;
      return tb - ta;
    });
}

export function useProjectDeleteDialog(
  deleteProject: (projectId: string) => Promise<void>,
  options?: {
    onDeleted?: (projectId: string) => void;
    onError?: (error: unknown) => boolean | void;
  },
) {
  const [pendingDeleteProjectId, setPendingDeleteProjectId] = useState<string | null>(null);
  const [deletingProject, setDeletingProject] = useState(false);

  const confirmDelete = async () => {
    if (!pendingDeleteProjectId || deletingProject) return;
    const projectId = pendingDeleteProjectId;
    setDeletingProject(true);
    try {
      await deleteProject(projectId);
      setPendingDeleteProjectId(null);
      options?.onDeleted?.(projectId);
    } catch (error) {
      setPendingDeleteProjectId(null);
      if (error instanceof ApiError && error.status === 401) return;
      if (options?.onError?.(error) !== true) {
        toast.error(handleApiError(error));
      }
    } finally {
      setDeletingProject(false);
    }
  };

  return {
    pendingDeleteProjectId,
    setPendingDeleteProjectId,
    deletingProject,
    closeDeleteDialog: () => {
      if (!deletingProject) setPendingDeleteProjectId(null);
    },
    confirmDelete,
  };
}
