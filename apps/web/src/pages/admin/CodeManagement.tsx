import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Plus,
  Copy,
  ToggleLeft,
  ToggleRight,
  Layers,
  RotateCcw,
  Download,
} from "lucide-react";
import {
  ADMIN_INPUT_CLASS,
  AdminDataTable,
  AdminModal,
  AdminPageState,
  AdminPagination,
  AdminSelect,
  AdminStatusBadge,
} from "../../components/admin";
import { ConfirmDialog } from "../../components/ui/ConfirmDialog";
import { adminApi, type RedemptionCode } from "../../lib/adminApi";
import { formatAdminDateTime } from "../../lib/dateUtils";
import { getLocalizedPlanDisplayName } from "../../lib/subscriptionEntitlements";
import { toast } from "../../lib/toast";
import type { SubscriptionPlan } from "../../types/subscription";

type CodeType = "single_use" | "multi_use";

interface BatchResult {
  codes: string[];
  tier: string;
  duration_days: number;
  code_type: CodeType;
  max_uses: number;
}

/** Fields the API accepts; max_uses only means something for multi-use codes. */
const toCodePayload = <T extends { code_type: CodeType; max_uses: number }>(form: T) => {
  const { max_uses, ...rest } = form;
  return form.code_type === "multi_use" ? { ...rest, max_uses } : rest;
};

const codesToCsv = (result: BatchResult): string => {
  const header = "code,tier,duration_days,code_type,max_uses";
  const rows = result.codes.map((code) =>
    [code, result.tier, result.duration_days, result.code_type, result.max_uses].join(","),
  );
  return [header, ...rows].join("\n");
};

const planLabel = (plan: SubscriptionPlan, language?: string) =>
  getLocalizedPlanDisplayName(
    {
      display_name: plan.display_name || plan.name,
      display_name_en: plan.display_name_en,
      tier: plan.name,
    },
    language,
  );

// Mobile card component for redemption codes
const CodeCard: React.FC<{
  code: RedemptionCode;
  onToggle: (code: RedemptionCode) => void;
  onCopy: (codeStr: string) => void;
  t: (key: string, options?: Record<string, unknown>) => string;
  pending: boolean;
  tierLabel: (tier: string) => string;
}> = ({ code, onToggle, onCopy, t, pending, tierLabel }) => {
  return (
    <div className="admin-surface p-4 space-y-3">
      <div className="flex items-center justify-between">
        <span className="font-mono text-sm text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-tertiary))] px-2 py-1 rounded">
          {code.code}
        </span>
        <button
          onClick={() => onCopy(code.code)}
          className="p-2 hover:bg-[hsl(var(--bg-tertiary))] rounded transition-colors"
          title={t("codes.copyCode")}
        >
          <Copy size={16} className="text-[hsl(var(--text-secondary))]" />
        </button>
      </div>
      <div className="grid grid-cols-2 gap-2 text-sm">
        <div>
          <span className="text-[hsl(var(--text-secondary))]">{t("codes.tier")}:</span>
          <span className="ml-1 text-[hsl(var(--text-primary))] font-medium">{tierLabel(code.tier)}</span>
        </div>
        <div>
          <span className="text-[hsl(var(--text-secondary))]">{t("codes.duration")}:</span>
          <span className="ml-1 text-[hsl(var(--text-primary))]">{code.duration_days}{t("codes.days")}</span>
        </div>
        <div>
          <span className="text-[hsl(var(--text-secondary))]">{t("codes.type")}:</span>
          <span className="ml-1 text-[hsl(var(--text-primary))]">
            {code.code_type === "multi_use" ? t("codes.typeMulti") : t("codes.typeSingle")}
          </span>
        </div>
        <div>
          <span className="text-[hsl(var(--text-secondary))]">{t("codes.uses")}:</span>
          <span className="ml-1 text-[hsl(var(--text-primary))]">
            {code.current_uses}/{code.max_uses ?? "∞"}
          </span>
        </div>
      </div>
      <div className="flex items-center justify-between pt-2 border-t border-[hsl(var(--separator-color))]">
        <AdminStatusBadge tone={code.is_active ? "success" : "neutral"}>
          {code.is_active ? t("codes.active") : t("codes.inactive")}
        </AdminStatusBadge>
        <button
          onClick={() => onToggle(code)}
          disabled={pending}
          className={`p-2 rounded transition-colors ${
            code.is_active
              ? "hover:bg-[hsl(var(--error)/0.1)]"
              : "hover:bg-[hsl(var(--success)/0.1)]"
          } disabled:opacity-50`}
          title={code.is_active ? t("codes.deactivate") : t("codes.activate")}
        >
          {code.is_active ? (
            <ToggleRight size={20} className="text-[hsl(var(--error-text))]" />
          ) : (
            <ToggleLeft size={20} className="text-[hsl(var(--success-text))]" />
          )}
        </button>
      </div>
    </div>
  );
};

