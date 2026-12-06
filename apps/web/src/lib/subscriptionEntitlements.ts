import type {
  SubscriptionCatalogEntitlements,
  SubscriptionCatalogTier,
  SubscriptionStatusResponse,
} from "../types/subscription";
import { formatBeijingMonthDay, formatBeijingPeriodDate, formatDailyResetLocalTime } from "./dateUtils";
import { getBcp47Locale, isZhLocale, resolveSupportedLocale, type LocaleLanguage } from "./localeNamespaces";

type TranslateFn = (
  key: string,
  defaultValue: string,
  options?: Record<string, unknown>
) => string;

export interface EntitlementMetricDefinition {
  key: keyof SubscriptionCatalogEntitlements;
  label: string;
  outcome: string;
  value: (plan: SubscriptionCatalogTier) => string;
  compareValue: (plan: SubscriptionCatalogTier) => unknown;
}

type LocalizedPlan = {
  display_name: string;
  display_name_en?: string | null;
  /**
   * Plan tier (`free` / `pro`). When given, author-facing names follow the
   * product glossary instead of the stored display_name, which older rows
   * still hold as "免费试用 / Free Trial" although the free plan never ends.
   */
  tier?: string | null;
};

const GLOSSARY_PLAN_NAMES: Record<string, Record<LocaleLanguage, string>> = {
  free: {
    zh: "免费版",
    "zh-TW": "免費版",
    en: "Free",
    id: "Gratis",
    pt: "Gratuito",
    es: "Gratis",
    ja: "Free",
    ko: "무료",
    vi: "Miễn phí",
  },
  pro: {
    zh: "Pro",
    "zh-TW": "Pro",
    en: "Pro",
    id: "Pro",
    pt: "Pro",
    es: "Pro",
    ja: "Pro",
    ko: "Pro",
    vi: "Pro",
  },
};

function resolveLocale(language?: string): string {
  if (!language) return "zh-CN";
  return getBcp47Locale(language);
}

export function getLocalizedPlanDisplayName(
  plan: LocalizedPlan,
  language: string | undefined,
): string {
  const glossaryName = plan.tier ? GLOSSARY_PLAN_NAMES[plan.tier] : undefined;
  if (glossaryName) {
    const resolvedLocale: LocaleLanguage = language ? (resolveSupportedLocale(language) ?? "en") : "zh";
    return glossaryName[resolvedLocale];
  }

  const isNonZh = Boolean(language) && !isZhLocale(language);
  if (isNonZh) {
    return plan.display_name_en?.trim() || plan.display_name;
  }

  return plan.display_name;
}

/**
 * The status line next to the plan badge. The free plan never ends, so it gets
 * no status word ("未开通" read as if the account could not be used); Pro is
 * one-time payment without auto-renewal, so it shows when it ends.
 */
export function getSubscriptionStatusLine(
  status: Pick<
    SubscriptionStatusResponse,
    "tier" | "status" | "current_period_end" | "days_remaining" | "last_expired_plan" | "expired_at"
  >,
  t: TranslateFn,
): string | null {
  if (status.tier === "free") {
    if (status.last_expired_plan) {
      if (status.expired_at) {
        return translate(
          t,
          "settings:subscription.expiredOn",
          "Pro 已于 {{date}} 到期，现在是免费版",
          { date: formatBeijingMonthDay(status.expired_at) },
        );
      }
      return translate(t, "settings:subscription.expired", "已到期，现在是免费版");
    }
    return null;
  }
  if (status.status === "active") {
    if (!status.current_period_end) return null;
    return translate(t, "settings:subscription.activeUntil", "有效期至 {{date}} · 剩余 {{days}} 天", {
      date: formatBeijingPeriodDate(status.current_period_end),
      days: status.days_remaining ?? 0,
    });
  }
  if (status.status === "expired") {
    return translate(t, "settings:subscription.expired", "已到期，现在是免费版");
  }
  if (status.status === "cancelled") {
    return translate(t, "settings:subscription.cancelled", "已取消");
  }
  return null;
}

function translate(
  t: TranslateFn,
  key: string,
  defaultValue: string,
  options?: Record<string, unknown>
): string {
  return options ? t(key, defaultValue, options) : t(key, defaultValue);
}

export function formatEntitlementLimit(
  value: number | undefined,
  language: string | undefined,
  t: TranslateFn,
): string {
  if (value === undefined) {
    return "-";
  }
  if (value === -1) {
    return translate(t, "settings:subscription.unlimited", "不限");
  }

  return value.toLocaleString(resolveLocale(language));
}

// The web app ships before the API (Vercel deploys on merge, Railway after E2E),
// so a newly added entitlement can be missing from the catalog for a while.
// Hide those rows instead of formatting an undefined limit.
export function filterAvailableMetrics(
  definitions: EntitlementMetricDefinition[],
  plans: SubscriptionCatalogTier[],
): EntitlementMetricDefinition[] {
  return definitions.filter((metric) =>
    plans.every((plan) => plan.entitlements?.[metric.key] != null),
  );
}

