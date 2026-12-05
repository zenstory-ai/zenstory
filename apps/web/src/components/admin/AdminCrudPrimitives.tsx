import React from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Calendar, X } from "lucide-react";
import { Modal } from "../ui/Modal";
import { Button } from "../ui/Button";
import { AdminSelect } from "./AdminSelect";

export const ADMIN_INPUT_CLASS =
  "w-full px-3 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg focus:outline-none focus:ring-2 focus:ring-[hsl(var(--accent-primary))] text-[hsl(var(--text-primary))]";

const STATUS_TONE_CLASSES = {
  success: "bg-[hsl(var(--success)/0.15)] text-[hsl(var(--success-text))]",
  warning: "bg-[hsl(var(--warning)/0.15)] text-[hsl(var(--warning-text))]",
  error: "bg-[hsl(var(--error)/0.15)] text-[hsl(var(--error-text))]",
  accent: "bg-[hsl(var(--accent-primary)/0.15)] text-[var(--admin-accent-text)]",
  neutral: "bg-[hsl(var(--bg-tertiary))] text-[hsl(var(--text-secondary))]",
} as const;

export type AdminStatusTone = keyof typeof STATUS_TONE_CLASSES;

export const AdminStatusBadge: React.FC<{
  tone: AdminStatusTone;
  children: React.ReactNode;
  className?: string;
}> = ({ tone, children, className = "px-2 py-1 rounded text-xs font-medium" }) => (
  <span className={`${className} ${STATUS_TONE_CLASSES[tone]}`}>{children}</span>
);

export interface AdminModalProps {
  open?: boolean;
  title: React.ReactNode;
  ariaLabel?: string;
  titleId?: string;
  onClose: () => void;
  busy?: boolean;
  size?: "sm" | "md" | "lg" | "xl";
  stickyChrome?: boolean;
  hideCloseButton?: boolean;
  headerIcon?: React.ReactNode;
  bodyClassName?: string;
  bodyTabIndex?: number;
  footer?: React.ReactNode;
  cancelLabel?: string;
  submitLabel?: string;
  submitDisabled?: boolean;
  onSubmit?: () => void;
  children: React.ReactNode;
}

export const AdminModal: React.FC<AdminModalProps> = ({
  open = true,
  title,
  ariaLabel,
  titleId,
  onClose,
  busy = false,
  size = "md",
  stickyChrome = false,
  hideCloseButton = false,
  headerIcon,
  bodyClassName = "px-4 sm:px-6 py-4 space-y-4 max-h-[60vh] overflow-y-auto",
  bodyTabIndex,
  footer,
  cancelLabel,
  submitLabel,
  submitDisabled = false,
  onSubmit,
  children,
}) => {
  const { t } = useTranslation(["common"]);
  if (!open) return null;

  const resolvedAriaLabel = ariaLabel ?? (typeof title === "string" ? title : undefined);
  const chromeBg = stickyChrome ? "sticky bg-[hsl(var(--bg-primary))]" : "";

  return (
    <Modal
      open
      ariaLabel={resolvedAriaLabel}
      onClose={onClose}
      closeOnEscape={!busy}
      closeOnBackdropClick={false}
      showCloseButton={false}
      bodyClassName="p-0"
      className="admin-shell rounded-xl!"
      size={size}
    >
      <div
        className={`${chromeBg ? `${chromeBg} top-0` : ""} flex items-center ${
          hideCloseButton ? "gap-3" : "justify-between"
        } px-4 sm:px-6 py-4 border-b border-[hsl(var(--separator-color))] shrink-0`}
      >
        {headerIcon ? (
          <div className="flex items-center gap-3 min-w-0">
            {headerIcon}
            <h2 id={titleId} className="text-lg font-semibold text-[hsl(var(--text-primary))]">
              {title}
            </h2>
          </div>
        ) : (
          <h2 id={titleId} className="text-lg font-semibold text-[hsl(var(--text-primary))]">
            {title}
          </h2>
        )}
        {!hideCloseButton && (
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label={t("common:close")}
            className="p-2.5 touch-target hover:bg-[hsl(var(--bg-tertiary))] rounded transition-colors"
          >
            <X size={20} className="text-[hsl(var(--text-secondary))]" />
          </button>
        )}
      </div>

      <div tabIndex={bodyTabIndex} className={bodyClassName}>
        {children}
      </div>

      {(footer !== undefined || onSubmit) && (
        <div
          className={`${
            chromeBg ? `${chromeBg} bottom-0` : ""
          } flex flex-col-reverse sm:flex-row items-center justify-end gap-2 px-4 sm:px-6 py-4 border-t border-[hsl(var(--separator-color))] shrink-0`}
        >
          {footer ?? (
            <>
              <button
                type="button"
                onClick={onClose}
                disabled={busy}
                className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-sm text-[hsl(var(--text-primary))] disabled:opacity-50"
              >
                {cancelLabel ?? t("common:cancel")}
              </button>
              <button
                type="button"
                onClick={onSubmit}
                disabled={busy || submitDisabled}
                className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--accent-primary))] text-white rounded-lg hover:opacity-90 active:scale-95 transition-all text-sm disabled:opacity-50"
              >
                {busy ? t("common:loading") : submitLabel ?? t("common:save")}
              </button>
            </>
          )}
        </div>
      )}
    </Modal>
  );
};

