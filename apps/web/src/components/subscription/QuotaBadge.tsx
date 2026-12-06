import { useEffect } from "react";
import { CalendarClock } from "lucide-react";
import { aiQuotaPeriodKey, isAiMessageLifetimeQuotaExhausted } from "../../hooks/useAiMessageQuota";
import { useMobileLayout } from "../../contexts/MobileLayoutContext";
import { useIsMobile } from "../../hooks/useMediaQuery";
import { useOnlineCheckoutKnownOff } from "../../hooks/useOnlineCheckoutKnownOff";
import { usePaidPlanWhenOpen } from "../../hooks/usePaidPlanWhenOpen";
import { useUpgradeExposure } from "../../hooks/useUpgradeExposure";
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { subscriptionApi, subscriptionQueryKeys } from '../../lib/subscriptionApi';
import { formatBeijingMonthDay, isDifferentBeijingDay, msUntilNextBeijingMidnightReset } from "../../lib/dateUtils";
import { useTranslation } from 'react-i18next';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { buildUpgradeUrl, getUpgradePromptDefinition } from "../../config/upgradeExperience";
import { trackUpgradeClick } from "../../lib/upgradeAnalytics";
import {
  buildStagedUpgradeSource,
  resolveUpgradeTriggerStage,
} from "../../lib/upgradeTriggerStrategy";

const EDITOR_RENEWAL_SOURCE = "renewal_reminder_editor";
const QUOTA_VISIBILITY_STALE_MS = 15 * 60 * 1000;

interface QuotaBadgeProps {
  /**
   * Narrow headers (the chat panel) show only "{used}/{limit}" and an icon-only
   * upgrade button; the full wording moves into title / aria-label.
   * Other surfaces keep the default full label.
   * @default false
   */
  compact?: boolean;
}