export const CodeManagement: React.FC = () => {
  const { t, i18n } = useTranslation(["admin", "common"]);
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [tierFilter, setTierFilter] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showBatchModal, setShowBatchModal] = useState(false);
  const [codeToDeactivate, setCodeToDeactivate] = useState<RedemptionCode | null>(null);
  const [createFormData, setCreateFormData] = useState<{
    tier: string;
    duration_days: number;
    code_type: CodeType;
    max_uses: number;
    notes: string;
  }>({
    tier: "pro",
    duration_days: 30,
    code_type: "single_use",
    max_uses: 1,
    notes: "",
  });
  const [batchFormData, setBatchFormData] = useState<{
    tier: string;
    duration_days: number;
    count: number;
    code_type: CodeType;
    max_uses: number;
    notes: string;
  }>({
    tier: "pro",
    duration_days: 30,
    count: 10,
    code_type: "single_use",
    max_uses: 10,
    notes: "",
  });
  const [batchResult, setBatchResult] = useState<BatchResult | null>(null);
  const pageSize = 20;

  // Tiers come from the plan catalog; codes cannot grant the free tier.
  const { data: plans = [] } = useQuery({
    queryKey: ["admin", "plans"],
    queryFn: adminApi.getPlans,
    staleTime: 5 * 60 * 1000,
  });
  const grantablePlans = plans.filter((plan) => plan.name !== "free" && plan.is_active);
  const tierLabel = (tier: string) => {
    const plan = plans.find((item) => item.name === tier);
    return plan ? planLabel(plan, i18n?.language) : tier;
  };
  const renderTierOptions = (selected: string) => {
    const names: string[] = grantablePlans.map((plan) => plan.name);
    // Keep the current value selectable until the catalog has loaded.
    if (!names.includes(selected)) names.unshift(selected);
    return names.map((name) => (
      <option key={name} value={name}>{tierLabel(name)}</option>
    ));
  };

  // Fetch codes list
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["admin", "codes", page, tierFilter, statusFilter],
    queryFn: () =>
      adminApi.getCodes({
        page,
        page_size: pageSize,
        tier: tierFilter || undefined,
        is_active: statusFilter === "" ? undefined : statusFilter === "true",
      }),
    staleTime: 30 * 1000,
  });

  // Create single code mutation
  const createMutation = useMutation({
    mutationFn: (data: typeof createFormData) => adminApi.createCode(toCodePayload(data)),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin", "codes"] });
      setShowCreateModal(false);
      setCreateFormData({
        tier: "pro",
        duration_days: 30,
        code_type: "single_use",
        max_uses: 1,
        notes: "",
      });
      toast.success(t("codes.createSuccess"));
    },
    onError: () => {
      toast.error(t("codes.createFailed"));
    },
  });

  // Batch create codes mutation
  const batchCreateMutation = useMutation({
    mutationFn: (data: typeof batchFormData) => adminApi.createCodesBatch(toCodePayload(data)),
    onSuccess: (result, submitted) => {
      queryClient.invalidateQueries({ queryKey: ["admin", "codes"] });
      setShowBatchModal(false);
      setBatchResult({
        codes: result.codes ?? [],
        tier: submitted.tier,
        duration_days: submitted.duration_days,
        code_type: submitted.code_type,
        max_uses: result.max_uses ?? (submitted.code_type === "multi_use" ? submitted.max_uses : 1),
      });
      setBatchFormData({
        tier: "pro",
        duration_days: 30,
        count: 10,
        code_type: "single_use",
        max_uses: 10,
        notes: "",
      });
      toast.success(
        t("codes.batchCreateSuccess", { count: result.count ?? result.created ?? submitted.count }),
      );
    },
    onError: () => {
      toast.error(t("codes.batchCreateFailed"));
    },
  });

  // Update code mutation (toggle status)
  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: string; data: { is_active: boolean } }) =>
      adminApi.updateCode(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin", "codes"] });
      toast.success(t("codes.updateSuccess"));
    },
    onError: () => {
      toast.error(t("codes.updateFailed"));
    },
  });

  const codes = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.ceil(total / pageSize);
  const queryErrorText = error instanceof Error && error.message
    ? error.message
    : t("common:error");

  const handleToggleStatus = (code: RedemptionCode) => {
    if (code.is_active) {
      setCodeToDeactivate(code);
      return;
    }
    updateMutation.mutate({
      id: code.id,
      data: { is_active: true },
    });
  };

  const confirmDeactivation = () => {
    if (!codeToDeactivate) return;
    updateMutation.mutate(
      { id: codeToDeactivate.id, data: { is_active: false } },
      { onSuccess: () => setCodeToDeactivate(null) },
    );
  };

  const copyToClipboard = async (text: string, successMessage: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(successMessage);
    } catch {
      // Denied permission or an insecure context; the codes stay on screen and in the CSV.
      toast.error(t("codes.copyFailed"));
    }
  };

  const handleCopyCode = (codeStr: string) => {
    void copyToClipboard(codeStr, t("codes.copied"));
  };

  const handleCreateSingle = () => {
    createMutation.mutate(createFormData);
  };

  const handleCreateBatch = () => {
    batchCreateMutation.mutate(batchFormData);
  };

  const handleCopyAll = () => {
    if (!batchResult) return;
    void copyToClipboard(
      batchResult.codes.join("\n"),
      t("codes.copiedAll", { count: batchResult.codes.length }),
    );
  };

  const handleDownloadCsv = () => {
    if (!batchResult) return;
    const blob = new Blob([codesToCsv(batchResult)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `redemption-codes-${batchResult.tier}-${batchResult.codes.length}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const formatDate = (dateStr: string) => formatAdminDateTime(dateStr);

  return (
    <div className="admin-page admin-page-fluid">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <h1 className="admin-page-title">
          {t("codes.title")}
        </h1>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowCreateModal(true)}
            className="flex items-center gap-2 px-4 py-2.5 min-h-11 bg-[hsl(var(--accent-primary))] text-white rounded-lg hover:opacity-90 active:scale-95 transition-all"
          >
            <Plus size={18} />
            <span>{t("codes.create")}</span>
          </button>
          <button
            onClick={() => setShowBatchModal(true)}
            className="flex items-center gap-2 px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-[hsl(var(--text-primary))]"
          >
            <Layers size={18} />
            <span>{t("codes.batchCreate")}</span>
          </button>
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
        <AdminSelect
          aria-label={t("codes.tier")}
          value={tierFilter}
          onChange={(e) => {
            setTierFilter(e.target.value);
            setPage(1);
          }}
          className="text-[hsl(var(--text-primary))]"
        >
          <option value="">{t("codes.allTiers")}</option>
          {plans.map((plan) => (
            <option key={plan.name} value={plan.name}>{planLabel(plan)}</option>
          ))}
        </AdminSelect>
        <AdminSelect
          aria-label={t("codes.status")}
          value={statusFilter}
          onChange={(e) => {
            setStatusFilter(e.target.value);
            setPage(1);
          }}
          className="text-[hsl(var(--text-primary))]"
        >
          <option value="">{t("codes.allStatus")}</option>
          <option value="true">{t("codes.activeOnly")}</option>
          <option value="false">{t("codes.inactiveOnly")}</option>
        </AdminSelect>
        {(tierFilter || statusFilter) && (
          <button
            onClick={() => {
              setTierFilter("");
              setStatusFilter("");
              setPage(1);
            }}
            className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-[hsl(var(--text-primary))] flex items-center justify-center gap-2"
          >
            <RotateCcw size={16} />
            {t("common:reset")}
          </button>
        )}
      </div>

      {/* Codes table/cards */}
      <AdminPageState
        isLoading={isLoading}
        isFetching={isFetching}
        isError={isError}
        isEmpty={codes.length === 0}
        loadingText={t("common:loading")}
        errorText={queryErrorText}
        emptyText={t("common:noData")}
        retryText={t("common:retry")}
        onRetry={() => {
          void refetch();
        }}
      >
        <AdminDataTable
          rows={codes}
          rowKey={(code) => code.id}
          renderMobileCard={(code) => (
            <CodeCard
              code={code}
              onToggle={handleToggleStatus}
              onCopy={handleCopyCode}
              t={t}
              pending={Boolean(updateMutation.isPending && updateMutation.variables?.id === code.id)}
              tierLabel={tierLabel}
            />
          )}
          columns={[
            {
              key: "code",
              header: t("codes.code"),
              render: (code) => (
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-tertiary))] px-2 py-0.5 rounded">
                    {code.code}
                  </span>
                  <button
                    onClick={() => handleCopyCode(code.code)}
                    className="p-1 hover:bg-[hsl(var(--bg-tertiary))] rounded transition-colors"
                    title={t("codes.copyCode")}
                  >
                    <Copy size={14} className="text-[hsl(var(--text-secondary))]" />
                  </button>
                </div>
              ),
            },
            {
              key: "tier",
              header: t("codes.tier"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))] font-medium",
              render: (code) => tierLabel(code.tier),
            },
            {
              key: "duration",
              header: t("codes.duration"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (code) => `${code.duration_days}${t("codes.days")}`,
            },
            {
              key: "type",
              header: t("codes.type"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (code) => (code.code_type === "multi_use" ? t("codes.typeMulti") : t("codes.typeSingle")),
            },
            {
              key: "uses",
              header: t("codes.uses"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (code) => `${code.current_uses}/${code.max_uses ?? "∞"}`,
            },
            {
              key: "status",
              header: t("codes.status"),
              render: (code) => (
                <AdminStatusBadge tone={code.is_active ? "success" : "neutral"}>
                  {code.is_active ? t("codes.active") : t("codes.inactive")}
                </AdminStatusBadge>
              ),
            },
            {
              key: "createdAt",
              header: t("codes.createdAt"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-secondary))]",
              render: (code) => formatDate(code.created_at),
            },
            {
              key: "actions",
              header: t("codes.actions"),
              render: (code) => (
                <button
                  onClick={() => handleToggleStatus(code)}
                  disabled={Boolean(updateMutation.isPending && updateMutation.variables?.id === code.id)}
                  className={`p-1.5 rounded transition-colors ${
                    code.is_active ? "hover:bg-[hsl(var(--error)/0.1)]" : "hover:bg-[hsl(var(--success)/0.1)]"
                  } disabled:opacity-50`}
                  title={code.is_active ? t("codes.deactivate") : t("codes.activate")}
                >
                  {code.is_active ? (
                    <ToggleRight size={18} className="text-[hsl(var(--error-text))]" />
                  ) : (
                    <ToggleLeft size={18} className="text-[hsl(var(--success-text))]" />
                  )}
                </button>
              ),
            },
          ]}
        />
      </AdminPageState>

      <AdminPagination page={page} totalPages={totalPages} total={total} pageSize={pageSize} onPageChange={setPage} />

      <ConfirmDialog
        open={Boolean(codeToDeactivate)}
        onClose={() => setCodeToDeactivate(null)}
        onConfirm={confirmDeactivation}
        title={t("codes.deactivateConfirmTitle", "禁用兑换码")}
        message={`${codeToDeactivate?.code ?? ""}: ${t(
          "codes.deactivateConfirmImpact",
          "禁用后无法再兑换，重新启用即可恢复。",
        )}`}
        confirmLabel={t("codes.confirmDeactivate", "禁用")}
        cancelLabel={t("common:cancel")}
        variant="danger"
        loading={Boolean(updateMutation.isPending && updateMutation.variables?.id === codeToDeactivate?.id)}
      />

      {/* Shared Single / Batch Code Creation Modal */}
      {(showCreateModal || showBatchModal) && (() => {
        const isBatch = showBatchModal;
        const form = isBatch ? batchFormData : createFormData;
        const updateField = <K extends keyof typeof createFormData>(key: K, value: (typeof createFormData)[K]) => {
          if (isBatch) setBatchFormData({ ...batchFormData, [key]: value });
          else setCreateFormData({ ...createFormData, [key]: value });
        };
        return (
          <AdminModal
            title={isBatch ? t("codes.batchCreateTitle") : t("codes.createTitle")}
            onClose={() => (isBatch ? setShowBatchModal(false) : setShowCreateModal(false))}
            busy={isBatch ? batchCreateMutation.isPending : createMutation.isPending}
            submitLabel={isBatch ? t("codes.batchCreate") : t("codes.create")}
            onSubmit={isBatch ? handleCreateBatch : handleCreateSingle}
          >
            <div>
              <label htmlFor="admin-codes-tier" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                {t("codes.tier")}
              </label>
              <AdminSelect
                id="admin-codes-tier"
                fullWidth
                value={form.tier}
                onChange={(e) => updateField("tier", e.target.value)}
                className="text-[hsl(var(--text-primary))]"
              >
                {renderTierOptions(form.tier)}
              </AdminSelect>
            </div>
            <div>
              <label htmlFor="admin-codes-duration" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                {t("codes.duration")}
              </label>
              <input
                id="admin-codes-duration"
                type="number"
                min={1}
                value={form.duration_days}
                onChange={(e) => updateField("duration_days", parseInt(e.target.value) || 30)}
                className={ADMIN_INPUT_CLASS}
              />
            </div>
            {isBatch && (
              <div>
                <label htmlFor="admin-codes-batchCount" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                  {t("codes.batchCount")}
                </label>
                <input
                  id="admin-codes-batchCount"
                  type="number"
                  min={1}
                  max={100}
                  value={batchFormData.count}
                  onChange={(e) => setBatchFormData({ ...batchFormData, count: parseInt(e.target.value) || 10 })}
                  className={ADMIN_INPUT_CLASS}
                />
              </div>
            )}
            <div>
              <label htmlFor="admin-codes-type" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                {t("codes.type")}
              </label>
              <AdminSelect
                id="admin-codes-type"
                fullWidth
                value={form.code_type}
                onChange={(e) => updateField("code_type", e.target.value as CodeType)}
                className="text-[hsl(var(--text-primary))]"
              >
                <option value="single_use">{t("codes.typeSingle")}</option>
                <option value="multi_use">{t("codes.typeMulti")}</option>
              </AdminSelect>
            </div>
            {form.code_type === "multi_use" && (
              <div>
                <label htmlFor={isBatch ? "batch-max-uses" : "code-max-uses"} className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                  {isBatch ? t("codes.maxUsesPerCode") : t("codes.maxUses")}
                </label>
                <input
                  id={isBatch ? "batch-max-uses" : "code-max-uses"}
                  type="number"
                  min={1}
                  value={form.max_uses}
                  onChange={(e) => updateField("max_uses", Math.max(1, parseInt(e.target.value) || 1))}
                  className={ADMIN_INPUT_CLASS}
                />
                <p className="mt-1 text-xs text-[hsl(var(--text-secondary))]">{t("codes.maxUsesHint")}</p>
              </div>
            )}
            <div>
              <label htmlFor="admin-codes-notes" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
                {t("codes.notes")}
              </label>
              <textarea
                id="admin-codes-notes"
                value={form.notes}
                onChange={(e) => updateField("notes", e.target.value)}
                rows={2}
                className="w-full px-3 py-2.5 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg focus:outline-none focus:ring-2 focus:ring-[hsl(var(--accent-primary))] text-[hsl(var(--text-primary))] resize-none"
                placeholder={t("codes.notesPlaceholder")}
              />
            </div>
          </AdminModal>
        );
      })()}

      {/* Batch result: the only place the new codes are shown in full */}
      {batchResult && (
        <AdminModal
          title={t("codes.batchResultTitle", { count: batchResult.codes.length })}
          titleId="batch-result-title"
          onClose={() => setBatchResult(null)}
          size="lg"
          bodyClassName="px-4 sm:px-6 py-4 space-y-2"
          footer={
            <>
              <button
                onClick={handleDownloadCsv}
                className="w-full sm:w-auto flex items-center justify-center gap-2 px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] transition-all text-sm text-[hsl(var(--text-primary))]"
              >
                <Download size={16} />
                {t("codes.downloadCsv")}
              </button>
              <button
                onClick={handleCopyAll}
                className="w-full sm:w-auto flex items-center justify-center gap-2 px-4 py-2.5 min-h-11 bg-[hsl(var(--accent-primary))] text-white rounded-lg hover:opacity-90 transition-all text-sm"
              >
                <Copy size={16} />
                {t("codes.copyAll")}
              </button>
            </>
          }
        >
          <p className="text-sm text-[hsl(var(--text-secondary))]">
            {tierLabel(batchResult.tier)} · {batchResult.duration_days}{t("codes.days")} ·{" "}
            {batchResult.code_type === "multi_use"
              ? t("codes.multiUseSummary", { count: batchResult.max_uses })
              : t("codes.typeSingle")}
          </p>
          <textarea
            readOnly
            aria-label={t("codes.batchResultTitle", { count: batchResult.codes.length })}
            value={batchResult.codes.join("\n")}
            rows={Math.min(12, Math.max(4, batchResult.codes.length))}
            className="w-full px-3 py-2 font-mono text-sm bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg text-[hsl(var(--text-primary))] resize-none"
          />
        </AdminModal>
      )}

    </div>
  );
};

export default CodeManagement;