export const AdminDangerConfirmModal: React.FC<{
  open: boolean;
  title: string;
  message: string;
  targetLabel?: string;
  confirmLabel: string;
  busy?: boolean;
  onClose: () => void;
  onConfirm: () => void;
}> = ({ open, title, message, targetLabel, confirmLabel, busy = false, onClose, onConfirm }) => {
  const { t } = useTranslation(["common"]);
  if (!open) return null;
  return (
    <AdminModal
      open
      title={title}
      onClose={onClose}
      busy={busy}
      hideCloseButton
      headerIcon={<AlertTriangle size={24} className="text-[hsl(var(--error-text))]" />}
      bodyClassName="px-4 sm:px-6 py-4"
      footer={
        <>
          <Button type="button" variant="secondary" size="touch" onClick={onClose} disabled={busy} className="w-full sm:w-auto">
            {t("common:cancel")}
          </Button>
          <Button type="button" variant="danger" size="touch" onClick={onConfirm} disabled={busy} className="w-full sm:w-auto">
            {busy ? t("common:loading") : confirmLabel}
          </Button>
        </>
      }
    >
      <p className="text-[hsl(var(--text-secondary))]">{message}</p>
      {targetLabel && <p className="mt-2 text-sm text-[hsl(var(--text-primary))] font-medium">{targetLabel}</p>}
    </AdminModal>
  );
};

export interface AdminPaginationProps {
  page: number;
  onPageChange: (nextPage: number) => void;
  totalPages?: number;
  total?: number;
  pageSize?: number;
  zeroIndexed?: boolean;
  hasMore?: boolean;
  disabledNext?: boolean;
  disabledPrev?: boolean;
  summaryText?: string;
  pageLabel?: string;
  prevLabel?: string;
  nextLabel?: string;
  alwaysShow?: boolean;
  buttonStyle?: "default" | "compact";
}

export const AdminPagination: React.FC<AdminPaginationProps> = ({
  page,
  onPageChange,
  totalPages,
  total,
  pageSize,
  zeroIndexed = false,
  hasMore,
  disabledNext = false,
  disabledPrev = false,
  summaryText,
  pageLabel,
  prevLabel,
  nextLabel,
  alwaysShow = false,
  buttonStyle = "default",
}) => {
  const { t } = useTranslation(["common"]);
  const minPage = zeroIndexed ? 0 : 1;
  const displayPage = zeroIndexed ? page + 1 : page;
  const isBounded = typeof totalPages === "number";

  if (isBounded && !alwaysShow && totalPages <= 1) return null;

  const canPrev = page > minPage && !disabledPrev;
  const canNext = (isBounded ? displayPage < totalPages : Boolean(hasMore)) && !disabledNext;

  const resolvedSummary = (() => {
    if (summaryText !== undefined) return summaryText;
    if (typeof total !== "number" || typeof pageSize !== "number") return "";
    const rawFrom = (displayPage - 1) * pageSize + 1;
    const from = total === 0 || rawFrom > total ? 0 : rawFrom;
    const to = from === 0 ? 0 : Math.min(displayPage * pageSize, total);
    return t("common:showing", { from, to, total });
  })();

  const resolvedPageText = pageLabel ?? (isBounded ? `${displayPage} / ${totalPages}` : String(displayPage));

  if (buttonStyle === "compact") {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-[hsl(var(--text-secondary))]">
        <span>{resolvedSummary}</span>
        <div className="flex items-center gap-3">
          <Button type="button" variant="secondary" size="touch" disabled={!canPrev} onClick={() => onPageChange(Math.max(minPage, page - 1))}>
            {prevLabel ?? t("common:previous")}
          </Button>
          <span>{resolvedPageText}</span>
          <Button
            type="button"
            variant="secondary"
            size="touch"
            disabled={!canNext}
            onClick={() => onPageChange(isBounded ? Math.min(zeroIndexed ? totalPages - 1 : totalPages, page + 1) : page + 1)}
          >
            {nextLabel ?? t("common:next")}
          </Button>
        </div>
      </div>
    );
  }

  const btnClass =
    "flex-1 sm:flex-none px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 disabled:opacity-50 disabled:cursor-not-allowed transition-all text-sm";

  return (
    <div className="flex flex-col sm:flex-row items-center justify-between gap-4">
      <div className="text-sm text-[hsl(var(--text-secondary))] text-center sm:text-left">{resolvedSummary}</div>
      <div className="flex items-center gap-2 w-full sm:w-auto">
        <button type="button" onClick={() => onPageChange(Math.max(minPage, page - 1))} disabled={!canPrev} className={btnClass}>
          {prevLabel ?? t("common:previous")}
        </button>
        <span className="text-sm text-[hsl(var(--text-primary))] hidden sm:inline">{resolvedPageText}</span>
        <button
          type="button"
          onClick={() => onPageChange(isBounded ? Math.min(zeroIndexed ? totalPages - 1 : totalPages, page + 1) : page + 1)}
          disabled={!canNext}
          className={btnClass}
        >
          {nextLabel ?? t("common:next")}
        </button>
      </div>
    </div>
  );
};