export function QuotaBadge({ compact = false }: QuotaBadgeProps = {}) {
  const { t } = useTranslation('settings');
  const queryClient = useQueryClient();
  const settingsUpgradePrompt = getUpgradePromptDefinition("settings_subscription_upgrade");
  const { data: quota } = useQuery({
    queryKey: subscriptionQueryKeys.quota(),
    queryFn: () => subscriptionApi.getQuota(),
  });

  // Invalidate quota once at the next Beijing midnight (00:00:05 UTC+8) so daily
  // resets reflect automatically without 60s idle polling.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const scheduleNextReset = () => {
      const delayMs = msUntilNextBeijingMidnightReset(Date.now());
      timer = setTimeout(() => {
        timer = null;
        void queryClient.invalidateQueries({ queryKey: subscriptionQueryKeys.quota() });
        scheduleNextReset();
      }, delayMs);
    };
    scheduleNextReset();
    return () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };
  }, [queryClient]);

  // Refetch on tab return only when cached quota is older than 15 minutes.
  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState !== "visible") return;
      const queryKey = subscriptionQueryKeys.quota();
      const state = queryClient.getQueryState(queryKey);
      const updatedAt = state?.dataUpdatedAt ?? 0;
      const nowMs = Date.now();
      if (
        updatedAt > 0 &&
        (nowMs - updatedAt >= QUOTA_VISIBILITY_STALE_MS || isDifferentBeijingDay(updatedAt, nowMs))
      ) {
        void queryClient.invalidateQueries({ queryKey });
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [queryClient]);
  // In the compact workbench chat header, check subscription status to surface
  // subtle Pro expiry countdown (<= 7 days) or recent post-expiry renew cue.
  const { data: subscriptionStatus } = useQuery({
    queryKey: subscriptionQueryKeys.status(),
    queryFn: () => subscriptionApi.getStatus(),
    enabled: compact && Boolean(quota),
    staleTime: 60_000,
    retry: false,
  });

  const used = quota?.ai_conversations.used ?? 0;
  const limit = quota?.ai_conversations.limit ?? -1;
  const lifetimeUsed = quota?.ai_conversations.lifetime_used ?? null;
  const lifetimeLimit = quota?.ai_conversations.lifetime_limit ?? null;
  const hasLifetimeCap = typeof lifetimeLimit === "number" && lifetimeLimit > 0;
  const lifetimeExhausted = isAiMessageLifetimeQuotaExhausted(quota?.ai_conversations);
  const isUnlimited = limit === -1;
  const isExpiringPro = compact && Boolean(
    subscriptionStatus
    && subscriptionStatus.tier !== "free"
    && subscriptionStatus.status === "active"
    && subscriptionStatus.days_remaining != null
    && subscriptionStatus.days_remaining <= 7,
  );
  const isRecentlyExpiredPro = compact && Boolean(
    subscriptionStatus
    && subscriptionStatus.tier === "free"
    && subscriptionStatus.last_expired_plan
    && subscriptionStatus.expired_at,
  );
  const showEditorRenewalPill = isExpiringPro || isRecentlyExpiredPro;
  const checkoutOff = useOnlineCheckoutKnownOff(showEditorRenewalPill);
  const dailyStage = resolveUpgradeTriggerStage({ used, limit });
  const lifetimeStage =
    hasLifetimeCap && typeof lifetimeUsed === "number"
      ? resolveUpgradeTriggerStage({ used: lifetimeUsed, limit: lifetimeLimit })
      : "normal";
  const stage = !quota || isUnlimited
    ? "normal"
    : lifetimeExhausted
      ? "blocked"
      : dailyStage === "blocked"
        ? "blocked"
        : lifetimeStage === "reminder_80"
          ? "reminder_80"
          : dailyStage;
  const stagedSource = buildStagedUpgradeSource(settingsUpgradePrompt.source, stage);

  const { isMobile, activePanel } = useMobileLayout();
  const isNarrowViewport = useIsMobile();
  const { isPaid, resolved } = usePaidPlanWhenOpen(Boolean(quota) && stage !== "normal" && !isUnlimited && !showEditorRenewalPill);
  const canUpgrade = resolved && !isPaid;
  const exposureRef = useUpgradeExposure({
    enabled: showEditorRenewalPill
      ? Boolean(quota) && (!isMobile || activePanel === "chat")
      : Boolean(quota) && stage !== "normal" && !isUnlimited && canUpgrade && (!compact || !isMobile || activePanel === "chat"),
    source: showEditorRenewalPill ? EDITOR_RENEWAL_SOURCE : stagedSource,
    surface: "badge",
    placement: compact ? "chat-header" : "page-header",
    period: showEditorRenewalPill
      ? (isExpiringPro
          ? subscriptionStatus?.current_period_end ?? "expiring"
          : subscriptionStatus?.expired_at ?? "expired")
      : (lifetimeExhausted ? "lifetime" : aiQuotaPeriodKey(quota?.ai_conversations.reset_at)),
  });

  if (!quota) return null;

  if (showEditorRenewalPill) {
    const daysLeft = isExpiringPro ? Math.max(0, subscriptionStatus?.days_remaining ?? 0) : null;
    const expiredDate = isRecentlyExpiredPro && subscriptionStatus?.expired_at
      ? formatBeijingMonthDay(subscriptionStatus.expired_at)
      : "";
    const compactLabel = isRecentlyExpiredPro
      ? t('subscription.proExpiredCompact', 'Pro 已到期')
      : daysLeft === 0
        ? t('subscription.proExpiringTodayCompact', '今日到期')
        : t('subscription.proDaysLeftCompact', 'Pro 剩 {{days}} 天', { days: daysLeft });
    const fullLabel = isRecentlyExpiredPro
      ? t('subscription.proExpiredTitle', 'Pro 已于 {{date}} 到期 · 续费 Pro', { date: expiredDate })
      : daysLeft === 0
        ? t('subscription.proExpiringTodayTitle', 'Pro 今日到期 · 续费 Pro')
        : t('subscription.proDaysLeftTitle', 'Pro 剩余 {{days}} 天 · 续费 Pro', { days: daysLeft });
    const renewBasePath = checkoutOff ? "/dashboard/billing" : "/dashboard/billing?plan=pro";
    const renewHref = buildUpgradeUrl(renewBasePath, EDITOR_RENEWAL_SOURCE);
    const pillVariant: 'warning' | 'error' = isRecentlyExpiredPro && lifetimeExhausted ? 'error' : 'warning';

    return (
      <div ref={exposureRef} className="flex items-center text-xs shrink-0 gap-1">
        <a
          href={renewHref}
          data-testid="quota-badge-compact"
          onClick={() => {
            trackUpgradeClick(EDITOR_RENEWAL_SOURCE, "primary", "billing", "badge");
            try {
              sessionStorage.setItem("payment_cycle_intent", "month");
            } catch {
              // Without storage the checkout keeps its usual default.
            }
          }}
          title={fullLabel}
          aria-label={fullLabel}
          className="inline-flex min-h-11 min-w-11 md:min-h-0 md:min-w-0 items-center justify-center rounded-full transition-opacity hover:opacity-85 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))] focus-visible:ring-offset-1 focus-visible:ring-offset-[hsl(var(--bg-rail))]"
        >
          <span aria-hidden="true" className="inline-flex">
            <Badge
              variant={pillVariant}
              className="whitespace-nowrap tabular-nums"
              icon={<CalendarClock className="w-3 h-3" aria-hidden="true" />}
            >
              {compactLabel}
            </Badge>
          </span>
        </a>
      </div>
    );
  }

  const getVariant = (): 'neutral' | 'warning' | 'error' | 'info' => {
    if (stage === 'blocked') return 'error';
    if (stage === 'reminder_80') return 'warning';
    if (stage === 'reminder_50') return 'info';
    return 'neutral';
  };

  const shouldShowUpgradeAction = stage !== "normal" && !isUnlimited && canUpgrade;
  const usageLabel = isUnlimited
    ? t('subscription.aiUsageUnlimited', 'AI 消息不限条数')
    : lifetimeExhausted && hasLifetimeCap
      ? t('subscription.aiUsageLifetimeExhausted', '免费 AI 消息已用完 {{used}}/{{limit}} 条', {
          used: lifetimeUsed ?? lifetimeLimit,
          limit: lifetimeLimit,
        })
      : hasLifetimeCap && typeof lifetimeUsed === "number"
        ? t('subscription.aiUsageCountWithLifetime', '今日 AI 消息 {{used}}/{{limit}} 条 · 共 {{lifetimeUsed}}/{{lifetimeLimit}} 条', {
            used,
            limit,
            lifetimeUsed,
            lifetimeLimit,
          })
        : t('subscription.aiUsageCount', '今日 AI 消息 {{used}}/{{limit}} 条', { used, limit });
  const compactUsageLabel = isUnlimited
    ? "∞"
    : lifetimeExhausted && hasLifetimeCap
      ? `${lifetimeUsed ?? lifetimeLimit}/${lifetimeLimit}`
      : `${used}/${limit}`;
  const upgradeLabel = stage === "blocked"
    ? t("subscription.upgradeNow", "开通 Pro")
    : t("subscription.upgradeSuggestion", "开通 Pro，AI 消息不限条数");

  const handleUpgradeClick = () => {
    if (!stagedSource) return;

    trackUpgradeClick(stagedSource, "primary", "billing", "badge");
    window.location.assign(
      buildUpgradeUrl(settingsUpgradePrompt.billingPath, stagedSource)
    );
  };

  const badge = (
    <Badge
      variant={getVariant()}
      className={
        compact
          ? "whitespace-nowrap tabular-nums"
          : "whitespace-nowrap tabular-nums gap-1.5 rounded-xl border border-transparent px-3 py-1.5 text-xs leading-5 font-medium"
      }
      icon={
        <svg className={compact ? "w-3 h-3" : "w-3.5 h-3.5"} fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
        </svg>
      }
    >
      {compact ? compactUsageLabel : usageLabel}
    </Badge>
  );

  return (
    <div ref={exposureRef} className={`flex items-center text-xs ${compact ? "shrink-0 gap-1" : "min-w-0 max-w-full flex-wrap gap-2"}`}>
      {compact ? (
        // Not a live region: the counter rarely changes, and role="status"
        // would compete with the page's real status announcements. Screen readers
        // get the full wording; the bare digits are visual only. When an upgrade
        // is offered, the compact pill itself is the control so the narrow chat
        // header never carries an unlabeled extra icon.
        shouldShowUpgradeAction ? (
          <button
            type="button"
            data-testid="quota-badge-compact"
            onClick={handleUpgradeClick}
            title={`${usageLabel} · ${upgradeLabel}`}
            aria-label={upgradeLabel}
            className="inline-flex min-h-11 min-w-11 md:min-h-0 md:min-w-0 items-center justify-center rounded-full transition-opacity hover:opacity-85 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))] focus-visible:ring-offset-1 focus-visible:ring-offset-[hsl(var(--bg-rail))]"
          >
            <span className="sr-only">{usageLabel}</span>
            <span aria-hidden="true" className="inline-flex">{badge}</span>
          </button>
        ) : (
          <span
            data-testid="quota-badge-compact"
            title={usageLabel}
            className="inline-flex"
          >
            <span className="sr-only">{usageLabel}</span>
            <span aria-hidden="true" className="inline-flex">{badge}</span>
          </span>
        )
      ) : badge}
      {shouldShowUpgradeAction && !compact && (
        <Button
          type="button"
          variant="primary"
          size={isNarrowViewport ? "touch" : "sm"}
          onClick={handleUpgradeClick}
          title={upgradeLabel}
          aria-label={upgradeLabel}
          className="shrink-0 whitespace-nowrap"
        >
          {t('subscription.upgradeNow', '开通 Pro')}
        </Button>
      )}
    </div>
  );
}
