import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Check, ChevronDown, Crown, Mail, Sparkles, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { DashboardPageHeader } from "../components/dashboard/DashboardPageHeader";
import { Button } from "../components/ui/Button";
import { Badge } from "../components/ui/Badge";
import { Card } from "../components/ui/Card";
import { AnimatedDetails } from "../components/ui/AnimatedCollapse";
import { useAnimatedPresence } from "../hooks/useAnimatedPresence";
import { useIsMobile } from "../hooks/useMediaQuery";
import { RedeemCodeModal } from "../components/subscription/RedeemCodeModal";
import { PaymentCheckoutModal } from "../components/subscription/PaymentCheckoutModal";
import { subscriptionApi, subscriptionQueryKeys } from "../lib/subscriptionApi";
import { paymentApi, paymentQueryKeys } from "../lib/paymentApi";
import {
  filterAvailableMetrics,
  formatUsd,
  formatYuan,
  getEntitlementMetricDefinitions,
  getLocalizedPlanDisplayName,
  getSubscriptionStatusLine,
  getYearlySavings,
} from "../lib/subscriptionEntitlements";
import { PRO_USD_PRICE_CENTS, usesUsdPricing } from "../config/usdPricing";
import type { QuotaResponse, SubscriptionCatalogTier } from "../types/subscription";
import { getUpgradePromptDefinition } from "../config/upgradeExperience";
import { trackUpgradeClick, trackUpgradeConversion, trackUpgradeExpose } from "../lib/upgradeAnalytics";
import { trackEvent } from "../lib/analytics";
import { SUPPORT_EMAIL, SUPPORT_MAILTO } from "../config/support";
import type { PaymentCycle } from "../types/payment";
import { parsePaymentCycleIntent } from "../lib/paymentCycleIntent";
import { AUTH_PLAN_INTENT_SOURCE } from "../lib/authFlow";
import { formatDailyResetLocalTime } from "../lib/dateUtils";
import { isAiMessageLifetimeQuotaExhausted } from "../hooks/useAiMessageQuota";

type UsageKey =
  | "ai_conversations"
  | "projects"
  | "material_decompositions"
  | "skill_creates";

/** Attribution source for the paid header button, which renews rather than upgrades. */
const RENEW_SOURCE = "billing_header_renew";