export interface AdminColumn<T> {
  key: string;
  header: React.ReactNode;
  headerClassName?: string;
  cellClassName?: string;
  render: (row: T) => React.ReactNode;
}

export function AdminDataTable<T>({
  rows,
  rowKey,
  columns,
  renderMobileCard,
  tableClassName = "w-full",
  rowClassName = "border-b border-[hsl(var(--separator-color))] hover:bg-[hsl(var(--bg-tertiary))]",
  tableRegionLabel,
}: {
  rows: T[];
  rowKey: (row: T) => string;
  columns: AdminColumn<T>[];
  renderMobileCard: (row: T) => React.ReactNode;
  tableClassName?: string;
  rowClassName?: string;
  tableRegionLabel?: string;
}) {
  return (
    <>
      <div className="space-y-3 lg:hidden">
        {rows.map((row) => (
          <React.Fragment key={rowKey(row)}>{renderMobileCard(row)}</React.Fragment>
        ))}
      </div>
      <div className="hidden lg:block admin-table-shell">
        <div
          className="overflow-x-auto"
          tabIndex={tableRegionLabel ? 0 : undefined}
          role={tableRegionLabel ? "region" : undefined}
          aria-label={tableRegionLabel}
        >
          <table className={tableClassName}>
            <thead>
              <tr className="border-b border-[hsl(var(--separator-color))]">
                {columns.map((col) => (
                  <th
                    key={col.key}
                    className={col.headerClassName ?? "px-4 py-3 text-left text-sm font-semibold text-[hsl(var(--text-primary))]"}
                  >
                    {col.header}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={rowKey(row)} className={rowClassName}>
                  {columns.map((col) => (
                    <td key={col.key} className={col.cellClassName ?? "px-4 py-3 text-sm"}>
                      {col.render(row)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

export interface SubscriptionEditFormState {
  plan_name: string;
  duration_days: number;
  status: string;
}

export const SubscriptionEditFormFields: React.FC<{
  form: SubscriptionEditFormState;
  onChange: (next: SubscriptionEditFormState) => void;
  planOptions: Array<{ value: string; label: string }>;
  showCalendarIcon?: boolean;
  idPrefix?: string;
}> = ({ form, onChange, planOptions, showCalendarIcon = false, idPrefix = "admin-subscriptions" }) => {
  const { t } = useTranslation(["admin"]);
  return (
    <>
      <div>
        <label htmlFor={`${idPrefix}-plan`} className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
          {t("subscriptions.plan")}
        </label>
        <AdminSelect
          id={`${idPrefix}-plan`}
          fullWidth
          value={form.plan_name}
          onChange={(e) => onChange({ ...form, plan_name: e.target.value })}
          className="text-[hsl(var(--text-primary))]"
        >
          {planOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </AdminSelect>
      </div>
      <div>
        <label htmlFor={`${idPrefix}-duration`} className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
          {showCalendarIcon ? (
            <span className="inline-flex items-center gap-2">
              <Calendar size={16} />
              {t("subscriptions.extendDuration")}
            </span>
          ) : (
            t("subscriptions.extendDuration")
          )}
        </label>
        <input
          id={`${idPrefix}-duration`}
          type="number"
          min={0}
          value={form.duration_days}
          onChange={(e) => onChange({ ...form, duration_days: Math.max(0, Number.parseInt(e.target.value, 10) || 0) })}
          className={ADMIN_INPUT_CLASS}
        />
        <p className="text-xs text-[hsl(var(--text-secondary))] mt-1">
          {t("subscriptions.extendHint")} {t("subscriptions.extendHintOptional", "只改状态时填 0。")}
        </p>
      </div>
      <div>
        <label htmlFor={`${idPrefix}-status`} className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
          {t("subscriptions.status")}
        </label>
        <AdminSelect
          id={`${idPrefix}-status`}
          fullWidth
          value={form.status}
          onChange={(e) => onChange({ ...form, status: e.target.value })}
          className="text-[hsl(var(--text-primary))]"
        >
          <option value="active">{t("subscriptions.statusActive")}</option>
          <option value="expired">{t("subscriptions.statusPastDue")}</option>
          <option value="cancelled">{t("subscriptions.statusCanceled")}</option>
        </AdminSelect>
      </div>
    </>
  );
};
