import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "@tanstack/react-query";
import { Compass, CreditCard, Sparkles, UserPlus } from "lucide-react";
import { adminApi } from "../../lib/adminApi";
import { AdminPageState } from "../../components/admin";
import { StatsCard } from "../../components/admin/StatsCard";
import { AdminSegmented } from "../../components/admin/AdminSegmented";
import { formatAdminDateTime } from "../../lib/dateUtils";
import type { AcquisitionCounts } from "../../types/admin";

const WINDOW_OPTIONS = [7, 14, 30, 90] as const;
const DIMENSIONS = ["channels", "campaigns", "entries"] as const;
const BEIJING_DATE_TIME: Intl.DateTimeFormatOptions = {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai",
};
const percent = (value: number) => Math.round(value * 1000) / 10 + "%";

export default function AcquisitionPage() {
  const { t } = useTranslation(["admin", "common"]);
  const [days, setDays] = useState<(typeof WINDOW_OPTIONS)[number]>(30);
  const [dimension, setDimension] = useState<(typeof DIMENSIONS)[number]>("channels");
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["admin", "dashboard", "acquisition", days],
    queryFn: () => adminApi.getAcquisitionStats(days),
    retry: false,
  });

  const labels = {
    channels: t("acquisition.byChannel", "获客渠道"),
    campaigns: t("acquisition.byCampaign", "推广来源"),
    entries: t("acquisition.byEntry", "转化入口"),
  };
  const countWithRate = (count: number, rate: number | null) =>
    rate === null
      ? String(count)
      : t("acquisition.countWithRate", "{{count}}（{{rate}}%）", { count, rate: Math.round(rate * 1000) / 10 });
  const total = data?.total_signups ?? 0;
  const share = (count: number) => total ? percent(count / total) : "—";
  const countCells = (row: AcquisitionCounts) => (
    <>
      <td className="px-4 py-3 text-right">{row.signups}</td>
      <td className="px-4 py-3 text-right">{share(row.signups)}</td>
      <td className="px-4 py-3 text-right">{countWithRate(row.activated_users, row.activation_rate)}</td>
      <td className="px-4 py-3 text-right">{countWithRate(row.paid_users, row.paid_rate)}</td>
    </>
  );
  const other = t("acquisition.other", "其他（合计）");
  const unmarked = t("acquisition.unmarked", "无推广标记");
  const noEntry = t("acquisition.noEntry", "未记录入口");
  const activated = data?.channels.reduce((sum, row) => sum + row.activated_users, 0) ?? 0;
  const paid = data?.channels.reduce((sum, row) => sum + row.paid_users, 0) ?? 0;
  const headings = dimension === "campaigns" ? [labels.campaigns, "utm_medium", "utm_campaign"] : [labels[dimension]];
  const errorText = error instanceof Error && error.message ? error.message : t("common:error");

  return (
    <div className="admin-page admin-page-fluid">
      <h1 className="admin-page-title">{t("acquisition.title", "注册来源")}</h1>
      <AdminSegmented
        label={t("dashboard.windowLabel", "时间窗口")}
        options={[...WINDOW_OPTIONS]}
        value={days}
        onChange={setDays}
        renderLabel={(option) => t(`acquisition.window${option}`, `${option}天`)}
      />
      <AdminPageState
        isLoading={isLoading} isFetching={isFetching} isError={isError} isEmpty={!data}
        loadingText={t("common:loading")} errorText={errorText} emptyText={t("common:noData")}
        retryText={t("common:retry")} onRetry={() => void refetch()}
        stateClassName="admin-surface flex items-center justify-center py-12"
      >
        {data && (
          <div className="space-y-5">
            <p className="text-xs text-[hsl(var(--text-secondary))]">
              {t("acquisition.period", "北京时间 {{start}} 至 {{end}}", {
                start: formatAdminDateTime(data.period_start, BEIJING_DATE_TIME),
                end: formatAdminDateTime(data.period_end, BEIJING_DATE_TIME),
              })}
            </p>
            <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
              <StatsCard icon={<UserPlus size={20} />} title={t("acquisition.totalSignups", "新注册")} value={total} />
              <StatsCard icon={<Compass size={20} />} title={t("acquisition.attributedSignups", "已识别外部来源")}
                value={data.attributed_signups} description={share(data.attributed_signups)} />
              <StatsCard icon={<Sparkles size={20} />} title={t("acquisition.activated", "用过 AI")}
                value={activated} description={share(activated)} />
              <StatsCard icon={<CreditCard size={20} />} title={t("acquisition.paid", "付费")}
                value={paid} description={share(paid)} />
            </div>
            <div className="overflow-x-auto">
              <AdminSegmented
                label={t("acquisition.dimension", "统计维度")}
                options={data.campaigns && data.entries ? [...DIMENSIONS] : ["channels"]}
                value={dimension} onChange={setDimension} renderLabel={(key) => labels[key]}
              />
            </div>
            <section className="admin-table-shell">
              {!total ? (
                <p className="px-4 py-6 text-sm text-[hsl(var(--text-secondary))]">{t("common:noData")}</p>
              ) : (
                <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={labels[dimension]}>
                  <table className="w-full min-w-[560px] whitespace-nowrap text-sm tabular-nums text-[hsl(var(--text-primary))]">
                    <thead className="text-[hsl(var(--text-secondary))]">
                      <tr>
                        {headings.map(label => <th key={label} scope="col" className="px-4 py-3 text-left font-medium">{label}</th>)}
                        {[t("acquisition.signups", "注册"), t("acquisition.share", "注册占比"),
                          t("acquisition.activated", "用过 AI"), t("acquisition.paid", "付费")].map(label => (
                          <th key={label} scope="col" className="px-4 py-3 text-right font-medium">{label}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[hsl(var(--separator-color))]">
                      {dimension === "channels" && data.channels.map(row => {
                        const hosts = data.sources.filter(item => item.channel === row.channel);
                        return (
                          <tr key={row.channel}>
                            <th scope="row" className="max-w-xs whitespace-normal px-4 py-3 text-left font-medium">
                              <span>{t(`acquisition.channels.${row.channel}`, row.channel)}</span>
                              {hosts.filter(item => item.source || item.other || hosts.length > 1).map(item => (
                                <div key={item.source} className="break-all text-xs font-normal text-[hsl(var(--text-secondary))]">
                                  {item.other ? other : item.source || "UTM"}{item.signups !== row.signups && ` · ${item.signups}`}
                                </div>
                              ))}
                            </th>
                            {countCells(row)}
                          </tr>
                        );
                      })}
                      {dimension === "campaigns" && data.campaigns?.map(row => (
                        <tr key={row.other ? "*" : [row.source, row.medium, row.campaign].join(":")}>
                          <th scope="row" className="max-w-56 whitespace-normal break-all px-4 py-3 text-left font-medium">
                            {row.other ? other : row.source || (row.medium || row.campaign ? "—" : unmarked)}
                          </th>
                          <td className="max-w-48 whitespace-normal break-all px-4 py-3">{row.medium || "—"}</td>
                          <td className="max-w-48 whitespace-normal break-all px-4 py-3">{row.campaign || "—"}</td>
                          {countCells(row)}
                        </tr>
                      ))}
                      {dimension === "entries" && data.entries?.map(row => (
                        <tr key={row.other ? "*" : row.source}>
                          <th scope="row" className="max-w-xs whitespace-normal break-all px-4 py-3 text-left font-medium">
                            {row.other ? other : row.source ? t(`acquisition.slots.${row.source}`, row.source) : noEntry}
                          </th>
                          {countCells(row)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
            <p className="text-xs leading-relaxed text-[hsl(var(--text-secondary))]">{t("acquisition.note")}</p>
          </div>
        )}
      </AdminPageState>
    </div>
  );
}