export function getEntitlementMetricDefinitions(
  t: TranslateFn,
  language: string | undefined,
): EntitlementMetricDefinition[] {
  const formatLimit = (value: number | undefined) =>
    formatEntitlementLimit(value, language, t);

  const monthUnit = translate(
    t,
    "dashboard:billing.timesPerMonth",
    "次/月",
  );
  const dayUnit = translate(t, "dashboard:billing.messagesPerDay", "条/天");
  const notIncluded = translate(t, "settings:subscription.notIncluded", "不含");
  const projectsUnit = translate(t, "dashboard:billing.projectsUnit", "个");
  // "不限" stands alone ("不限 条/天" reads oddly), and a monthly allowance of 0
  // means the plan does not include the feature: "0 次/月" looks broken.
  const withUnit = (value: number | undefined, unit: string) =>
    value === -1 || value === undefined ? formatLimit(value) : `${formatLimit(value)}${unit.startsWith("/") ? "" : " "}${unit}`;
  const formatMonthly = (value: number | undefined) =>
    value === 0 ? notIncluded : withUnit(value, monthUnit);

  // Only entitlements the backend enforces and that differ by plan. Context
  // window size and priority queueing were advertised without an
  // implementation; export formats are TXT on every plan.
  const versionsUnit = translate(t, "dashboard:billing.versionsUnit", "个");
  const normalizedLang = (language ?? "").trim().toLowerCase();
  const localResetTime = Boolean(normalizedLang) && !normalizedLang.startsWith("zh")
    ? formatDailyResetLocalTime(normalizedLang)
    : null;
  const definitions: EntitlementMetricDefinition[] = [
    {
      key: "ai_conversations_per_day",
      label: translate(t, "dashboard:billing.metricAiConversations", "每日 AI 消息"),
      outcome: localResetTime
        ? translate(
            t,
            "dashboard:billing.metricAiConversationsOutcomeLocal",
            "Resets at {{localTime}} local time (00:00 UTC+8)",
            { localTime: localResetTime },
          )
        : translate(
            t,
            "dashboard:billing.metricAiConversationsOutcome",
            "北京时间 00:00 重置",
          ),
      value: (plan) => {
        const daily = withUnit(plan.entitlements.ai_conversations_per_day, dayUnit);
        const lifetime = plan.entitlements.ai_conversations_lifetime;
        if (
          daily &&
          typeof plan.entitlements.ai_conversations_per_day === "number" &&
          plan.entitlements.ai_conversations_per_day > 0 &&
          typeof lifetime === "number" &&
          lifetime > 0
        ) {
          return translate(
            t,
            "dashboard:billing.dailyWithLifetimeCap",
            "{{daily}}（共 {{lifetime}} 条）",
            { daily, lifetime: lifetime.toLocaleString(resolveLocale(language)) },
          );
        }
        return daily;
      },
      compareValue: (plan) => plan.entitlements.ai_conversations_per_day,
    },
    {
      key: "active_projects_limit",
      label: translate(t, "dashboard:billing.metricProjects", "项目数"),
      outcome: translate(
        t,
        "dashboard:billing.metricProjectsOutcome",
        "可以同时写几部作品",
      ),
      value: (plan) => withUnit(plan.entitlements.active_projects_limit, projectsUnit),
      compareValue: (plan) => plan.entitlements.active_projects_limit,
    },
    {
      key: "material_decompositions_monthly",
      label: translate(
        t,
        "dashboard:billing.metricMaterialDecompositions",
        "素材拆解",
      ),
      outcome: translate(
        t,
        "dashboard:billing.metricMaterialDecompositionsOutcome",
        "把参考小说拆成人物、情节等要点",
      ),
      value: (plan) => formatMonthly(plan.entitlements.material_decompositions_monthly),
      compareValue: (plan) => plan.entitlements.material_decompositions_monthly,
    },
    {
      key: "custom_skills_limit",
      label: translate(
        t,
        "dashboard:billing.metricCustomSkills",
        "自定义技能",
      ),
      outcome: translate(
        t,
        "dashboard:billing.metricCustomSkillsOutcome",
        "把常用的写作要求存成技能，随时调用",
      ),
      value: (plan) => formatLimit(plan.entitlements.custom_skills_limit),
      compareValue: (plan) => plan.entitlements.custom_skills_limit,
    },
    {
      key: "file_versions_per_file",
      label: translate(t, "dashboard:billing.metricFileVersions", "每个文件保留的历史版本"),
      outcome: translate(t, "dashboard:billing.metricFileVersionsOutcome", "查看和恢复每个文件之前的内容"),
      value: (plan) => withUnit(plan.entitlements.file_versions_per_file, versionsUnit),
      compareValue: (plan) => plan.entitlements.file_versions_per_file,
    },
  ];

  return definitions;
}

