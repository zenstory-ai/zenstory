import React from "react";
import { useTranslation } from "react-i18next";
import { ConfirmDialog } from "../ui/ConfirmDialog";

export const ProjectDeleteConfirmDialog: React.FC<{
  open: boolean;
  loading: boolean;
  onClose: () => void;
  onConfirm: () => void | Promise<void>;
  title?: string;
  message?: string;
}> = ({ open, loading, onClose, onConfirm, title, message }) => {
  const { t } = useTranslation(["dashboard", "common"]);
  return (
    <ConfirmDialog
      open={open}
      onClose={onClose}
      onConfirm={onConfirm}
      title={title ?? t("projects.deleteProject")}
      message={message ?? t("projects.deleteConfirm")}
      variant="danger"
      loading={loading}
      confirmLabel={t("common:delete")}
      cancelLabel={t("common:cancel")}
    />
  );
};
