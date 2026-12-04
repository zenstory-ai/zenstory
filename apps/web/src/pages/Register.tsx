import React, { useState, useEffect, useRef } from "react";
import { useNavigate, Link, Navigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../contexts/AuthContext";
import { authConfig } from "../config/auth";
import { Button } from "../components/ui/Button";
import {
  AuthCopyrightFooter,
  AuthPageShell,
  AuthPlanIntentBanner,
  GoogleOAuthSection,
  PasswordInput,
} from "../components/auth/AuthPageShell";
import { translateError } from "../lib/errorHandler";
import { toast } from "../lib/toast";
import { ApiError } from "../lib/apiClient";
import { normalizePlanIntent, type PlanIntent } from "../lib/authFlow";
import { EmailSuggestionInput } from "../components/EmailSuggestionInput";

const MAX_PASSWORD_BYTES = 72;

export const Register: React.FC = () => {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [selectedPlan, setSelectedPlan] = useState<PlanIntent | null>(null);
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [loading, setLoading] = useState(false);
  const [success, setSuccess] = useState(false);
  const [formError, setFormError] = useState("");
  // The address the server reported as already registered. The same answer
  // covers verified and unverified accounts, so both exits are offered.
  const [existingEmail, setExistingEmail] = useState<string | null>(null);
  const { register, googleLogin } = useAuth();
  const navigate = useNavigate();
  const { t } = useTranslation(['auth', 'common', 'home']);
  const [searchParams] = useSearchParams();
  const submitInFlightRef = useRef(false);

  // Read plan intent and error code from URL parameters
  useEffect(() => {
    setSelectedPlan(normalizePlanIntent(searchParams.get('plan')));

    const errorCode = searchParams.get('error_code');
    if (errorCode) {
      const message = translateError(errorCode);
      setFormError(message);
      toast.error(message);
    }
  }, [searchParams]);

  const hasPaidPlanIntent = selectedPlan !== null && selectedPlan !== 'free';
  const selectedPlanLabel = selectedPlan
    ? t(`auth:plans.${selectedPlan}`, selectedPlan.toUpperCase())
    : '';
  const loginLink = selectedPlan
    ? `/login?plan=${encodeURIComponent(selectedPlan)}`
    : "/login";
  const verifyEmailLink = selectedPlan
    ? `/verify-email?plan=${encodeURIComponent(selectedPlan)}`
    : "/verify-email";
  const trimmedEmail = email.trim();
  const isEmailValid = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail);
  const isPasswordLengthValid = password.length >= 6;
  // The submit button is only disabled while a request is running or after
  // success. Incomplete forms stay clickable so every click gets a visible
  // answer (inline message + toast) instead of a silent no-op.
  const submitDisabled = loading || success;

  // Coming from a card halfway down the landing page, the browser keeps the
  // old scroll offset and cuts off the title; start the form at the top.
  useEffect(() => {
    try {
      window.scrollTo({ top: 0 });
    } catch {
      // Non-browser environments without scrollTo.
    }
  }, []);

  const rejectSubmit = (message: string, fieldId?: string) => {
    setFormError(message);
    toast.error(message);
    if (fieldId) {
      setTimeout(() => {
        const el = document.getElementById(fieldId);
        if (el instanceof HTMLInputElement) {
          el.scrollIntoView?.({ block: 'center' });
          el.focus();
        }
      }, 0);
    }
  };

  const resetSubmitStateOnInput = () => {
    if (loading) {
      setLoading(false);
    }
    if (formError) {
      setFormError("");
    }
    setExistingEmail(null);
  };

  if (!authConfig.registrationEnabled) {
    return <Navigate to="/login" replace />;
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    // The button already shows the in-flight / success state for these two.
    if (submitInFlightRef.current || success) return;
    setFormError("");
    setExistingEmail(null);

    if (!isEmailValid) {
      rejectSubmit(t('auth:errors.invalidEmail'), 'email');
      return;
    }

    if (password.length < 6) {
      rejectSubmit(t('auth:errors.shortPassword'), 'password');
      return;
    }

    // bcrypt only uses the first 72 bytes; the server rejects longer passwords.
    if (new TextEncoder().encode(password).length > MAX_PASSWORD_BYTES) {
      rejectSubmit(t('auth:errors.passwordTooLong'), 'password');
      return;
    }

    if (!acceptTerms) {
      rejectSubmit(t('auth:errors.mustAcceptTerms'));
      return;
    }

    submitInFlightRef.current = true;
    setLoading(true);

    try {
      const result = await register(trimmedEmail, password);
      if (result?.verification_sent === false) {
        const path = selectedPlan ? `/verify-email?${new URLSearchParams({ plan: selectedPlan }).toString()}` : '/verify-email';
        navigate(path, { state: { email: result.email || trimmedEmail, verificationSent: false } });
        return;
      }
      setSuccess(true);
      toast.success(t('auth:register.success'));
      setTimeout(() => {
        // The email travels in history state, not the URL, so it never shows
        // up in analytics page URLs. History state survives a reload.
        const verifyEmailPath = selectedPlan
          ? `/verify-email?${new URLSearchParams({ plan: selectedPlan }).toString()}`
          : '/verify-email';
        navigate(verifyEmailPath, { state: { email: trimmedEmail } });
      }, 2000);
    } catch (err: unknown) {
      const error = err as { message?: string };
      // Use generic error message to avoid exposing internal errors
      const message = error.message || t('auth:register.failed');
      setFormError(message);
      if (err instanceof ApiError && err.errorCode === 'ERR_AUTH_EMAIL_EXISTS') {
        setExistingEmail(trimmedEmail);
      }
      toast.error(message);
    } finally {
      submitInFlightRef.current = false;
      setLoading(false);
    }
  };

  const handleGoogleRegister = () => {
    setFormError("");
    googleLogin({ planIntent: selectedPlan });
  };

  return (
    <AuthPageShell
      title={t('auth:register.title')}
      subtitle={t('auth:register.subtitle')}
      footer={<AuthCopyrightFooter />}
    >
      {formError && (
        <div
          key={formError}
          id="register-form-error"
          role="alert"
          aria-live="assertive"
          className="bg-[hsl(var(--error)/0.1)] border border-[hsl(var(--error)/0.3)] rounded-xl p-4 mb-6 motion-error-shake"
        >
          <p className="text-[hsl(var(--error-text))] text-sm">{formError}</p>
          {existingEmail !== null && (
            <>
              <p className="mt-2 text-sm text-[hsl(var(--text-secondary))]">{t('auth:register.emailExistsHint')}</p>
              <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <Button
                  type="button"
                  size="touch"
                  onClick={() => navigate(loginLink, { state: { identifier: existingEmail } })}
                >
                  {t('auth:register.emailExistsLogin')}
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  size="touch"
                  onClick={() => navigate(verifyEmailLink, { state: { email: existingEmail } })}
                >
                  {t('auth:register.emailExistsVerify')}
                </Button>
              </div>
            </>
          )}
        </div>
      )}

      {hasPaidPlanIntent && (
        <AuthPlanIntentBanner
          title={t('auth:register.planIntentTitle', { plan: selectedPlanLabel })}
          subtitle={t('auth:register.planIntentSubtitle')}
        />
      )}

      <GoogleOAuthSection
        buttonLabel={t('auth:register.googleRegister')}
        orLabel={t('auth:login.or')}
        onGoogleClick={handleGoogleRegister}
      />

      {/* data-testid: register-form - Register form container for registration tests */}
      <form onSubmit={handleSubmit} data-testid="register-form" noValidate aria-busy={loading}>
        <div className="mb-4">
          <label htmlFor="email" className="block text-[hsl(var(--text-secondary))] text-sm font-medium mb-2">
            {t('auth:register.emailLabel')}
          </label>
          <EmailSuggestionInput
            id="email"
            autoComplete="email"
            value={email}
            onValueChange={(value) => {
              setEmail(value);
              resetSubmitStateOnInput();
            }}
            onSuggestionChosen={() => document.getElementById("password")?.focus()}
            className="input min-h-11"
            placeholder={t('auth:register.emailPlaceholder')}
            required
            autoFocus
            disabled={loading || success}
            aria-invalid={trimmedEmail.length > 0 && !isEmailValid}
            aria-describedby={formError ? "register-form-error" : "register-email-helper"}
          />
          <p id="register-email-helper" className="mt-2 text-xs text-[hsl(var(--text-secondary))]">
            {t('auth:register.emailRule', '验证码会发到这个邮箱')}
          </p>
        </div>

        <div className="mb-4">
          <label htmlFor="password" className="block text-[hsl(var(--text-secondary))] text-sm font-medium mb-2">
            {t('auth:register.passwordLabel')}
          </label>
          <PasswordInput
            id="password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              resetSubmitStateOnInput();
            }}
            className="input min-h-11 pr-12"
            placeholder={t('auth:register.passwordHint')}
            required
            minLength={6}
            autoComplete="new-password"
            disabled={loading || success}
            aria-invalid={password.length > 0 && !isPasswordLengthValid}
            aria-describedby={formError ? "register-form-error" : "register-password-helper"}
            iconSize={18}
          />
          <p
            id="register-password-helper"
            className={
              password.length > 0 && !isPasswordLengthValid
                ? "mt-2 text-xs text-[hsl(var(--text-secondary))]"
                : "sr-only"
            }
          >
            {t('auth:register.passwordRule', '密码至少 6 个字符')}
          </p>
        </div>

        <div className="mb-6">
          <label className="flex min-h-11 cursor-pointer items-start gap-3 py-2 text-sm leading-6 text-[hsl(var(--text-secondary))]">
            <input
              type="checkbox"
              checked={acceptTerms}
              onChange={(e) => {
                setAcceptTerms(e.target.checked);
                resetSubmitStateOnInput();
              }}
              className="mt-0.5 h-5 w-5 shrink-0 accent-[hsl(var(--accent-primary))]"
              disabled={loading || success}
            />
            <span>
              {t('auth:register.agreePrefix')}{" "}
              <Link to="/terms-of-service" target="_blank" rel="noopener noreferrer" className="text-[hsl(var(--accent-primary))] underline underline-offset-2 hover:text-[hsl(var(--accent-light))]">
                {t('auth:register.terms')}
              </Link>{" "}
              {t('auth:register.and')}{" "}
              <Link to="/privacy-policy" target="_blank" rel="noopener noreferrer" className="text-[hsl(var(--accent-primary))] underline underline-offset-2 hover:text-[hsl(var(--accent-light))]">
                {t('auth:register.privacy')}
              </Link>
            </span>
          </label>
        </div>

        <Button
          type="submit"
          size="lg"
          disabled={submitDisabled}
          isLoading={loading}
          loadingText={t('auth:register.submitting')}
          className="w-full"
          aria-busy={loading}
        >
          {t('auth:register.submit')}
        </Button>
      </form>

      <div className="mt-6 text-center">
        <p className="text-[hsl(var(--text-secondary))] text-sm">
          {t('auth:register.hasAccount')}{" "}
          <Link
            to={loginLink}
            className="text-[hsl(var(--accent-primary))] hover:text-[hsl(var(--accent-light))] font-medium transition-colors"
          >
            {t('auth:register.login')}
          </Link>
        </p>
      </div>
    </AuthPageShell>
  );
}

export default Register;
