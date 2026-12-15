import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { AdminPageState } from "./AdminPageState";
import { Badge } from "../ui/Badge";
import {
  adminApi,
  type BalanceSnapshot,
  type QuotaWindowSnapshot,
  type UpstreamQuotaAccount,
} from "../../lib/adminApi";
import { parseUTCDate } from "../../lib/dateUtils";
import { getLocaleCode } from "../../lib/i18n-helpers";
import { getNumberFormat } from "../../lib/intlCache";

const PROVIDER_LABELS: Record<UpstreamQuotaAccount["provider"], string> = {
  minimax: "MiniMax",
  deepseek: "DeepSeek",
};

function formatBeijingTimestamp(value: string | null, locale: string): string {
  if (!value) return "-";
  try {
    return new Intl.DateTimeFormat(locale, {
      timeZone: "Asia/Shanghai",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(parseUTCDate(value));
  } catch {
    return parseUTCDate(value).toLocaleString(locale);
  }
}

function formatRemains(
  seconds: number | null,
  t: (key: string, options?: Record<string, unknown>) => string
): string | null {
  if (seconds === null || seconds < 0) return null;
  const totalMinutes = Math.floor(seconds / 60);
  const days = Math.floor(totalMinutes / (60 * 24));
  const hours = Math.floor((totalMinutes % (60 * 24)) / 60);
  const minutes = totalMinutes % 60;
  if (days > 0) {
    return t("usage.upstreamQuotas.remainsDaysHours", { days, hours });
  }
  if (hours > 0) {
    return t("usage.upstreamQuotas.remainsHoursMinutes", { hours, minutes });
  }
  return t("usage.upstreamQuotas.remainsMinutes", { minutes: Math.max(1, minutes) });
}

function barFillClass(usedPercent: number | null): string {
  if (usedPercent === null) return "bg-[hsl(var(--accent-primary))]";
  if (usedPercent >= 90) return "bg-[hsl(var(--danger-solid))]";
  if (usedPercent >= 70) return "bg-[hsl(var(--warning))]";
  return "bg-[hsl(var(--accent-primary))]";
}

function projectedToneClass(projected: number): string {
  if (projected >= 100) return "font-medium text-[hsl(var(--error-text))]";
  if (projected >= 85) return "font-medium text-[hsl(var(--warning-text))]";
  return "";
}

function WindowMeter({ windowSnap }: { windowSnap: QuotaWindowSnapshot }) {
  const { t } = useTranslation("admin");
  const locale = getLocaleCode();
  const used = windowSnap.used_percent;
  const remaining = windowSnap.remaining_percent;
  const width = used === null ? 0 : Math.max(0, Math.min(100, used));
  const remainsText = formatRemains(windowSnap.remains_seconds, t);
  const resetsAtText = formatBeijingTimestamp(windowSnap.resets_at, locale);
  const isWeekly = windowSnap.window === "weekly";

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
        <span className={isWeekly ? "font-semibold text-[hsl(var(--text-primary))]" : "font-medium text-[hsl(var(--text-secondary))]"}>
          {t(`usage.upstreamQuotas.windows.${windowSnap.window}`)}
        </span>
        <span className="tabular-nums text-[hsl(var(--text-primary))]">
          {used !== null && remaining !== null
            ? t("usage.upstreamQuotas.usedRemaining", { used, remaining })
            : t("usage.models.na")}
        </span>
      </div>
      <div
        className={`${isWeekly ? "h-2" : "h-1.5"} w-full overflow-hidden rounded-full bg-[hsl(var(--bg-tertiary))]`}
        role="progressbar"
        aria-label={t(`usage.upstreamQuotas.windows.${windowSnap.window}`)}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={used ?? 0}
      >
        {width > 0 && (
          <div
            className={`${isWeekly ? "h-2" : "h-1.5"} w-full rounded-full ${barFillClass(used)} motion-progress-fill`}
            style={{ transform: `scaleX(${width / 100})` }}
          />
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs text-[hsl(var(--text-secondary))] tabular-nums">
        <span>
          {remainsText
            ? t("usage.upstreamQuotas.resetsWithRemains", { time: resetsAtText, remains: remainsText })
            : t("usage.upstreamQuotas.resetsAt", { time: resetsAtText })}
        </span>
        {windowSnap.projected_used_percent !== null && (
          <span className={projectedToneClass(windowSnap.projected_used_percent)}>
            {t("usage.upstreamQuotas.projectedWeekly", {
              value: getNumberFormat(locale, { maximumFractionDigits: 1 }).format(windowSnap.projected_used_percent),
            })}
          </span>
        )}
      </div>
    </div>
  );
}

function BalanceList({ balances, isAvailable }: { balances: BalanceSnapshot[]; isAvailable: boolean | null }) {
  const { t } = useTranslation("admin");
  if (balances.length === 0) {
    return <p className="text-xs text-[hsl(var(--text-secondary))]">{t("usage.upstreamQuotas.noBalanceInfo")}</p>;
  }
  return (
    <div className="space-y-2">
      {balances.map((item) => (
        <div key={item.currency} className="space-y-0.5">
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-xs text-[hsl(var(--text-secondary))]">{t("usage.upstreamQuotas.balance")}</span>
            <span className="text-lg font-semibold tabular-nums text-[hsl(var(--text-primary))]">
              {item.total_balance} {item.currency}
            </span>
          </div>
          {(item.topped_up_balance !== null || item.granted_balance !== null) && (
            <div className="flex flex-wrap justify-end gap-x-3 text-xs tabular-nums text-[hsl(var(--text-secondary))]">
              {item.topped_up_balance !== null && (
                <span>{t("usage.upstreamQuotas.toppedUp", { amount: item.topped_up_balance, currency: item.currency })}</span>
              )}
              {item.granted_balance !== null && (
                <span>{t("usage.upstreamQuotas.granted", { amount: item.granted_balance, currency: item.currency })}</span>
              )}
            </div>
          )}
        </div>
      ))}
      {isAvailable === false && (
        <p role="alert" className="text-xs text-[hsl(var(--error-text))]">{t("usage.upstreamQuotas.balanceUnavailable")}</p>
      )}
    </div>
  );
}

function statusBadgeProps(
  account: UpstreamQuotaAccount,
  t: (key: string) => string
): { variant: "success" | "warning" | "error" | "info" | "neutral"; label: string } {
  if (account.status === "error") {
    return { variant: "error", label: t("usage.upstreamQuotas.status.error") };
  }
  if (account.cooling_down) {
    return { variant: "warning", label: t("usage.upstreamQuotas.status.coolingDown") };
  }
  if (account.status === "shared") {
    return { variant: "info", label: t("usage.upstreamQuotas.status.shared") };
  }
  if (account.status === "unsupported") {
    return { variant: "neutral", label: t("usage.upstreamQuotas.status.unsupported") };
  }
  if (!account.active) {
    return { variant: "neutral", label: t("usage.upstreamQuotas.status.drained") };
  }
  return { variant: "success", label: t("usage.upstreamQuotas.status.active") };
}

function UpstreamQuotaCard({ account }: { account: UpstreamQuotaAccount }) {
  const { t } = useTranslation("admin");
  const locale = getLocaleCode();
  const providerLabel = PROVIDER_LABELS[account.provider] ?? account.provider;
  const badge = statusBadgeProps(account, t);

  return (
    <article className="admin-surface flex min-w-0 flex-col gap-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold text-[hsl(var(--text-primary))]">
            {providerLabel} · {account.key_slot}
          </h3>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-[hsl(var(--text-secondary))]">
            <span>{t(`usage.upstreamQuotas.roles.${account.role}`)}</span>
            {account.weight_percent !== null && (
              <span className="tabular-nums">
                · {t("usage.upstreamQuotas.weightShare", {
                  percent: getNumberFormat(locale, { maximumFractionDigits: 1 }).format(account.weight_percent),
                })}
              </span>
            )}
            <code className="break-all font-mono text-xs">{account.env_name}</code>
          </div>
        </div>
        <Badge variant={badge.variant} size="sm" className="shrink-0">
          {badge.label}
        </Badge>
      </div>

      {account.status === "ok" && account.kind === "windowed_plan" && (
        <div className="space-y-3">
          {account.windows.map((w) => (
            <WindowMeter key={w.window} windowSnap={w} />
          ))}
        </div>
      )}

      {account.status === "ok" && account.kind === "prepaid_balance" && (
        <BalanceList balances={account.balances} isAvailable={account.is_available} />
      )}

      {account.status === "shared" && (
        <p className="text-xs text-[hsl(var(--text-secondary))]">
          {t("usage.upstreamQuotas.sharedNote", {
            provider:
              account.shared_with_provider === "minimax"
                ? PROVIDER_LABELS.minimax
                : (account.shared_with_provider ?? ""),
            slot: account.shared_with_slot ?? "",
          })}
        </p>
      )}

      {account.status === "unsupported" && (
        <p className="text-xs text-[hsl(var(--text-secondary))]">{t("usage.upstreamQuotas.unsupportedNote")}</p>
      )}

      {account.status === "error" && (
        <p role="alert" className="break-words text-xs text-[hsl(var(--error-text))]">
          {account.error || t("usage.upstreamQuotas.fetchError")}
        </p>
      )}
    </article>
  );
}

export function UpstreamQuotasSection({ refreshSignal = 0 }: { refreshSignal?: number }) {
  const { t } = useTranslation("admin");
  const locale = getLocaleCode();
  const forceRefreshRef = useRef(false);

  const quotas = useQuery({
    queryKey: ["admin", "usage", "upstream-quotas"],
    queryFn: () => {
      const refresh = forceRefreshRef.current;
      forceRefreshRef.current = false;
      return refresh ? adminApi.getUpstreamQuotas({ refresh: true }) : adminApi.getUpstreamQuotas();
    },
    retry: false,
  });

  useEffect(() => {
    if (refreshSignal > 0) {
      forceRefreshRef.current = true;
      void quotas.refetch();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshSignal]);

  const accounts = quotas.data?.accounts ?? [];

  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-base font-semibold text-[hsl(var(--text-primary))]">
          {t("usage.upstreamQuotas.title")}
        </h2>
        {quotas.data?.fetched_at && (
          <span className="text-xs tabular-nums text-[hsl(var(--text-secondary))]">
            {t("usage.upstreamQuotas.updatedAt", {
              time: formatBeijingTimestamp(quotas.data.fetched_at, locale),
            })}
          </span>
        )}
      </div>

      <AdminPageState
        isLoading={quotas.isLoading}
        isFetching={quotas.isFetching}
        isError={quotas.isError}
        isEmpty={accounts.length === 0}
        errorText={t("usage.upstreamQuotas.loadError")}
        emptyText={t("usage.upstreamQuotas.empty")}
        stateClassName="admin-surface flex items-center justify-center px-4 py-8"
        onRetry={() => {
          forceRefreshRef.current = true;
          void quotas.refetch();
        }}
      >
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {accounts.map((account) => (
            <UpstreamQuotaCard
              key={`${account.provider}:${account.key_slot}:${account.env_name}`}
              account={account}
            />
          ))}
        </div>
      </AdminPageState>
    </section>
  );
}