export interface YearlySavings {
  /** Cents saved versus twelve monthly payments. */
  amount: number;
  percent: number;
  /** Yearly price spread over twelve months, in cents. */
  monthlyEquivalent: number;
}

export function getYearlySavings(
  monthlyCents: number | undefined,
  yearlyCents: number | undefined,
): YearlySavings | null {
  if (!monthlyCents || !yearlyCents || monthlyCents <= 0 || yearlyCents <= 0) return null;
  const twelveMonths = monthlyCents * 12;
  if (twelveMonths <= yearlyCents) return null;
  const amount = twelveMonths - yearlyCents;
  return {
    amount,
    percent: Math.round((amount / twelveMonths) * 100),
    monthlyEquivalent: Math.round(yearlyCents / 12),
  };
}

export function formatYuan(cents: number, language: string | undefined): string {
  return `¥${(cents / 100).toLocaleString(resolveLocale(language), {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

export function formatUsd(cents: number, language: string | undefined): string {
  return `$${(cents / 100).toLocaleString(resolveLocale(language), {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

export function formatCurrency(
  cents: number,
  currency: string | undefined,
  language: string | undefined,
): string {
  return currency?.toUpperCase() === "USD"
    ? formatUsd(cents, language)
    : formatYuan(cents, language);
}

export interface SubscriptionFeatureRow {
  key: string;
  label: string;
  value: string;
}

/**
 * Rows for the settings subscription card, built from `/subscription/me`
 * features. Only limits the backend enforces are listed, with the same labels
 * as the billing comparison; stored keys without an implementation
 * (context_window_tokens, priority_support, custom_prompts, material_uploads)
 * and export_formats (TXT on every plan) are never shown.
 */
export function getSubscriptionFeatureRows(
  features: Record<string, unknown> | undefined,
  t: TranslateFn,
  language: string | undefined,
): SubscriptionFeatureRow[] {
  if (!features) return [];
  const numberOf = (key: string): number | undefined => {
    const value = features[key];
    return typeof value === "number" ? value : undefined;
  };
  const withUnit = (value: number | undefined, unit: string): string | null => {
    if (value === undefined) return null;
    if (value === -1) return translate(t, "settings:subscription.unlimited", "不限");
    return `${value.toLocaleString(resolveLocale(language))}${unit.startsWith("/") ? "" : " "}${unit}`;
  };
  const monthUnit = translate(t, "dashboard:billing.timesPerMonth", "次/月");
  const dayUnit = translate(t, "dashboard:billing.messagesPerDay", "条/天");
  const countUnit = translate(t, "dashboard:billing.projectsUnit", "个");
  const skillsUnit = translate(t, "dashboard:billing.skillsUnit", "个");
  const versionsUnit = translate(t, "dashboard:billing.versionsUnit", "个");
  const notIncluded = translate(t, "settings:subscription.notIncluded", "不含");
  const hasMaterials = features.materials_library_access === true;
  const materialValue = (key: string) => (hasMaterials ? withUnit(numberOf(key), monthUnit) : notIncluded);

  const rows: Array<SubscriptionFeatureRow | null> = [
    {
      key: "ai_conversations_per_day",
      label: translate(t, "dashboard:billing.metricAiConversations", "每日 AI 消息"),
      value: (() => {
        const dailyLimit = numberOf("ai_conversations_per_day");
        const lifetimeLimit = numberOf("ai_conversations_lifetime");
        const daily = withUnit(dailyLimit, dayUnit) ?? "";
        if (
          daily &&
          typeof dailyLimit === "number" &&
          dailyLimit > 0 &&
          typeof lifetimeLimit === "number" &&
          lifetimeLimit > 0
        ) {
          return translate(
            t,
            "dashboard:billing.dailyWithLifetimeCap",
            "{{daily}}（共 {{lifetime}} 条）",
            { daily, lifetime: lifetimeLimit.toLocaleString(resolveLocale(language)) },
          );
        }
        return daily;
      })(),
    },
    {
      key: "max_projects",
      label: translate(t, "dashboard:billing.metricProjects", "项目数"),
      value: withUnit(numberOf("max_projects"), countUnit) ?? "",
    },
    {
      key: "material_decompositions",
      label: translate(t, "dashboard:billing.metricMaterialDecompositions", "素材拆解"),
      value: materialValue("material_decompositions") ?? "",
    },
    {
      key: "custom_skills",
      label: translate(t, "dashboard:billing.metricCustomSkills", "自定义技能"),
      value: withUnit(numberOf("custom_skills"), skillsUnit) ?? "",
    },
    {
      key: "file_versions_per_file",
      label: translate(t, "dashboard:billing.metricFileVersions", "每个文件保留的历史版本"),
      value: withUnit(numberOf("file_versions_per_file"), versionsUnit) ?? "",
    },
  ];

  return rows.filter((row): row is SubscriptionFeatureRow => Boolean(row && row.value));
}

export function toComparableMetricValue(value: unknown): string {
  if (Array.isArray(value)) {
    return value.join("|");
  }

  return String(value);
}
