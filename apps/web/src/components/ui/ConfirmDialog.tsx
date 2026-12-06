/**
 * @fileoverview ConfirmDialog component - A confirmation dialog for user actions.
 *
 * This module provides a reusable confirmation dialog component that supports
 * multiple variants (danger, warning, info), loading states, and keyboard interactions.
 *
 * Features:
 * - Three variants: danger, warning, info (with matching icons and colors)
 * - Loading state with disabled buttons
 * - ESC key to close (disabled during loading)
 * - Customizable button labels
 * - Async onConfirm support
 *
 * @module components/ui/ConfirmDialog
 */
import React, { useEffect, useRef, useId } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, AlertCircle, Info } from 'lucide-react';
import { Button } from './Button';
import { useDialogInteractions } from './dialogFocus';
import { useAnimatedPresence } from '../../hooks/useAnimatedPresence';

/**
 * Props for the ConfirmDialog component.
 *
 * @interface ConfirmDialogProps
 */
export interface ConfirmDialogProps {
  /**
   * Whether the dialog is open/visible.
   */
  open: boolean;

  /**
   * Callback when the dialog is requested to close (via Cancel or ESC).
   */
  onClose: () => void;

  /**
   * Callback when the user confirms the action.
   * Can be async (returns Promise).
   */
  onConfirm: () => void | Promise<void>;

  /**
   * Title text displayed in the dialog header.
   */
  title: string;

  /**
   * Message text displayed below the title.
   */
  message: string;

  /**
   * Label for the confirm button.
   * @default "Confirm"
   */
  confirmLabel?: string;

  /**
   * Label for the cancel button.
   * @default "Cancel"
   */
  cancelLabel?: string;

  /**
   * Visual variant of the dialog.
   * - 'danger': Red styling, AlertTriangle icon (for destructive actions)
   * - 'warning': Yellow styling, AlertCircle icon (for caution actions)
   * - 'info': Blue styling, Info icon (for informational confirmations)
   * @default 'info'
   */
  variant?: 'danger' | 'warning' | 'info';

  /**
   * Whether the confirm action is in progress.
   * When true, both buttons are disabled and confirm shows a spinner.
   * @default false
   */
  loading?: boolean;

  /**
   * Whether the dialog buttons are disabled.
   * @default false
   */
  disabled?: boolean;
}

/**
 * Get the icon component and color class based on variant.
 *
 * @param variant - The dialog variant
 * @returns Object containing icon component and color class
 */
const getVariantConfig = (variant: ConfirmDialogProps['variant']) => {
  const configs = {
    danger: {
      Icon: AlertTriangle,
      iconBadge: 'bg-[hsl(var(--error)/0.1)] text-[hsl(var(--error-text))]',
      confirmVariant: 'danger' as const,
    },
    warning: {
      Icon: AlertCircle,
      iconBadge: 'bg-[hsl(var(--warning)/0.1)] text-[hsl(var(--warning-text))]',
      confirmVariant: 'primary' as const,
    },
    info: {
      Icon: Info,
      iconBadge: 'bg-[hsl(var(--accent-primary)/0.1)] text-[hsl(var(--accent-primary))]',
      confirmVariant: 'primary' as const,
    },
  };
  return configs[variant || 'info'];
};

