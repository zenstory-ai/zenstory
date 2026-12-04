import React, { useState } from "react";
import { Eye, EyeOff } from "lucide-react";
import { useTranslation } from "react-i18next";
import { LogoMark } from "../Logo";
import { PublicHeader } from "../PublicHeader";
import { authConfig, hasOAuthProviders } from "../../config/auth";

export const GoogleIcon = () => (
  <svg className="w-5 h-5" viewBox="0 0 24 24">
    <path fill="currentColor" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" />
    <path fill="currentColor" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
    <path fill="currentColor" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
    <path fill="currentColor" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
  </svg>
);

export const AuthPageShell: React.FC<{
  title: React.ReactNode;
  subtitle: React.ReactNode;
  subtitleTestId?: string;
  footer?: React.ReactNode;
  children: React.ReactNode;
}> = ({ title, subtitle, subtitleTestId, footer, children }) => (
  <div className="min-h-screen bg-[hsl(var(--bg-primary))] flex flex-col">
    <PublicHeader variant="auth" maxWidth="max-w-6xl" />
    <div className="flex-1 flex items-center justify-center p-4 sm:p-6">
      <div className="w-full max-w-md">
        <div className="text-center mb-8 sm:mb-10">
          <div className="inline-flex items-center gap-2.5 mb-4">
            <div className="w-12 h-12 rounded-xl bg-[hsl(var(--primary))] flex items-center justify-center shadow-lg">
              <LogoMark className="w-7 h-7 text-[hsl(var(--primary-foreground))]" />
            </div>
          </div>
          <h1 className="text-2xl font-bold text-[hsl(var(--text-primary))] mb-2">{title}</h1>
          <p className="text-[hsl(var(--text-secondary))] text-sm break-words" data-testid={subtitleTestId}>
            {subtitle}
          </p>
        </div>
        <div className="bg-[hsl(var(--bg-secondary))] rounded-2xl p-6 sm:p-8 shadow-lg border border-[hsl(var(--border-color))]">
          {children}
        </div>
        {footer}
      </div>
    </div>
  </div>
);

export const AuthCopyrightFooter: React.FC = () => {
  const { t } = useTranslation(["home"]);
  return (
    <div className="mt-8 text-center">
      <p className="text-[hsl(var(--text-secondary))] text-xs">
        {t("home:footer.copyright", { year: new Date().getFullYear() })}
      </p>
    </div>
  );
};

export const AuthPlanIntentBanner: React.FC<{ title: string; subtitle: string }> = ({ title, subtitle }) => (
  <div className="bg-[hsl(var(--accent-primary)/0.08)] border border-[hsl(var(--accent-primary)/0.22)] rounded-xl p-4 mb-6">
    <p className="text-[hsl(var(--text-primary))] text-sm font-medium">{title}</p>
    <p className="text-[hsl(var(--text-secondary))] text-xs mt-1">{subtitle}</p>
  </div>
);

export const GoogleOAuthSection: React.FC<{
  buttonLabel: string;
  orLabel: string;
  onGoogleClick: () => void;
}> = ({ buttonLabel, orLabel, onGoogleClick }) => {
  if (!hasOAuthProviders()) return null;
  return (
    <>
      <div className="space-y-3 mb-6">
        {authConfig.oauthProviders.google.enabled && (
          <button
            type="button"
            onClick={onGoogleClick}
            className="w-full flex items-center justify-center gap-3 bg-[hsl(var(--bg-tertiary))] hover:bg-[hsl(var(--bg-card))] text-[hsl(var(--text-primary))] font-medium py-3 rounded-xl border border-[hsl(var(--border-color))] transition-colors"
          >
            <GoogleIcon />
            {buttonLabel}
          </button>
        )}
      </div>
      <div className="relative mb-6">
        <div className="absolute inset-0 flex items-center">
          <div className="w-full border-t border-[hsl(var(--border-color))]" />
        </div>
        <div className="relative flex justify-center text-sm">
          <span className="px-3 bg-[hsl(var(--bg-secondary))] text-[hsl(var(--text-secondary))]">{orLabel}</span>
        </div>
      </div>
    </>
  );
};

export interface PasswordInputProps extends Omit<React.InputHTMLAttributes<HTMLInputElement>, "type"> {
  iconSize?: number;
}

export const PasswordInput: React.FC<PasswordInputProps> = ({
  className = "input min-h-11 pr-11",
  disabled,
  iconSize = 16,
  ...inputProps
}) => {
  const { t } = useTranslation(["auth"]);
  const [shown, setShown] = useState(false);
  return (
    <div className="relative">
      <input {...inputProps} type={shown ? "text" : "password"} disabled={disabled} className={className} />
      <button
        type="button"
        onClick={() => setShown((prev) => !prev)}
        disabled={disabled}
        aria-label={shown ? t("auth:register.hidePassword") : t("auth:register.showPassword")}
        aria-pressed={shown}
        className="absolute right-0 top-1/2 -translate-y-1/2 min-h-11 min-w-11 flex items-center justify-center rounded-xl text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)]"
      >
        {shown ? <EyeOff size={iconSize} aria-hidden="true" /> : <Eye size={iconSize} aria-hidden="true" />}
      </button>
    </div>
  );
};
