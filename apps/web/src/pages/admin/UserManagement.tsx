import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Search, Edit, UserX, RotateCcw } from "lucide-react";
import { adminApi } from "../../lib/adminApi";
import type { User, UserUpdateRequest } from "../../types/admin";
import {
  ADMIN_INPUT_CLASS,
  AdminDangerConfirmModal,
  AdminDataTable,
  AdminModal,
  AdminPageState,
  AdminPagination,
  AdminStatusBadge,
  UserCard,
  TouchCheckbox,
} from "../../components/admin";
import { AdminUserLink } from "../../components/admin/AdminUserLink";
import { formatAdminDateTime } from "../../lib/dateUtils";
import { toast } from "../../lib/toast";
import { useAuth } from "../../contexts/AuthContext";
import { IconButton } from "../../components/ui/IconButton";

export const UserManagement: React.FC = () => {
  const { t } = useTranslation(["admin", "common"]);
  const queryClient = useQueryClient();
  const { user: currentUser } = useAuth();
  const [page, setPage] = useState(0);
  const [search, setSearch] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [editingUser, setEditingUser] = useState<User | null>(null);
  const [deactivatingUser, setDeactivatingUser] = useState<User | null>(null);
  const [formData, setFormData] = useState<UserUpdateRequest>({
    username: "",
    email: "",
    is_active: true,
    is_superuser: false,
  });
  const pageSize = 20;

  // 获取用户列表
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["admin", "users", page, search],
    queryFn: () => adminApi.getUsers(page * pageSize, pageSize, search || undefined),
    staleTime: 30 * 1000,
  });

  // 更新用户 mutation
  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: string; data: UserUpdateRequest }) =>
      adminApi.updateUser(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin", "users"] });
      queryClient.invalidateQueries({ queryKey: ["admin", "users", "stats"] });
      setEditingUser(null);
      toast.success(t("users.editUserSuccess"));
    },
    onError: () => {
      toast.error(t("users.editUserFailed"));
    },
  });

  // 停用用户 mutation（DELETE /users/:id 只把 is_active 置为 false，可在编辑里恢复）
  const deactivateMutation = useMutation({
    mutationFn: (id: string) => adminApi.deleteUser(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin", "users"] });
      queryClient.invalidateQueries({ queryKey: ["admin", "users", "stats"] });
      setDeactivatingUser(null);
      toast.success(t("users.deactivateSuccess"));
    },
    onError: () => {
      toast.error(t("users.deactivateFailed"));
    },
  });

  // Self and already-inactive accounts have nothing to deactivate.
  const canDeactivate = (user: User) => user.is_active && user.id !== currentUser?.id;

  const users = data?.users ?? [];
  const queryErrorText = error instanceof Error && error.message
    ? error.message
    : t("common:error");
  // total is the count of all users matching the search. It is only null while an
  // older API (bare array) is still deployed; then the page count is estimated.
  const reportedTotal = data?.total ?? null;
  const total = reportedTotal ?? page * pageSize + users.length;
  const totalPages = reportedTotal !== null
    ? Math.max(1, Math.ceil(reportedTotal / pageSize))
    : users.length === pageSize ? page + 2 : page + 1;

  const handleSearch = () => {
    setSearch(searchInput);
    setPage(0);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      handleSearch();
    }
  };

  const handleEditClick = (user: User) => {
    setEditingUser(user);
    setFormData({
      username: user.username,
      email: user.email,
      is_active: user.is_active,
      is_superuser: user.is_superuser,
    });
  };

  const handleDeactivateClick = (user: User) => {
    setDeactivatingUser(user);
  };

  const handleSave = () => {
    if (!editingUser) return;
    updateMutation.mutate({ id: editingUser.id, data: formData });
  };

  const handleDeactivateConfirm = () => {
    if (!deactivatingUser) return;
    deactivateMutation.mutate(deactivatingUser.id);
  };

  const formatDate = (dateStr: string) => formatAdminDateTime(dateStr);

  return (
    <div className="admin-page admin-page-fluid">
      <h1 className="admin-page-title">
        {t("users.title")}
      </h1>

      {/* 搜索框 */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
        <div className="flex-1 relative">
          <Search
            className="absolute left-3 top-1/2 -translate-y-1/2 text-[hsl(var(--text-secondary))]"
            size={18}
          />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={t("users.search")}
            className="w-full pl-10 pr-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg focus:outline-none focus:ring-2 focus:ring-[hsl(var(--accent-primary))] text-[hsl(var(--text-primary))] placeholder-[hsl(var(--text-secondary))]"
          />
        </div>
        <button
          onClick={handleSearch}
          className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--accent-primary))] text-white rounded-lg hover:opacity-90 active:scale-95 transition-all"
        >
          {t("common:search")}
        </button>
        {(search || searchInput) && (
          <button
            onClick={() => {
              setSearch("");
              setSearchInput("");
              setPage(0);
            }}
            className="w-full sm:w-auto px-4 py-2.5 min-h-11 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg hover:bg-[hsl(var(--bg-tertiary))] active:scale-95 transition-all text-[hsl(var(--text-primary))] flex items-center justify-center gap-2"
          >
            <RotateCcw size={16} />
            {t("common:reset")}
          </button>
        )}
      </div>

      {/* 用户表格 */}
      <AdminPageState
        isLoading={isLoading}
        isFetching={isFetching}
        isError={isError}
        isEmpty={users.length === 0}
        loadingText={t("common:loading")}
        errorText={queryErrorText}
        emptyText={t("common:noData")}
        retryText={t("common:retry")}
        onRetry={() => {
          void refetch();
        }}
      >
        <AdminDataTable
          rows={users}
          rowKey={(user) => user.id}
          tableClassName="w-full min-w-[880px]"
          renderMobileCard={(user) => (
            <UserCard
              user={user}
              onEdit={handleEditClick}
              onDeactivate={canDeactivate(user) ? handleDeactivateClick : undefined}
              t={t}
            />
          )}
          columns={[
            {
              key: "username",
              header: t("users.username"),
              cellClassName: "min-w-44 max-w-60 break-words px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (user) => <AdminUserLink userId={user.id}>{user.username}</AdminUserLink>,
            },
            {
              key: "email",
              header: t("users.email"),
              cellClassName: "min-w-60 max-w-80 break-words px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (user) => user.email,
            },
            {
              key: "isActive",
              header: t("users.isActive"),
              render: (user) => (
                <AdminStatusBadge tone={user.is_active ? "success" : "neutral"}>
                  {user.is_active ? t("users.active") : t("users.inactive")}
                </AdminStatusBadge>
              ),
            },
            {
              key: "isSuperuser",
              header: t("users.isSuperuser"),
              cellClassName: "px-4 py-3 text-sm text-[hsl(var(--text-primary))]",
              render: (user) => (user.is_superuser ? t("users.yes") : t("users.no")),
            },
            {
              key: "createdAt",
              header: t("users.createdAt"),
              cellClassName: "whitespace-nowrap px-4 py-3 text-sm text-[hsl(var(--text-secondary))]",
              render: (user) => formatDate(user.created_at),
            },
            {
              key: "actions",
              header: t("users.actions"),
              render: (user) => (
                <div className="flex items-center gap-2">
                  <IconButton
                    onClick={() => handleEditClick(user)}
                    label={t("users.edit")}
                    icon={<Edit size={16} />}
                  />
                  {canDeactivate(user) && (
                    <IconButton
                      onClick={() => handleDeactivateClick(user)}
                      label={t("users.deactivate")}
                      tone="danger"
                      icon={<UserX size={16} />}
                    />
                  )}
                </div>
              ),
            },
          ]}
        />
      </AdminPageState>

      {/* 分页 */}
      <AdminPagination
        page={page}
        totalPages={totalPages}
        total={total}
        pageSize={pageSize}
        zeroIndexed
        onPageChange={setPage}
      />

      {/* 编辑对话框 */}
      {editingUser && (
        <AdminModal
          title={t("users.editUser")}
          onClose={() => setEditingUser(null)}
          busy={updateMutation.isPending}
          onSubmit={handleSave}
        >
          <div>
            <label htmlFor="admin-users-username" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
              {t("users.username")}
            </label>
            <input
              id="admin-users-username"
              type="text"
              value={formData.username}
              onChange={(e) => setFormData({ ...formData, username: e.target.value })}
              className={ADMIN_INPUT_CLASS}
            />
          </div>

          <div>
            <label htmlFor="admin-users-email" className="block text-sm font-medium text-[hsl(var(--text-primary))] mb-1">
              {t("users.email")}
            </label>
            <input
              id="admin-users-email"
              type="email"
              value={formData.email}
              onChange={(e) => setFormData({ ...formData, email: e.target.value })}
              className={ADMIN_INPUT_CLASS}
            />
          </div>

          <div className="space-y-3">
            <TouchCheckbox
              checked={formData.is_active ?? false}
              disabled={editingUser.id === currentUser?.id || updateMutation.isPending}
              onChange={(checked) => setFormData({ ...formData, is_active: checked })}
              label={t("users.isActive")}
            />
            <TouchCheckbox
              checked={formData.is_superuser ?? false}
              disabled={editingUser.id === currentUser?.id || updateMutation.isPending}
              onChange={(checked) => setFormData({ ...formData, is_superuser: checked })}
              label={t("users.isSuperuser")}
            />
          </div>
        </AdminModal>
      )}

      {/* 停用确认对话框 */}
      <AdminDangerConfirmModal
        open={Boolean(deactivatingUser)}
        title={t("users.deactivate")}
        message={t("users.deactivateConfirm")}
        targetLabel={deactivatingUser ? `${deactivatingUser.username} (${deactivatingUser.email})` : undefined}
        confirmLabel={t("users.confirmDeactivate")}
        busy={deactivateMutation.isPending}
        onClose={() => setDeactivatingUser(null)}
        onConfirm={handleDeactivateConfirm}
      />

    </div>
  );
};

export default UserManagement;
