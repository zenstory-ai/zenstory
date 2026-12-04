import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "@tanstack/react-query";
import { Eye, RotateCcw } from "lucide-react";
import {
  AdminDataTable,
  AdminModal,
  AdminPageState,
  AdminPagination,
  AdminSelect,
} from "../../components/admin";
import { adminApi, type AuditLog } from "../../lib/adminApi";
import { formatAdminDateTime } from "../../lib/dateUtils";
import {
  AUDIT_ACTIONS,
  AUDIT_ACTIONS_BY_RESOURCE,
  AUDIT_RESOURCE_TYPES,
  auditActionLabel,
  auditActionTone,
  auditResourceLabel,
} from "../../lib/adminAuditLabels";
import { AdminUserLink } from "../../components/admin/AdminUserLink";

const ACTION_TONE_CLASSES = {
  create: "bg-[hsl(var(--success)/0.15)] text-[hsl(var(--success-text))]",
  remove: "bg-[hsl(var(--error)/0.15)] text-[hsl(var(--error-text))]",
  change: "bg-[hsl(var(--accent-primary)/0.15)] text-[var(--admin-accent-text)]",
  neutral: "bg-[hsl(var(--bg-tertiary))] text-[hsl(var(--text-secondary))]",
} as const;

const getActionColor = (action: string): string => ACTION_TONE_CLASSES[auditActionTone(action)];

// Resource types whose resource_id is a user id, so it can link to the user page.
const USER_RESOURCE_TYPES = new Set(["user", "subscription", "points"]);

const ResourceIdCell: React.FC<{ log: AuditLog }> = ({ log }) => {
  if (!log.resource_id) return <>-</>;
  if (USER_RESOURCE_TYPES.has(log.resource_type)) {
    return <AdminUserLink userId={log.resource_id}>{log.resource_id}</AdminUserLink>;
  }
  return <>{log.resource_id}</>;
};

// Mobile card component for audit logs
const AuditLogCard: React.FC<{
  log: AuditLog;
  onViewDetails: (log: AuditLog) => void;
  t: (key: string, options?: Record<string, unknown>) => string;
  formatDate: (dateStr: string) => string;
}> = ({ log, onViewDetails, t, formatDate }) => {
  return (
    <div className="admin-surface p-4 space-y-3">
      <div className="flex items-center justify-between">
        <span className="font-medium text-[hsl(var(--text-primary))]">
          <AdminUserLink userId={log.admin_id}>{log.admin_name}</AdminUserLink>
        </span>
        <span className="text-xs text-[hsl(var(--text-secondary))]">
          {formatDate(log.created_at)}
        </span>
      </div>
      <div className="flex flex-wrap gap-2">
        <span className={`px-2 py-1 rounded text-xs font-medium ${getActionColor(log.action)}`}>
          {auditActionLabel(t, log.action)}
        </span>
        <span className="px-2 py-1 rounded text-xs font-medium bg-[hsl(var(--bg-tertiary))] text-[hsl(var(--text-secondary))]">
          {auditResourceLabel(t, log.resource_type)}
        </span>
      </div>
      <div className="text-sm text-[hsl(var(--text-secondary))]">
        <span>{t("auditLogs.resourceId")}: </span>
        <span className="font-mono text-[hsl(var(--text-primary))]"><ResourceIdCell log={log} /></span>
      </div>
      <div className="flex justify-end pt-2 border-t border-[hsl(var(--separator-color))]">
        <button
          onClick={() => onViewDetails(log)}
          className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] transition-colors"
        >
          <Eye size={14} />
          <span>{t("auditLogs.viewDetails")}</span>
        </button>
      </div>
    </div>
  );
};

