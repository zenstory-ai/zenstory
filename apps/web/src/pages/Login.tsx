import React, { useState } from "react";
import { useNavigate, useLocation, Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../contexts/AuthContext";
import { projectApi } from "../lib/api";
import { authConfig } from "../config/auth";
import { Button } from "../components/ui/Button";
import {
  AuthCopyrightFooter,
  AuthPageShell,
  AuthPlanIntentBanner,
  GoogleOAuthSection,
  PasswordInput,
} from "../components/auth/AuthPageShell";
import { LOGIN_ATTEMPT_KEY, normalizePlanIntent, ownedReturnTarget, planIntentBillingPath, saveOAuthReturnTarget, type LoginAttempt } from "../lib/authFlow";
import { handleSsoRedirect } from '../lib/ssoRedirect';
import { ApiError, resolveOwnedAuthSession } from '../lib/apiClient';

export const Login: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  // Registration or password reset hands over the address so the user only types their password.
  const [initialHandedIdentifier] = useState(() => {
    const handed = (location.state as { identifier?: unknown } | null)?.identifier;
    return typeof handed === "string" ? handed : "";
  });
  const [identifier, setIdentifier] = useState(initialHandedIdentifier);
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  // Set when the password was right but the email still needs verifying.
  const [unverifiedEmail, setUnverifiedEmail] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const { login, googleLogin } = useAuth();
  const { t } = useTranslation(['auth', 'common', 'privacy', 'home']);
  const [searchParams] = useSearchParams();
  const planIntent = normalizePlanIntent(searchParams.get('plan'));
  const hasPaidPlanIntent = planIntent !== null && planIntent !== 'free';
  const registerLink = planIntent
    ? `/register?plan=${encodeURIComponent(planIntent)}`
    : "/register";
  const selectedPlanLabel = planIntent
    ? t(`auth:plans.${planIntent}`, planIntent.toUpperCase())
    : '';
  const verifyEmailLink = planIntent
    ? `/verify-email?plan=${encodeURIComponent(planIntent)}`
    : "/verify-email";
  const trimmedIdentifier = identifier.trim();
  const canSubmit = trimmedIdentifier.length > 0 && password.length > 0 && !loading;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setUnverifiedEmail(null);

    if (!canSubmit) {
      setError(t("auth:errors.missingCredentials", "请输入账号和密码"));
      return;
    }

    setLoading(true);
    const attempt: LoginAttempt = { kind: 'login', id: crypto.randomUUID() };
    const state = location.state as Record<string, unknown> | null;
    navigate(`${location.pathname}${location.search}${location.hash}`, {
      replace: true, state: { ...state, [LOGIN_ATTEMPT_KEY]: attempt },
    });

    try {
      await login(trimmedIdentifier, password);
      const entryAccess = localStorage.getItem('access_token');
      const entryRefresh = localStorage.getItem('refresh_token');
      const assertCurrentAttempt = () => {
        const current = window.history.state?.usr?.[LOGIN_ATTEMPT_KEY] as LoginAttempt | undefined;
        if (!resolveOwnedAuthSession(entryAccess, entryRefresh)?.accessToken ||
            current?.kind !== attempt.kind || current.id !== attempt.id) {
          throw new DOMException('Login continuation superseded', 'AbortError');
        }
      };
      assertCurrentAttempt();

      const rawUser = localStorage.getItem('user');
      let userId: string | undefined;
      try {
        userId = rawUser ? (JSON.parse(rawUser) as { id?: string }).id : undefined;
      } catch {
        userId = undefined;
      }

      // Restore deep-link intent (e.g. homepage CTA → dashboard settings)
      // 只恢复属于本次登录账号的回跳目标；别的账号留下的走下面的默认落点。
      const from = ownedReturnTarget(state, userId);
      if (from) {
        const destinationState = { ...from.state };
        delete (destinationState as Record<string, unknown>)[LOGIN_ATTEMPT_KEY];
        navigate(`${from.pathname}${from.search ?? ''}${from.hash ?? ''}`, { replace: true, state: destinationState });
        return;
      }

      // Check for redirect parameter from external apps
      const params = new URLSearchParams(window.location.search);
      const redirectUrl = params.get('redirect');

      if (redirectUrl) {
        // Use validated SSO redirect handler (token is fresh from login)
        const result = await handleSsoRedirect(redirectUrl);
        assertCurrentAttempt();
        if (result.success && result.redirectUrl) {
          window.location.href = result.redirectUrl;
          return;
        }

        setError(t('auth:errors.ssoRedirectFailed', '已登录，但没能返回原来的应用，请重新打开该应用再试'));
        return;
      }

      if (hasPaidPlanIntent && planIntent) {
        navigate(planIntentBillingPath(planIntent));
        return;
      }

      // Check if user has existing projects
      try {
        const projects = await projectApi.getAll();
        assertCurrentAttempt();
        if (projects.length > 0) {
          const STORAGE_KEY_PREFIX = 'zenstory_current_project_id';

          // Prefer last used project for this user.
          const storageKey = userId ? `${STORAGE_KEY_PREFIX}:${userId}` : STORAGE_KEY_PREFIX;

          const savedProjectId =
            localStorage.getItem(storageKey) ?? localStorage.getItem(STORAGE_KEY_PREFIX);

          if (savedProjectId && projects.some(p => p.id === savedProjectId)) {
            navigate(`/project/${savedProjectId}`);
            return;
          }

          // Fallback: navigate to most recently updated (or created) project.
          const toMillis = (ts?: string) => {
            const n = ts ? new Date(ts).getTime() : 0;
            return Number.isFinite(n) ? n : 0;
          };

          const sortedProjects = [...projects].sort((a, b) => {
            const aTs = Math.max(toMillis(a.updated_at), toMillis(a.created_at));
            const bTs = Math.max(toMillis(b.updated_at), toMillis(b.created_at));
            return bTs - aTs;
          });

          navigate(`/project/${sortedProjects[0].id}`);
        } else {
          // No projects, go to dashboard
          navigate("/dashboard");
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') throw error;
        assertCurrentAttempt();
        // If fetching projects fails, just go to dashboard
        navigate("/dashboard");
      }
    } catch (err: unknown) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      const error = err as { message?: string };
      setError(error.message || t('auth:errors.invalidCredentials'));
      if (err instanceof ApiError && err.errorCode === 'ERR_AUTH_EMAIL_NOT_VERIFIED') {
        const named = err.details?.email;
        setUnverifiedEmail(
          typeof named === 'string' && named.trim()
            ? named.trim()
            : trimmedIdentifier.includes('@') ? trimmedIdentifier : '',
        );
      }
    } finally {
      setLoading(false);
    }
  };

  const handleGoogleLogin = () => {
    setError("");
    saveOAuthReturnTarget(location.state as Record<string, unknown> | null);
    googleLogin({ planIntent });
  };

  return (
    <AuthPageShell
      title={t('auth:login.title')}
      subtitle={t('auth:login.subtitle')}
      footer={<AuthCopyrightFooter />}
    >
      {error && (
        <div
          key={error}
          id="login-error"
          role="alert"
          aria-live="assertive"
          className="bg-[hsl(var(--error)/0.1)] border border-[hsl(var(--error)/0.3)] rounded-xl p-4 mb-6 motion-error-shake"
        >
          <p className="text-[hsl(var(--error-text))] text-sm">{error}</p>
          {unverifiedEmail !== null && (
            <Button
              type="button"
              size="touch"
              onClick={() => navigate(verifyEmailLink, { state: { email: unverifiedEmail } })}
              className="mt-3 w-full"
            >
              {t('auth:login.goVerify')}
            </Button>
          )}
        </div>
      )}
      {hasPaidPlanIntent && (
        <AuthPlanIntentBanner
          title={t('auth:login.planIntentTitle', { plan: selectedPlanLabel })}
          subtitle={t('auth:login.planIntentSubtitle')}
        />
      )}

      <GoogleOAuthSection
        buttonLabel={t('auth:login.googleLogin')}
        orLabel={t('auth:login.or')}
        onGoogleClick={handleGoogleLogin}
      />

      {/* data-testid: login-form - Login form container for authentication tests */}
      <form onSubmit={handleSubmit} data-testid="login-form" aria-busy={loading}>
        <div className="mb-4">
          <label htmlFor="identifier" className="block text-[hsl(var(--text-secondary))] text-sm font-medium mb-2">
            {t('auth:login.usernameLabel')}
          </label>
          <input
            id="identifier"
            type="text"
            value={identifier}
            onChange={(e) => {
              setIdentifier(e.target.value);
              if (error) setError("");
              setUnverifiedEmail(null);
            }}
            className="input min-h-11"
            placeholder={t('auth:login.usernamePlaceholder')}
            required
            autoFocus={!initialHandedIdentifier}
            data-testid="email-input"
            autoComplete="username"
            disabled={loading}
            aria-invalid={Boolean(error)}
            aria-describedby={error ? "login-error" : undefined}
          />
        </div>

        <div className="mb-4">
          <div className="flex items-center justify-between mb-2">
            <label htmlFor="password" className="block text-[hsl(var(--text-secondary))] text-sm font-medium">
              {t('auth:login.passwordLabel')}
            </label>
            {authConfig.forgotPasswordEnabled && (
              <Link
                to="/forgot-password"
                state={trimmedIdentifier.includes("@") ? { email: trimmedIdentifier } : undefined}
                className="inline-flex min-h-11 items-center rounded-lg px-2 -mr-2 text-sm text-[hsl(var(--accent-primary))] hover:text-[hsl(var(--accent-light))] transition-colors font-medium"
              >
                {t('auth:login.forgotPassword')}
              </Link>
            )}
          </div>
          <PasswordInput
            id="password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (error) setError("");
              setUnverifiedEmail(null);
            }}
            placeholder={t('auth:login.passwordPlaceholder')}
            required
            autoFocus={Boolean(initialHandedIdentifier)}
            data-testid="password-input"
            autoComplete="current-password"
            disabled={loading}
            aria-invalid={Boolean(error)}
            aria-describedby={error ? "login-error" : undefined}
          />
        </div>

        <Button
          type="submit"
          size="lg"
          disabled={!canSubmit}
          isLoading={loading}
          loadingText={t('auth:login.submitting')}
          className="w-full"
          data-testid="login-submit"
          aria-busy={loading}
        >
          {t('auth:login.submit')}
        </Button>
      </form>

      <div className="mt-6 text-center">
        {authConfig.registrationEnabled && (
          <p className="text-[hsl(var(--text-secondary))] text-sm">
            {t('auth:login.noAccount')}{" "}
            <Link
              to={registerLink}
              className="text-[hsl(var(--accent-primary))] hover:text-[hsl(var(--accent-light))] font-medium transition-colors"
            >
              {t('auth:login.register')}
            </Link>
          </p>
        )}
        <p className="mt-3 text-xs text-[hsl(var(--text-secondary))]">
          <Link to="/terms-of-service" target="_blank" rel="noopener noreferrer" className="hover:opacity-100 transition-opacity">
            {t('privacy:footer.terms')}
          </Link>
          {" · "}
          <Link to="/privacy-policy" target="_blank" rel="noopener noreferrer" className="hover:opacity-100 transition-opacity">
            {t('privacy:footer.privacy')}
          </Link>
        </p>
      </div>
    </AuthPageShell>
  );
}

export default Login;
