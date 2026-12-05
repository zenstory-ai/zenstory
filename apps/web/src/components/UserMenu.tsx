import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { LogOut, ChevronDown, Shield, Mail } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../contexts/AuthContext";
import { SUPPORT_EMAIL, SUPPORT_MAILTO } from "../config/support";
import { getUserDisplayName } from "../lib/userDisplayName";
import { DropdownMenu } from "./ui/DropdownMenu";

const AVATAR_COLORS = [
  "#dc2626", "#c2410c", "#b45309", "#4d7c0f", "#047857",
  "#0e7490", "#1d4ed8", "#475569", "#be185d",
];

function getAvatarColor(username: string): string {
  return AVATAR_COLORS[(username.charCodeAt(0) || 0) % AVATAR_COLORS.length];
}

interface UserAvatarProps {
  username: string;
  avatarUrl?: string;
  size?: number;
}

export const UserAvatar: React.FC<UserAvatarProps> = ({ username, avatarUrl, size = 32 }) => {
  const [failedAvatarUrl, setFailedAvatarUrl] = useState<string | null>(null);
  const showImage = Boolean(avatarUrl) && failedAvatarUrl !== avatarUrl;

  return (
    <div
      className="rounded-full flex items-center justify-center font-medium text-white overflow-hidden"
      style={{
        width: size,
        height: size,
        backgroundColor: showImage ? "transparent" : getAvatarColor(username),
        fontSize: size * 0.45,
      }}
    >
      {showImage ? (
        <img
          src={avatarUrl}
          alt={username}
          className="w-full h-full object-cover"
          onError={() => setFailedAvatarUrl(avatarUrl ?? null)}
        />
      ) : (
        username.charAt(0).toUpperCase()
      )}
    </div>
  );
};

const FOCUS_RING =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] focus-visible:ring-offset-2 focus-visible:ring-offset-[hsl(var(--bg-secondary))]";

const UserMenuActions: React.FC<{
  variant: "desktop" | "mobile";
  isSuperuser?: boolean;
  onAdmin: () => void;
  onLogout: () => void;
}> = ({ variant, isSuperuser, onAdmin, onLogout }) => {
  const { t } = useTranslation(["common"]);
  const isMobile = variant === "mobile";
  const iconSize = isMobile ? 18 : 16;
  const itemClass = isMobile
    ? `flex min-h-[44px] items-center gap-3 px-3 py-2.5 hover:bg-[hsl(var(--bg-tertiary))] rounded text-sm text-[hsl(var(--text-primary))] transition-colors text-left w-full ${FOCUS_RING}`
    : `w-full min-h-[44px] px-3 py-2 text-left text-sm text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))] flex items-center gap-2 transition-colors ${FOCUS_RING}`;
  const logoutClass = isMobile
    ? `flex min-h-[44px] items-center gap-3 px-3 py-2.5 text-[hsl(var(--error-text))] hover:bg-[hsl(var(--error)/0.1)] rounded text-sm transition-colors text-left w-full ${FOCUS_RING}`
    : `w-full min-h-[44px] px-3 py-2 text-left text-sm text-[hsl(var(--error-text))] hover:bg-[hsl(var(--error)/0.1)] flex items-center gap-2 transition-colors ${FOCUS_RING}`;

  return (
    <>
      {isSuperuser && (
        <button type="button" onClick={onAdmin} className={itemClass}>
          <Shield size={iconSize} />
          <span>{t("userMenu.adminPanel")}</span>
        </button>
      )}
      <a
        href={SUPPORT_MAILTO}
        aria-label={`${t("common:userMenu.contactSupportAria", "发邮件给客服")} ${SUPPORT_EMAIL}`}
        className={itemClass}
        data-testid={isMobile ? "contact-support-link-mobile" : "contact-support-link"}
      >
        <Mail size={iconSize} />
        <span className="flex flex-col min-w-0">
          <span>{t("common:userMenu.contactSupport", "联系客服")}</span>
          <span className="text-xs text-[hsl(var(--text-secondary))] truncate">{SUPPORT_EMAIL}</span>
        </span>
      </a>
      <div
        className={isMobile ? "h-px bg-[hsl(var(--separator-color))] mx-2 my-1" : "my-1 border-t border-[hsl(var(--separator-color))]"}
        role={isMobile ? undefined : "separator"}
      />
      <button
        type="button"
        onClick={onLogout}
        className={logoutClass}
        data-testid={isMobile ? undefined : "logout-button"}
      >
        <LogOut size={iconSize} />
        <span>{t("common:userMenu.logout")}</span>
      </button>
    </>
  );
};

export const UserMenu: React.FC = () => {
  const { t } = useTranslation(["common"]);
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  if (!user) return null;
  const displayName = getUserDisplayName(user);

  return (
    <DropdownMenu
      menuClassName="absolute right-0 top-full mt-1 w-56 bg-[hsl(var(--bg-secondary))] border border-[hsl(var(--separator-color))] rounded-lg shadow-lg z-50 overflow-hidden origin-top-right"
      renderTrigger={({ ref, isOpen, toggle }) => (
        <button
          ref={ref}
          type="button"
          onClick={toggle}
          className={`flex min-h-[44px] min-w-[44px] items-center gap-1 px-2 hover:bg-[hsl(var(--bg-tertiary))] rounded transition-colors ${FOCUS_RING}`}
          aria-expanded={isOpen}
          aria-haspopup="true"
          aria-label={isOpen ? t("userMenu.close", "关闭用户菜单") : t("userMenu.open", "打开用户菜单")}
          data-testid="user-menu-button"
        >
          <UserAvatar username={displayName} avatarUrl={user.avatar_url} size={28} />
          <ChevronDown size={14} className={`text-[hsl(var(--text-secondary))] motion-chevron ${isOpen ? "rotate-180" : ""}`} />
        </button>
      )}
    >
      {(close) => (
        <>
          <div className="px-3 py-3 border-b border-[hsl(var(--separator-color))]">
            <div className="flex items-center gap-3">
              <UserAvatar username={displayName} avatarUrl={user.avatar_url} size={40} />
              <div className="flex-1 min-w-0">
                <div className="font-medium text-[hsl(var(--text-primary))] truncate">{displayName}</div>
                <div className="text-xs text-[hsl(var(--text-secondary))] truncate">{user.email}</div>
              </div>
            </div>
          </div>
          <div className="py-1">
            <UserMenuActions
              variant="desktop"
              isSuperuser={user.is_superuser}
              onAdmin={() => { close(); navigate("/admin"); }}
              onLogout={() => { close(); logout(); }}
            />
          </div>
        </>
      )}
    </DropdownMenu>
  );
};

export const UserMenuMobile: React.FC<{ onLogout?: () => void }> = ({ onLogout }) => {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  if (!user) return null;
  const displayName = getUserDisplayName(user);

  return (
    <>
      <div className="flex items-center gap-3 px-3 py-2.5">
        <UserAvatar username={displayName} avatarUrl={user.avatar_url} size={32} />
        <div className="flex-1 min-w-0">
          <div className="font-medium text-sm text-[hsl(var(--text-primary))] truncate">{displayName}</div>
          <div className="text-xs text-[hsl(var(--text-secondary))] truncate">{user.email}</div>
        </div>
      </div>
      <div className="h-px bg-[hsl(var(--separator-color))] mx-2 my-1" />
      <UserMenuActions
        variant="mobile"
        isSuperuser={user.is_superuser}
        onAdmin={() => { onLogout?.(); navigate("/admin"); }}
        onLogout={() => { onLogout?.(); logout(); }}
      />
    </>
  );
};

export default UserMenu;