// Detail modal component
const DetailModal: React.FC<{
  log: AuditLog | null;
  onClose: () => void;
  t: (key: string, options?: Record<string, unknown>) => string;
  formatDate: (dateStr: string) => string;
}> = ({ log, onClose, t, formatDate }) => {
  if (!log) return null;

  return (
    <AdminModal
      title={t("auditLogs.detailTitle")}
      onClose={onClose}
      size="lg"
      bodyTabIndex={0}
      bodyClassName="px-4 sm:px-6 py-4 space-y-4 overflow-y-auto flex-1"
      footer={
        <button
          onClick={onClose}
          className="px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-sm"
        >
          {t("common:close")}
        </button>
      }
    >
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.admin")}</label>
          <p className="text-[hsl(var(--text-primary))]">{log.admin_name}</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.timestamp")}</label>
          <p className="text-[hsl(var(--text-primary))]">{formatDate(log.created_at)}</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.action")}</label>
          <span className={`inline-block px-2 py-1 rounded text-xs font-medium ${getActionColor(log.action)}`}>
            {auditActionLabel(t, log.action)}
          </span>
        </div>
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.resourceType")}</label>
          <p className="text-[hsl(var(--text-primary))]">{auditResourceLabel(t, log.resource_type)}</p>
        </div>
      </div>
      <div>
        <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.resourceId")}</label>
        <p className="font-mono text-sm text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-secondary))] px-3 py-2 rounded">
          <ResourceIdCell log={log} />
        </p>
      </div>
      {log.old_value && Object.keys(log.old_value).length > 0 && (
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.oldValue")}</label>
          <pre className="text-sm text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-secondary))] px-3 py-2 rounded overflow-x-auto whitespace-pre-wrap break-words">
            {JSON.stringify(log.old_value, null, 2)}
          </pre>
        </div>
      )}
      {log.new_value && Object.keys(log.new_value).length > 0 && (
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.newValue")}</label>
          <pre className="text-sm text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-secondary))] px-3 py-2 rounded overflow-x-auto whitespace-pre-wrap break-words">
            {JSON.stringify(log.new_value, null, 2)}
          </pre>
        </div>
      )}
      {log.ip_address && (
        <div>
          <label className="block text-sm font-medium text-[hsl(var(--text-secondary))] mb-1">{t("auditLogs.ipAddress")}</label>
          <p className="font-mono text-sm text-[hsl(var(--text-primary))] bg-[hsl(var(--bg-secondary))] px-3 py-2 rounded">
            {log.ip_address}
          </p>
        </div>
      )}
    </AdminModal>
  );
};

