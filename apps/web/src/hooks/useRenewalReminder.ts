import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { trackEvent } from "../lib/analytics";
import { subscriptionApi, subscriptionQueryKeys } from "../lib/subscriptionApi";
import type { SubscriptionStatusResponse } from "../types/subscription";

export type RenewalReminderStage = "week" | "final" | "expired";

export interface RenewalReminder {
  stage: RenewalReminderStage;
  periodEnd: string;
  daysRemaining: number | null;
  dismiss: () => void;
}

type ResolvedReminder = {
  stage: RenewalReminderStage;
  periodEnd: string;
  daysRemaining: number | null;
};

/** Paid plans are one-time purchases, so an active plan nearing its end — or one that recently expired — needs a nudge to renew. */
function resolveRenewalReminder(
  status:
    | Pick<
        SubscriptionStatusResponse,
        "tier" | "status" | "current_period_end" | "days_remaining" | "last_expired_plan" | "expired_at"
      >
    | null
    | undefined,
): ResolvedReminder | null {
  if (!status) return null;
  if (status.tier !== "free" && status.status === "active") {
    if (!status.current_period_end || status.days_remaining == null) return null;
    if (status.days_remaining <= 1) {
      return { stage: "final", periodEnd: status.current_period_end, daysRemaining: status.days_remaining };
    }
    if (status.days_remaining <= 7) {
      return { stage: "week", periodEnd: status.current_period_end, daysRemaining: status.days_remaining };
    }
    return null;
  }
  if (status.tier === "free" && status.last_expired_plan && status.expired_at) {
    return { stage: "expired", periodEnd: status.expired_at, daysRemaining: null };
  }
  return null;
}

function dismissalKey(accountId: string, periodEnd: string, stage: RenewalReminderStage): string {
  // Keyed by period end (or expired_at): a renewal moves it, so the next expiry is reminded afresh.
  return `zenstory:renewal-reminder-dismissed:${encodeURIComponent(accountId)}:${periodEnd}:${stage}`;
}

export function useRenewalReminder(accountId: string): RenewalReminder | null {
  const [dismissedInSession, setDismissedInSession] = useState<string | null>(null);
  const query = useQuery({
    queryKey: subscriptionQueryKeys.status(),
    queryFn: () => subscriptionApi.getStatus(),
    retry: false,
    staleTime: 60_000,
    // A renewal elsewhere must clear the reminder when the author returns home.
    refetchOnMount: "always",
  });

  const resolved = resolveRenewalReminder(query.data);
  if (!resolved) return null;

  const { stage, periodEnd, daysRemaining } = resolved;
  const key = dismissalKey(accountId, periodEnd, stage);
  let dismissedPersistently = false;
  try {
    dismissedPersistently = localStorage.getItem(key) === "1";
  } catch {
    // Storage can be unavailable; the in-memory dismissal below still works.
  }
  if (dismissedPersistently || dismissedInSession === key) return null;

  return {
    stage,
    periodEnd,
    daysRemaining,
    dismiss: () => {
      setDismissedInSession(key);
      try {
        localStorage.setItem(key, "1");
      } catch {
        // Do not claim persistence when the browser rejects storage.
      }
      trackEvent("renewal_reminder_dismissed", { stage, days_remaining: daysRemaining });
    },
  };
}
