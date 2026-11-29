import { aiQuotaPeriodKey, isAiMessageLifetimeQuotaExhausted } from "../../hooks/useAiMessageQuota";
import { useMobileLayout } from "../../contexts/MobileLayoutContext";
import { useIsMobile } from "../../hooks/useMediaQuery";
import { usePaidPlanWhenOpen } from "../../hooks/usePaidPlanWhenOpen";
import { useUpgradeExposure } from "../../hooks/useUpgradeExposure";
import { useQuery } from '@tanstack/react-query';
import { subscriptionApi, subscriptionQueryKeys } from '../../lib/subscriptionApi';
import { useTranslation } from 'react-i18next';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { buildUpgradeUrl, getUpgradePromptDefinition } from "../../config/upgradeExperience";
import { trackUpgradeClick } from "../../lib/upgradeAnalytics";
import {
  buildStagedUpgradeSource,
  resolveUpgradeTriggerStage,
} from "../../lib/upgradeTriggerStrategy";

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
  const settingsUpgradePrompt = getUpgradePromptDefinition("settings_subscription_upgrade");
  const { data: quota } = useQuery({
    queryKey: subscriptionQueryKeys.quota(),
    queryFn: () => subscriptionApi.getQuota(),
    refetchInterval: 60000,
  });

  const used = quota?.ai_conversations.used ?? 0;
  const limit = quota?.ai_conversations.limit ?? -1;
  const lifetimeUsed = quota?.ai_conversations.lifetime_used ?? null;
  const lifetimeLimit = quota?.ai_conversations.lifetime_limit ?? null;
  const hasLifetimeCap = typeof lifetimeLimit === "number" && lifetimeLimit > 0;
  const lifetimeExhausted = isAiMessageLifetimeQuotaExhausted(quota?.ai_conversations);
  const isUnlimited = limit === -1;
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
  const { isPaid, resolved } = usePaidPlanWhenOpen(Boolean(quota) && stage !== "normal" && !isUnlimited);
  const canUpgrade = resolved && !isPaid;
  const exposureRef = useUpgradeExposure({
    enabled: Boolean(quota) && stage !== "normal" && !isUnlimited && canUpgrade && (!compact || !isMobile || activePanel === "chat"),
    source: stagedSource, surface: "badge",
    placement: compact ? "chat-header" : "page-header",
    period: lifetimeExhausted ? "lifetime" : aiQuotaPeriodKey(quota?.ai_conversations.reset_at),
  });

  if (!quota) return null;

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
