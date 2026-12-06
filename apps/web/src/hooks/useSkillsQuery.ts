import { useContext, useMemo, useState } from "react";
import { QueryClient, QueryClientContext, useQuery } from "@tanstack/react-query";
import { skillsApi } from "../lib/api";
import type { Skill } from "../types";

export const SKILLS_LIST_STALE_TIME_MS = 5 * 60 * 1000;

export const skillsQueryKeys = {
  all: () => ["skills"] as const,
  list: (summary: boolean) => ["skills", "list", { summary }] as const,
  detail: (skillId: string) => ["skills", "detail", skillId] as const,
};

function useResolvedQueryClient(): QueryClient {
  const contextClient = useContext(QueryClientContext);
  const [fallbackClient] = useState<QueryClient | null>(() =>
    contextClient
      ? null
      : new QueryClient({
          defaultOptions: {
            queries: {
              retry: false,
              refetchOnWindowFocus: false,
            },
          },
        }),
  );
  return contextClient ?? fallbackClient!;
}

/**
 * Shared React Query cache for active skills summary (`include_instructions=false`).
 *
 * Used by both `SkillsPane` and `useSlashSkillMenu` so the workbench only fetches
 * the lightweight skill metadata list once per user session (and automatically
 * clears across account switches via `AuthIdentityQueryBoundary`).
 */
export function useActiveSkillsSummaryQuery(options?: { enabled?: boolean }) {
  const queryClient = useResolvedQueryClient();
  const enabled = options?.enabled ?? true;

  const query = useQuery(
    {
      queryKey: skillsQueryKeys.list(true),
      queryFn: () => skillsApi.list({ includeInstructions: false }),
      enabled,
      staleTime: SKILLS_LIST_STALE_TIME_MS,
      retry: false,
    },
    queryClient,
  );

  const activeSkills = useMemo<Skill[]>(
    () => (query.data?.skills ?? []).filter((skill) => skill.is_active),
    [query.data],
  );

  return {
    ...query,
    queryClient,
    activeSkills,
  };
}

/**
 * On-demand single-skill detail (`GET /api/v1/skills/{id}`) cached in React Query
 * when a user opens a skill detail/edit view whose summary omitted `instructions`.
 */
export function useSkillDetailQuery(options: { skillId: string | null; enabled: boolean }) {
  const queryClient = useResolvedQueryClient();
  const { skillId, enabled } = options;

  return useQuery(
    {
      queryKey: skillsQueryKeys.detail(skillId ?? ""),
      queryFn: async () => {
        if (!skillId) return null;
        if (typeof skillsApi.get === "function") {
          return skillsApi.get(skillId);
        }
        const res = await skillsApi.list({ includeInstructions: true });
        return res.skills?.find((item) => item.id === skillId) ?? null;
      },
      enabled: enabled && Boolean(skillId),
      staleTime: SKILLS_LIST_STALE_TIME_MS,
      retry: false,
    },
    queryClient,
  );
}
