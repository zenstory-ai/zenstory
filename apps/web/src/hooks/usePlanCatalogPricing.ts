import { useEffect, useMemo, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { subscriptionApi } from "../lib/subscriptionApi";
import { paymentApi, paymentQueryKeys } from "../lib/paymentApi";
import {
  filterAvailableMetrics,
  formatUsd,
  formatYuan,
  getEntitlementMetricDefinitions,
} from "../lib/subscriptionEntitlements";
import { PRO_USD_PRICE_CENTS, usesUsdPricing } from "../config/usdPricing";
import { trackUpgradeConversion } from "../lib/upgradeAnalytics";
import type { SubscriptionCatalogTier } from "../types/subscription";

export function useAttributionSource(
  searchParams: URLSearchParams,
  channel: "billing" | "pricing",
): string | undefined {
  const trackedRef = useRef<string | null>(null);
  const attributionSource = useMemo(() => {
    const trimmed = searchParams.get("source")?.trim();
    return trimmed ? trimmed : undefined;
  }, [searchParams]);

  useEffect(() => {
    if (!attributionSource || trackedRef.current === attributionSource) return;
    trackUpgradeConversion(attributionSource, channel);
    trackedRef.current = attributionSource;
  }, [attributionSource, channel]);

  return attributionSource;
}

export function usePlanCatalogPricing(
  t: TFunction,
  language: string | undefined,
  options?: { staleTime?: number },
) {
  const catalogQuery = useQuery({
    queryKey: ["public-subscription-catalog"],
    queryFn: () => subscriptionApi.getCatalog(),
    ...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
  });

  const paymentOptionsQuery = useQuery({
    queryKey: paymentQueryKeys.options(),
    queryFn: () => paymentApi.getOptions(),
    ...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
    retry: false,
  });

  const sortedPlans = useMemo(
    () => [...(catalogQuery.data?.tiers ?? [])].sort((a, b) => a.price_monthly_cents - b.price_monthly_cents),
    [catalogQuery.data?.tiers],
  );
  const proPlan = sortedPlans.find((plan) => plan.name === "pro");

  const metricDefinitions = useMemo(
    () => filterAvailableMetrics(getEntitlementMetricDefinitions(t, language), sortedPlans),
    [language, t, sortedPlans],
  );

  const availablePaymentMethods =
    paymentOptionsQuery.data?.enabled === true ? paymentOptionsQuery.data.payment_methods : [];
  const isCardAvailable = availablePaymentMethods.includes("card");
  const isAlipayAvailable = availablePaymentMethods.includes("alipay");
  const isUsdDefaultLocale = usesUsdPricing(language);
  // While paymentOptions is loading, default non-Chinese locales to USD so English/international
  // readers never see a ¥ CNY flash before switching to USD.
  const showUsdPricing = paymentOptionsQuery.isLoading
    ? isUsdDefaultLocale
    : isCardAvailable && (isUsdDefaultLocale || !isAlipayAvailable);

  const getDisplayPrices = (plan: SubscriptionCatalogTier) =>
    showUsdPricing && plan.name === "pro"
      ? {
          monthly:
            plan.price_monthly_usd_cents && plan.price_monthly_usd_cents > 0
              ? plan.price_monthly_usd_cents
              : PRO_USD_PRICE_CENTS.month,
          yearly:
            plan.price_yearly_usd_cents && plan.price_yearly_usd_cents > 0
              ? plan.price_yearly_usd_cents
              : PRO_USD_PRICE_CENTS.year,
          format: formatUsd,
        }
      : { monthly: plan.price_monthly_cents, yearly: plan.price_yearly_cents, format: formatYuan };

  const formatCyclePrice = (
    cents: number,
    cycle: "month" | "year",
    formatter: (c: number, lang: string | undefined) => string = formatYuan,
  ): string => {
    if (cents === 0) return t("dashboard:billing.free", "免费");
    const unit =
      cycle === "month"
        ? t("dashboard:billing.perMonth", "/月")
        : t("dashboard:billing.perYear", "/年");
    return `${formatter(cents, language)}${unit}`;
  };

  return {
    catalogQuery,
    paymentOptionsQuery,
    sortedPlans,
    proPlan,
    metricDefinitions,
    showUsdPricing,
    getDisplayPrices,
    formatCyclePrice,
  };
}