/** A card's own load failure: the card says so and retries only its request. */
function CardLoadError({
  message,
  retryLabel,
  onRetry,
  size,
  className = "",
}: {
  message: string;
  retryLabel: string;
  onRetry: () => void;
  size: "md" | "touch";
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[hsl(var(--error)/0.35)] bg-[hsl(var(--error)/0.08)] p-3 ${className}`}
    >
      <p className="text-sm text-[hsl(var(--error-text))]">{message}</p>
      <Button size={size} variant="secondary" className="shrink-0" onClick={onRetry}>
        {retryLabel}
      </Button>
    </div>
  );
}

export default function BillingPage() {
  const { t, i18n } = useTranslation(["dashboard", "settings", "common"]);
  const [searchParams] = useSearchParams();
  const trackedConversionSourceRef = useRef<string | null>(null);
  // Page-header and retry actions: the standard 40px button, 44px touch target on phones.
  const headerActionSize = useIsMobile() ? "touch" : "md";
  const billingUpgradePrompt = getUpgradePromptDefinition("billing_header_upgrade");
  const [paymentCycle] = useState<PaymentCycle>(() => {
    // A deep link is the clearest intent, followed by a choice made on pricing.
    // Ordinary billing entry starts with the lower-commitment monthly option.
    return parsePaymentCycleIntent(searchParams.get("cycle"))
      ?? parsePaymentCycleIntent(sessionStorage.getItem("payment_cycle_intent"))
      ?? "month";
  });
  useEffect(() => {
    sessionStorage.removeItem("payment_cycle_intent");
  }, []);
  const [isProPlanIntentHandled, setIsProPlanIntentHandled] = useState(() => searchParams.get("plan") !== "pro");
  const [showPaymentModal, setShowPaymentModal] = useState(false);
  const attributionSource = useMemo(() => {
    const rawSource = searchParams.get("source");
    if (!rawSource) {
      return undefined;
    }
    const trimmedSource = rawSource.trim();
    return trimmedSource.length > 0 ? trimmedSource : undefined;
  }, [searchParams]);
  const effectiveUpgradeSource = attributionSource ?? billingUpgradePrompt.source;

  useEffect(() => {
    if (!attributionSource || trackedConversionSourceRef.current === attributionSource) return;
    trackUpgradeConversion(attributionSource, "billing");
    trackedConversionSourceRef.current = attributionSource;
  }, [attributionSource]);

  useEffect(() => {
    trackEvent("billing_page_view", {
      attribution_source: attributionSource,
      effective_upgrade_source: effectiveUpgradeSource,
    });
  }, [attributionSource, effectiveUpgradeSource]);

  const {
    data: status,
    isLoading: isStatusLoading,
    isError: isStatusError,
    refetch: refetchStatus,
  } = useQuery({
    queryKey: subscriptionQueryKeys.status(),
    queryFn: () => subscriptionApi.getStatus(),
  });

  const {
    data: catalog,
    isLoading: isCatalogLoading,
    isFetching: isCatalogFetching,
    isError: isCatalogError,
    refetch: refetchCatalog,
  } = useQuery({
    queryKey: ["public-subscription-catalog"],
    queryFn: () => subscriptionApi.getCatalog(),
  });

  const {
    data: quota,
    isLoading: isQuotaLoading,
    isError: isQuotaError,
    refetch: refetchQuota,
  } = useQuery({
    queryKey: subscriptionQueryKeys.quota(),
    queryFn: () => subscriptionApi.getQuota(),
  });

  const {
    data: paymentOptions,
    isLoading: isPaymentOptionsLoading,
    isError: isPaymentOptionsError,
  } = useQuery({
    queryKey: paymentQueryKeys.options(),
    queryFn: paymentApi.getOptions,
    retry: false,
  });
  const isCheckoutEnabled = paymentOptions?.enabled === true;
  // A failed options request is unknown, not explicitly off; let checkout check again.
  const isCheckoutKnownOff = paymentOptions?.enabled === false;
  const showCheckoutButton = isCheckoutEnabled || isPaymentOptionsError;
  // Preserve activation behavior for existing ?plan=pro links; no manual code entry is advertised.
  const isProPlanIntentReady = !isProPlanIntentHandled && !isPaymentOptionsLoading;
  const isPaymentModalOpen = showPaymentModal || (isProPlanIntentReady && showCheckoutButton);
  const { isMounted: isPaymentModalMounted } = useAnimatedPresence(isPaymentModalOpen, 150);
  const isRedeemCodeModalOpen = isProPlanIntentReady && isCheckoutKnownOff;

  const usageItems = useMemo(
    (): { key: UsageKey; label: string }[] => [
      { key: "ai_conversations", label: t("dashboard:billing.metricAiConversations", "每日 AI 消息") },
      { key: "projects", label: t("dashboard:billing.metricProjects", "项目数") },
      { key: "material_decompositions", label: t("dashboard:billing.metricMaterialDecompositions", "素材拆解") },
      { key: "skill_creates", label: t("dashboard:billing.metricCustomSkills", "自定义技能") },
    ],
    [t]
  );

  const sortedPlans = useMemo(() => {
    return [...(catalog?.tiers ?? [])].sort((a, b) => a.price_monthly_cents - b.price_monthly_cents);
  }, [catalog?.tiers]);
  const proPlan = sortedPlans.find((plan) => plan.name === "pro");

  const metricDefinitions = useMemo(
    () => filterAvailableMetrics(getEntitlementMetricDefinitions(t, i18n.language), sortedPlans),
    [i18n.language, t, sortedPlans]
  );

  const availablePaymentMethods =
    paymentOptions?.enabled === true ? paymentOptions.payment_methods : [];
  const isCardAvailable = availablePaymentMethods.includes("card");
  const isAlipayAvailable = availablePaymentMethods.includes("alipay");
  const isUsdDefaultLocale = usesUsdPricing(i18n.language);
  // While paymentOptions is loading, default non-Chinese locales to USD so English/international
  // readers never see a ¥ CNY flash before switching to USD.
  const showUsdPricing = isPaymentOptionsLoading
    ? isUsdDefaultLocale
    : isCardAvailable && (isUsdDefaultLocale || !isAlipayAvailable);
  const activeLanguage = (i18n?.resolvedLanguage || i18n?.language || "").trim().toLowerCase();
  const localDailyResetTime = Boolean(activeLanguage) && !activeLanguage.startsWith("zh")
    ? formatDailyResetLocalTime(activeLanguage)
    : null;

  const getDisplayPrices = (plan: SubscriptionCatalogTier) =>
    showUsdPricing && plan.name === "pro"
      ? {
          monthly: plan.price_monthly_usd_cents && plan.price_monthly_usd_cents > 0
            ? plan.price_monthly_usd_cents
            : PRO_USD_PRICE_CENTS.month,
          yearly: plan.price_yearly_usd_cents && plan.price_yearly_usd_cents > 0
            ? plan.price_yearly_usd_cents
            : PRO_USD_PRICE_CENTS.year,
          format: formatUsd,
        }
      : { monthly: plan.price_monthly_cents, yearly: plan.price_yearly_cents, format: formatYuan };

  const formatPrice = (
    cents: number,
    cycle: "month" | "year",
    formatter: (c: number, lang: string | undefined) => string = formatYuan,
  ): string => {
    if (cents === 0) return t("dashboard:billing.free", "免费");
    const unit = cycle === "month" ? t("dashboard:billing.perMonth", "/月") : t("dashboard:billing.perYear", "/年");
    return `${formatter(cents, i18n.language)}${unit}`;
  };

  const formatPlanPrice = (plan: SubscriptionCatalogTier): string => {
    const prices = getDisplayPrices(plan);
    const monthly = formatPrice(prices.monthly, "month", prices.format);
    if (prices.monthly === 0 && prices.yearly === 0) return monthly;
    const yearly = formatPrice(prices.yearly, "year", prices.format);
    const savings = getYearlySavings(prices.monthly, prices.yearly);
    if (!savings) return `${monthly} · ${yearly}`;
    return t("dashboard:billing.priceWithYearlyOffer", "{{monthly}}，或 {{yearly}}（折合 {{equivalent}}/月，省 {{percent}}%）", {
      monthly,
      yearly,
      equivalent: prices.format(savings.monthlyEquivalent, i18n.language),
      percent: savings.percent,
    });
  };

  // A limit of 0 means the plan does not include the feature; "0/0" with an
  // empty bar reads like something broke.
  const isNotIncluded = (metric?: QuotaResponse[UsageKey]) => metric?.limit === 0;

  const formatUsage = (metric?: QuotaResponse[UsageKey]) => {
    if (!metric) return "-";
    if (metric.limit === -1) return t("settings:subscription.unlimited", "不限");
    if (isNotIncluded(metric)) return t("dashboard:billing.availableWithPro", "Pro 可用");
    return `${metric.used}/${metric.limit}`;
  };

  const usageProgress = (metric?: QuotaResponse[UsageKey]) => {
    if (!metric || metric.limit <= 0) return 0;
    return Math.min(100, Math.round((metric.used / metric.limit) * 100));
  };

  // Each card owns its loading and error state, so one failed request never
  // reads as "no plan", "no data" or a zero allowance in another card.
  const isUsageLoading = isStatusLoading || isQuotaLoading;
  const isCatalogPendingState = isCatalogLoading || (isCatalogFetching && sortedPlans.length === 0);
  const isStatusFailed = isStatusError && !status;
  const isCatalogFailed = isCatalogError && sortedPlans.length === 0;
  const isQuotaFailed = isQuotaError && !quota;
  const loadErrorText = t("common:error", "加载失败");
  const retryText = t("common:retry", "重试");
  // Until the status query resolves we do not know which tier the user is on;
  // never claim "renew" for someone who may be on the free plan.
  const isUpgradableTier = status?.tier === "free";
  const isPaidTier = Boolean(status?.tier) && !isUpgradableTier;
  // A paid author's checkout renews; keep it apart from upgrades in attribution. A paid author
  // who signs in through a Pro link is renewing too, not taking the sign-up upgrade path.
  const isAuthPlanIntent = attributionSource === AUTH_PLAN_INTENT_SOURCE;
  const checkoutSource = isPaidTier && (!attributionSource || isAuthPlanIntent) ? RENEW_SOURCE : effectiveUpgradeSource;
  // Sign-in or sign-up with a Pro intent opens a dialog by itself: record that landing once, for
  // a free account only, so the path can be compared with the header button. Other `?plan=pro`
  // links (renewal reminder, pricing while signed in) record no modal exposure.
  const trackedPlanIntentModalRef = useRef(false);
  const planIntentModal = isProPlanIntentReady ? (showCheckoutButton ? "payment" : isCheckoutKnownOff ? "redeem" : null) : null;
  useEffect(() => {
    if (!isAuthPlanIntent || !isUpgradableTier || !planIntentModal || trackedPlanIntentModalRef.current) return;
    trackedPlanIntentModalRef.current = true;
    trackUpgradeExpose(AUTH_PLAN_INTENT_SOURCE, "modal", { entry: "plan_intent", dialog: planIntentModal });
  }, [isAuthPlanIntent, isUpgradableTier, planIntentModal]);
  const statusLine = status ? getSubscriptionStatusLine(status, t) : null;
  // Checkout availability stays factual; the footer offers support contacts only.
  const subtitle = isUpgradableTier
    ? isCheckoutKnownOff
      ? t("dashboard:billing.subtitleRedeemOnly", "查看当前套餐和用量。在线支付暂不可用。")
      : t("dashboard:billing.subtitle", "查看当前套餐和用量，需要更多额度时可升级。")
    : isPaidTier
    ? isCheckoutKnownOff
      ? t("dashboard:billing.subtitlePaidRedeemOnly", "查看当前套餐和用量。在线支付暂不可用。")
      : t("dashboard:billing.subtitlePaid", "查看当前套餐和用量，到期前可按需续费 Pro。")
    : t("dashboard:billing.subtitleNeutral", "查看当前套餐和用量。");

  return (
    <div className="space-y-6">
      <DashboardPageHeader
        title={t("dashboard:billing.title", "订阅权益")}
        subtitle={subtitle}
        action={showCheckoutButton && (
          <Button
            size={headerActionSize}
            onClick={() => {
              trackUpgradeClick(
                checkoutSource,
                "direct",
                "checkout",
                "page"
              );
              setShowPaymentModal(true);
            }}
          >
            {isUpgradableTier
              ? t("dashboard:billing.ctaBuyPro", "开通 Pro")
              : isPaidTier
              ? t("dashboard:billing.ctaRenewPro", "续费 Pro")
              : t("dashboard:billing.ctaProNeutral", "开通或续费 Pro")}
          </Button>
        )}
      />

      {isCheckoutKnownOff && isUpgradableTier && (
        <p
          data-testid="billing-checkout-unavailable"
          className="rounded-xl border border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))] px-3 py-2 text-sm text-[hsl(var(--text-secondary))]"
        >
          {t("dashboard:billing.checkoutHelpNotice", "暂时不能在线付款，请稍后重试；如需帮助，可在页尾查看客服联系方式。")}
        </p>
      )}

      <Card variant="outlined" padding="lg">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="text-sm text-[hsl(var(--text-secondary))]">
              {t("dashboard:billing.currentPlan", "当前套餐")}
            </div>
            {isStatusLoading ? (
              <div className="mt-1 flex items-center gap-2" role="status" data-testid="billing-current-plan-loading">
                <span aria-hidden="true" className="inline-block h-6 w-16 animate-pulse rounded-full bg-[hsl(var(--bg-tertiary))]" />
                <span className="sr-only">{t("common:loading", "加载中…")}</span>
              </div>
            ) : isStatusFailed ? (
              <CardLoadError
                className="mt-2"
                message={loadErrorText}
                retryLabel={retryText}
                onRetry={() => void refetchStatus()}
                size={headerActionSize}
              />
            ) : (
              <div className="mt-1 flex items-center gap-2">
                <Badge variant={status?.tier === "pro" ? "purple" : "neutral"} size="md">
                  {status
                    ? getLocalizedPlanDisplayName(
                        {
                          display_name: status.display_name,
                          display_name_en: status.display_name_en,
                          tier: status.tier,
                        },
                        i18n.language
                      )
                    : t("dashboard:billing.unknownPlan", "未开通")}
                </Badge>
                {statusLine && (
                  <span className="text-xs text-[hsl(var(--text-secondary))]">
                    {statusLine}
                  </span>
                )}
              </div>
            )}
          </div>
        </div>
      </Card>

      <Card variant="outlined" padding="lg">
        <div className="flex items-center gap-2 mb-4">
          <Crown className="w-4 h-4 text-[hsl(var(--accent-primary))]" />
          <h2 className="text-base font-semibold text-[hsl(var(--text-primary))]">
            {t("dashboard:billing.compareTitle", "选一个适合你的方案")}
          </h2>
        </div>
        {isCatalogPendingState ? (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {Array.from({ length: 2 }).map((_, index) => (
              <div key={index} className="h-56 animate-pulse rounded-xl bg-[hsl(var(--bg-tertiary))]" />
            ))}
          </div>
        ) : isCatalogFailed ? (
          <CardLoadError
            message={loadErrorText}
            retryLabel={retryText}
            onRetry={() => void refetchCatalog()}
            size={headerActionSize}
          />
        ) : sortedPlans.length === 0 ? (
          <div className="text-sm text-[hsl(var(--text-secondary))] py-2">
            {t("common:noData", "暂无数据")}
          </div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 motion-content-reveal">
            {sortedPlans.map((plan) => {
              const isCurrent = status?.tier === plan.name;
              return (
                <div
                  key={plan.id}
                  className={`rounded-xl border p-4 ${
                    isCurrent
                      ? "border-[hsl(var(--accent-primary))] bg-[hsl(var(--accent-primary)/0.06)]"
                      : "border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))]"
                  }`}
                >
                  <div className="flex items-start justify-between gap-3 mb-3">
                    <div>
                      <h3 className="text-sm font-semibold text-[hsl(var(--text-primary))]">
                        {getLocalizedPlanDisplayName({ ...plan, tier: plan.name }, i18n.language)}
                      </h3>
                      <div className="text-xs text-[hsl(var(--text-secondary))] mt-0.5 tabular-nums">
                        {formatPlanPrice(plan)}
                      </div>
                    </div>
                    {isCurrent ? (
                      <Badge variant="info" className="shrink-0 whitespace-nowrap">
                        {t("dashboard:billing.current", "当前")}
                      </Badge>
                    ) : plan.recommended ? (
                      <Badge variant="purple" className="shrink-0 whitespace-nowrap">
                        {t("dashboard:billing.recommended", "推荐")}
                      </Badge>
                    ) : null}
                  </div>

                  <div className="space-y-2">
                    {metricDefinitions.map((metric) => {
                      // A limit of 0 means the plan does not include the feature
                      // (shown as 「不含」): a neutral cross, not a green check.
                      const included = metric.compareValue(plan) !== 0;
                      return (
                        <div
                          key={metric.key}
                          className="flex items-center justify-between text-sm gap-3"
                          data-testid={`billing-plan-metric-${metric.key}`}
                          data-included={included}
                        >
                          <div className="flex items-center gap-1.5 text-[hsl(var(--text-secondary))]">
                            {included ? (
                              <Check className="w-3.5 h-3.5 text-[hsl(var(--success-text))]" aria-hidden="true" />
                            ) : (
                              <X className="w-3.5 h-3.5 text-[hsl(var(--text-tertiary))]" aria-hidden="true" />
                            )}
                            <span>{metric.label}</span>
                          </div>
                          <span
                            className={`font-medium tabular-nums ${
                              included
                                ? "text-[hsl(var(--text-primary))]"
                                : "text-[hsl(var(--text-tertiary))]"
                            }`}
                          >
                            {metric.value(plan)}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <Card variant="outlined" padding="lg">
        <div className="flex items-center gap-2 mb-4">
          <Sparkles className="w-4 h-4 text-[hsl(var(--accent-primary))]" />
          <h2 className="text-base font-semibold text-[hsl(var(--text-primary))]">
            {t("dashboard:billing.usageTitle", "当前用量")}
          </h2>
        </div>
        {isUsageLoading ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {Array.from({ length: 4 }).map((_, index) => (
              <div key={index} className="h-20 animate-pulse rounded-xl bg-[hsl(var(--bg-tertiary))]" />
            ))}
          </div>
        ) : isQuotaFailed ? (
          <CardLoadError
            message={loadErrorText}
            retryLabel={retryText}
            onRetry={() => void refetchQuota()}
            size={headerActionSize}
          />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 motion-content-reveal">
            {usageItems.map((item) => {
              const metric = quota?.[item.key];
              const isAiLifetimeExhausted =
                item.key === "ai_conversations" && isAiMessageLifetimeQuotaExhausted(metric);
              const aiLifetimeLimit =
                item.key === "ai_conversations" &&
                typeof metric?.lifetime_limit === "number" &&
                metric.lifetime_limit > 0
                  ? metric.lifetime_limit
                  : null;
              const hasAiLifetimeCap = aiLifetimeLimit !== null;
              const lifetimeProgress =
                aiLifetimeLimit !== null && typeof metric?.lifetime_used === "number"
                  ? Math.min(100, Math.round((metric.lifetime_used / aiLifetimeLimit) * 100))
                  : 0;
              const progress = isAiLifetimeExhausted ? 100 : usageProgress(metric);
              const isLimited = Boolean(metric && metric.limit !== -1 && metric.limit > 0);
              // Same states as the header badge: used up is an error, close to it a warning.
              const isUsedUp = isAiLifetimeExhausted || (isLimited && Boolean(metric && metric.used >= metric.limit));
              const isWarning = isLimited && !isUsedUp && Math.max(progress, lifetimeProgress) >= 80;
              const usageTextClass = isUsedUp
                ? "text-[hsl(var(--error-text))]"
                : isWarning
                ? "text-[hsl(var(--warning-text))]"
                : "text-[hsl(var(--text-primary))]";
              const usageBarClass = isUsedUp
                ? "bg-[hsl(var(--error))]"
                : isWarning
                ? "bg-[hsl(var(--warning))]"
                : "bg-[hsl(var(--accent-primary))]";
              const notIncluded = isNotIncluded(metric);
              const usageDisplay =
                isAiLifetimeExhausted && hasAiLifetimeCap
                  ? `${metric?.lifetime_used ?? metric?.lifetime_limit}/${metric?.lifetime_limit}`
                  : formatUsage(metric);
              return (
                <div key={item.key} className="rounded-xl border border-[hsl(var(--border-color))] p-3">
                  <div className="flex items-center justify-between text-sm">
                    <span className="text-[hsl(var(--text-secondary))]">{item.label}</span>
                    <span
                      data-testid={`billing-usage-${item.key}`}
                      className={`font-semibold tabular-nums ${usageTextClass}`}
                    >
                      {usageDisplay}
                    </span>
                  </div>
                  {metric?.limit !== -1 && !notIncluded && (
                    <div className="mt-2 h-1.5 rounded-full bg-[hsl(var(--bg-tertiary))] overflow-hidden">
                      <div
                        data-testid={`billing-usage-bar-${item.key}`}
                        className={`h-full w-full motion-progress-fill ${usageBarClass}`}
                        style={{ transform: `scaleX(${Math.max(0, Math.min(100, progress)) / 100})` }}
                      />
                    </div>
                  )}
                  {item.key === "ai_conversations" && metric && (
                    <p className="mt-2 text-xs text-[hsl(var(--text-secondary))]">
                      {isUpgradableTier && isAiLifetimeExhausted && hasAiLifetimeCap
                        ? t(
                            "dashboard:billing.freeLifetimeExhaustedHint",
                            "免费账号的 {{lifetimeLimit}} 条 AI 写作体验已全部用完（当前 {{lifetimeUsed}}/{{lifetimeLimit}} 条）。开通 Pro 即可不限条数继续写作。",
                            {
                              lifetimeUsed: metric.lifetime_used ?? metric.lifetime_limit,
                              lifetimeLimit: metric.lifetime_limit,
                            }
                          )
                        : isUpgradableTier && hasAiLifetimeCap
                        ? localDailyResetTime
                          ? t(
                              "dashboard:billing.freeDailyAndLifetimeLimitHintLocal",
                              "Free accounts include up to {{limit}} AI messages per day and {{lifetimeLimit}} total ({{lifetimeUsed}}/{{lifetimeLimit}} used). Daily allowance resets at {{localTime}} local time (00:00 UTC+8).",
                              {
                                limit: metric.limit,
                                lifetimeUsed: metric.lifetime_used ?? 0,
                                lifetimeLimit: metric.lifetime_limit,
                                localTime: localDailyResetTime,
                              }
                            )
                          : t(
                              "dashboard:billing.freeDailyAndLifetimeLimitHint",
                              "免费账号每日最多 {{limit}} 条、共 {{lifetimeLimit}} 条免费 AI 消息（已用 {{lifetimeUsed}}/{{lifetimeLimit}} 条），每日额度于北京时间次日 00:00 恢复。",
                              {
                                limit: metric.limit,
                                lifetimeUsed: metric.lifetime_used ?? 0,
                                lifetimeLimit: metric.lifetime_limit,
                              }
                            )
                        : isUpgradableTier
                        ? localDailyResetTime
                          ? t(
                              "dashboard:billing.freeDailyMessageLimitHintLocal",
                              "Free users can send up to {{limit}} AI messages per day. Resets daily at {{localTime}} local time (00:00 UTC+8).",
                              { limit: metric.limit, localTime: localDailyResetTime }
                            )
                          : t(
                              "dashboard:billing.freeDailyMessageLimitHint",
                              "免费用户每日最多 {{limit}} 条 AI 消息，北京时间次日 00:00 恢复。",
                              { limit: metric.limit }
                            )
                        : metric.limit === -1
                        ? t("dashboard:billing.proNoDailyLimit", "Pro 每天的 AI 消息不限条数。")
                        : localDailyResetTime
                        ? t(
                            "dashboard:billing.dailyQuotaResetHintLocal",
                            "Daily AI messages reset at {{localTime}} local time (00:00 UTC+8).",
                            { localTime: localDailyResetTime }
                          )
                        : t("dashboard:billing.dailyQuotaResetHint", "每天的 AI 消息在北京时间 00:00 恢复。")}
                    </p>
                  )}
                  {item.key === "material_decompositions" && !notIncluded && (
                    <p className="mt-2 text-xs text-[hsl(var(--text-secondary))]">
                      {t("dashboard:billing.monthlyQuotaResetHint", "每月额度于北京时间每月 1 日 00:00 重置。")}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <AnimatedDetails
        data-testid="billing-help"
        className="group border-t border-[hsl(var(--border-color))]"
        summaryClassName="flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 py-3 text-sm text-[hsl(var(--text-secondary))] rounded focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[hsl(var(--accent-primary))] [&::-webkit-details-marker]:hidden"
        summary={(isHelpOpen) => (
          <>
            {t("dashboard:billing.helpAndSupport", "帮助与支持")}
            <ChevronDown
              size={15}
              aria-hidden="true"
              className="motion-chevron group-open:rotate-180"
              style={!isHelpOpen ? { transform: "rotate(0deg)" } : undefined}
            />
          </>
        )}
      >
        <div className="space-y-3 pb-3">
          <p
            className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-[hsl(var(--text-secondary))]"
            data-testid="billing-support-email"
          >
            <Mail size={16} className="shrink-0" aria-hidden="true" />
            <span>{t("dashboard:billing.supportHint", "订阅、扣费或退款有疑问？请联系客服：")}</span>
            <a
              href={SUPPORT_MAILTO}
              className="text-[hsl(var(--accent-primary))] underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] rounded"
            >
              {SUPPORT_EMAIL}
            </a>
          </p>
        </div>
      </AnimatedDetails>

      <RedeemCodeModal
        isOpen={isRedeemCodeModalOpen}
        onClose={() => {
          setIsProPlanIntentHandled(true);
        }}
        source={effectiveUpgradeSource}
      />
      {isPaymentModalMounted && (
        <PaymentCheckoutModal
          isOpen={isPaymentModalOpen}
          onClose={() => {
            setShowPaymentModal(false);
            setIsProPlanIntentHandled(true);
          }}
          initialCycle={paymentCycle}
          monthlyPriceCents={proPlan?.price_monthly_cents}
          yearlyPriceCents={proPlan?.price_yearly_cents}
          monthlyUsdPriceCents={proPlan?.price_monthly_usd_cents}
          yearlyUsdPriceCents={proPlan?.price_yearly_usd_cents}
          upgradeSource={checkoutSource}
          isRenewal={isPaidTier}
          redeemEntry="on-page"
        />
      )}
    </div>
  );
}