/**
 * A confirmation dialog component for user actions.
 *
 * Renders a modal dialog with an icon, title, message, and two buttons
 * (Cancel and Confirm). Supports different variants for different contexts:
 * - Danger: For destructive actions like delete
 * - Warning: For caution-inducing actions
 * - Info: For general confirmations
 *
 * The dialog handles:
 * - ESC key to close (disabled during loading)
 * - Loading state with spinner on confirm button
 * - Disabled state for both buttons
 * - Click outside to close (via modal-overlay)
 *
 * @param props - Component props
 * @param props.open - Whether the dialog is visible
 * @param props.onClose - Callback when dialog closes
 * @param props.onConfirm - Callback when user confirms
 * @param props.title - Dialog title
 * @param props.message - Dialog message
 * @param props.confirmLabel - Confirm button text
 * @param props.cancelLabel - Cancel button text
 * @param props.variant - Visual style variant
 * @param props.loading - Loading state
 * @param props.disabled - Disabled state
 * @returns The rendered confirm dialog component (or null if closed)
 *
 * @example
 * // Danger dialog for delete action
 * <ConfirmDialog
 *   open={showDeleteDialog}
 *   onClose={() => setShowDeleteDialog(false)}
 *   onConfirm={handleDelete}
 *   title="Delete File"
 *   message="Are you sure you want to delete this file? This action cannot be undone."
 *   variant="danger"
 *   confirmLabel="Delete"
 * />
 *
 * @example
 * // Info dialog with loading state
 * <ConfirmDialog
 *   open={showConfirm}
 *   onClose={() => setShowConfirm(false)}
 *   onConfirm={async () => await saveChanges()}
 *   title="Save Changes"
 *   message="Do you want to save your changes before leaving?"
 *   variant="info"
 *   loading={isSaving}
 *   confirmLabel="Save"
 * />
 */
export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  open,
  onClose,
  onConfirm,
  title,
  message,
  confirmLabel,
  cancelLabel,
  variant = 'info',
  loading = false,
  disabled = false,
}) => {
  const { t } = useTranslation(['common']);
  const resolvedConfirmLabel = confirmLabel ?? t('common:confirm', 'Confirm');
  const resolvedCancelLabel = cancelLabel ?? t('common:cancel', 'Cancel');
  const { Icon, iconBadge, confirmVariant } = getVariantConfig(variant);
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const loadingRef = useRef(loading);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    loadingRef.current = loading;
    onCloseRef.current = onClose;
  }, [loading, onClose]);

  useDialogInteractions({
    open,
    dialogRef,
    onEscape: () => {
      if (!loadingRef.current) onCloseRef.current();
    },
  });

  /**
   * Handle confirm button click.
   */
  const handleConfirm = async () => {
    await onConfirm();
  };

  /**
   * Handle overlay click to close.
   * Disabled during loading state.
   */
  const handleOverlayClick = () => {
    if (!loading) {
      onClose();
    }
  };

  const { isMounted, isExiting } = useAnimatedPresence(open, 150);

  if (!isMounted) {
    return null;
  }

  return createPortal(
    <div
      className={`modal-overlay viewport-overlay flex items-center justify-center p-4 ${
        isExiting ? 'motion-backdrop-exit pointer-events-none' : 'motion-backdrop-enter'
      }`}
      onClick={isExiting ? undefined : handleOverlayClick}
      role="presentation"
      aria-hidden={isExiting ? true : undefined}
      inert={isExiting ? true : undefined}
    >
      <div
        ref={dialogRef}
        className={`modal ui-sans-headings w-full max-w-[400px] max-h-[calc(100dvh-2rem)] overflow-y-auto ${
          isExiting ? 'motion-surface-exit pointer-events-none' : 'motion-surface-enter'
        }`}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        tabIndex={-1}
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
      >
        {/* Header with Icon and Title */}
        <div className="mb-4 flex items-center gap-3">
          <div className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${iconBadge}`}>
            <Icon className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="break-words text-lg font-semibold leading-snug text-[hsl(var(--text-primary))]">
              {title}
            </h2>
          </div>
        </div>

        {/* Message */}
        <div className="mb-6">
          <p id={descriptionId} className="break-words text-sm text-[hsl(var(--text-secondary))] leading-relaxed">
            {message}
          </p>
        </div>

        {/* Footer with Buttons */}
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end sm:gap-3">
          <Button
            variant="ghost"
            size="touch"
            className="w-full sm:w-auto"
            onClick={onClose}
            disabled={loading || disabled}
          >
            {resolvedCancelLabel}
          </Button>
          <Button
            variant={confirmVariant}
            size="touch"
            className="w-full sm:w-auto"
            onClick={handleConfirm}
            disabled={loading || disabled}
            isLoading={loading}
          >
            {resolvedConfirmLabel}
          </Button>
        </div>
      </div>
    </div>,
    document.body
  );
};

export default ConfirmDialog;