export const AuditLogPage: React.FC = () => {
  const { t } = useTranslation(["admin", "common"]);
  const [page, setPage] = useState(1);
  const [resourceTypeFilter, setResourceTypeFilter] = useState<string>("");
  const [actionFilter, setActionFilter] = useState<string>("");
  const [selectedLog, setSelectedLog] = useState<AuditLog | null>(null);
  const pageSize = 20;

  // Fetch audit logs
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["admin", "audit-logs", page, resourceTypeFilter, actionFilter],
    queryFn: () =>
      adminApi.getAuditLogs({
        page,
        page_size: pageSize,
        resource_type: resourceTypeFilter || undefined,
        action: actionFilter || undefined,
      }),
    staleTime: 30 * 1000,
  });

  const logs = data?.items ?? [];
  const hasMore = page * pageSize < (data?.total ?? 0);
  const queryErrorText = error instanceof Error && error.message
    ? error.message
    : t("common:error");

  const formatDate = (dateStr: string) => formatAdminDateTime(dateStr, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });

  const handleViewDetails = (log: AuditLog) => {
    setSelectedLog(log);
  };

  const resourceTypeOptions = [
    { value: "", label: t("auditLogs.allResourceTypes") },
    ...AUDIT_RESOURCE_TYPES.map((type) => ({ value: type, label: auditResourceLabel(t, type) })),
  ];

  // Once a resource type is picked, only its actions are offered.
  const visibleActions = resourceTypeFilter
    ? AUDIT_ACTIONS_BY_RESOURCE[resourceTypeFilter] ?? []
    : AUDIT_ACTIONS;
  const actionOptions = [
    { value: "", label: t("auditLogs.allActions") },
    ...visibleActions.map((action) => ({ value: action, label: auditActionLabel(t, action) })),
  ];

  return (
    <div className="admin-page admin-page-fluid">
      <h1 className="admin-page-title">
        {t("auditLogs.title")}
      </h1>

      {/* Filters */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
        <AdminSelect
          aria-label={t("auditLogs.resourceType")}
          value={resourceTypeFilter}
          onChange={(e) => {
            const nextType = e.target.value;
            setResourceTypeFilter(nextType);
            if (nextType && actionFilter && !(AUDIT_ACTIONS_BY_RESOURCE[nextType] ?? []).includes(actionFilter)) {
              setActionFilter("");
            }
            setPage(1);
          }}
          className="text-[hsl(var(--text-primary))]"
        >
          {resourceTypeOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </AdminSelect>
        <AdminSelect
          aria-label={t("auditLogs.action")}
          value={actionFilter}
          onChange={(e) => {
            setActionFilter(e.target.value);
            setPage(1);
          }}
          className="text-[hsl(var(--text-primary))]"
        >
          {actionOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </AdminSelect>
        {(resourceTypeFilter || actionFilter) && (
          <button
            onClick={() => {
              setResourceTypeFilter("");
              setActionFilter("");
              setPage(1);
            }}
            className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-[hsl(var(--text-primary))] flex items-center justify-center gap-2"
          >
            <RotateCcw size={16} />
            {t("common:reset")}
          </button>
        )}
      </div>

      {/* Audit logs table/cards */}
      <AdminPageState
        isLoading={isLoading}
        isFetching={isFetching}
        isError={isError}
        isEmpty={logs.length === 0}
        loadingText={t("common:loading")}
        errorText={queryErrorText}
        emptyText={t("common:noData")}
        retryText={t("common:retry")}
        onRetry={() => {
          void refetch();
        }}
      >
        <AdminDataTable
          rows={logs}
          rowKey={(log) => log.id}
          renderMobileCard={(log) => (
            <AuditLogCard log={log} onViewDetails={handleViewDetails} t={t} formatDate={formatDate} />
          )}
          columns={[
            {
              key: "admin",
              header: t("auditLogs.admin"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (log) => <AdminUserLink userId={log.admin_id}>{log.admin_name}</AdminUserLink>,
            },
            {
              key: "action",
              header: t("auditLogs.action"),
              render: (log) => (
                <span className={`px-2 py-1 rounded text-xs font-medium ${getActionColor(log.action)}`}>
                  {auditActionLabel(t, log.action)}
                </span>
              ),
            },
            {
              key: "resourceType",
              header: t("auditLogs.resourceType"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (log) => auditResourceLabel(t, log.resource_type),
            },
            {
              key: "resourceId",
              header: t("auditLogs.resourceId"),
              cellClassName: "px-4 py-3 text-sm font-mono text-[hsl(var(--text-primary))]",
              render: (log) => <ResourceIdCell log={log} />,
            },
            {
              key: "timestamp",
              header: t("auditLogs.timestamp"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-secondary))]",
              render: (log) => formatDate(log.created_at),
            },
            {
              key: "actions",
              header: t("auditLogs.actions"),
              render: (log) => (
                <button
                  onClick={() => handleViewDetails(log)}
                  className="p-1.5 hover:bg-[hsl(var(--bg-tertiary))] rounded transition-colors"
                  title={t("auditLogs.viewDetails")}
                >
                  <Eye size={16} className="text-[hsl(var(--text-secondary))]" />
                </button>
              ),
            },
          ]}
        />
      </AdminPageState>

      <AdminPagination
        page={page}
        hasMore={hasMore}
        disabledNext={!hasMore || isFetching || isError}
        summaryText={t("auditLogs.pageInfo", { page })}
        onPageChange={setPage}
      />

      {/* Detail Modal */}
      <DetailModal
        log={selectedLog}
        onClose={() => setSelectedLog(null)}
        t={t}
        formatDate={formatDate}
      />

    </div>
  );
};

export default AuditLogPage;
