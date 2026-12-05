import React, { useState, useEffect, useRef, useCallback } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Mail, AlertCircle, CheckCircle } from "../components/icons";
import { useAuth } from "../contexts/AuthContext";
import { PublicHeader } from "../components/PublicHeader";
import { Button } from "../components/ui/Button";
import { authConfig } from "../config/auth";
import { authApi } from "../lib/api";
import { ApiError } from "../lib/apiClient";
import { planIntentBillingPath, type PlanIntent } from "../lib/authFlow";

interface VerifyEmailProps {
  email: string;
  planIntent?: PlanIntent | null;
}

export default function VerifyEmail({ email, planIntent }: VerifyEmailProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const { t, i18n } = useTranslation(['auth']);
  const { verifyEmail, resendVerification } = useAuth();
  const normalizedEmail = email.trim();
  const hasEmail = normalizedEmail.length > 0;
  const shouldGoToBilling = planIntent !== null && planIntent !== undefined && planIntent !== "free";
  const loginLink = planIntent
    ? `/login?plan=${encodeURIComponent(planIntent)}`
    : "/login";
  const registerLink = planIntent
    ? `/register?plan=${encodeURIComponent(planIntent)}`
    : "/register";

  const [code, setCode] = useState<string[]>(["", "", "", "", "", ""]);
  const inputRefs = useRef<HTMLInputElement[]>([]);
  const newEmailRef = useRef<HTMLInputElement>(null);
  const correctionTriggerRef = useRef<HTMLButtonElement>(null);
  const restoreCorrectionFocusRef = useRef(false);
  const automaticSubmitTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pageLifetimeRef = useRef(0);
  const activeOperationRef = useRef<{ lifetime: number } | null>(null);
  const statusSequenceRef = useRef(0);

  const cancelAutomaticSubmit = useCallback(() => {
    if (automaticSubmitTimerRef.current !== null) {
      clearTimeout(automaticSubmitTimerRef.current);
      automaticSubmitTimerRef.current = null;
    }
  }, []);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // Neutral guidance (e.g. a code was just sent), kept out of the error alert.
  const [notice, setNotice] = useState("");
  const [success, setSuccess] = useState(false);
  const [deliveryPending, setDeliveryPending] = useState(
    (location.state as { verificationSent?: boolean } | null)?.verificationSent === false,
  );
  const [correctingEmail, setCorrectingEmail] = useState(false);
  const [newEmail, setNewEmail] = useState('');
  const [registrationPassword, setRegistrationPassword] = useState('');
  // Address typed on a page opened without one (e.g. a bookmarked link).
  const [addressInput, setAddressInput] = useState('');

  useEffect(() => {
    if (correctingEmail) {
      newEmailRef.current?.focus();
    } else if (restoreCorrectionFocusRef.current) {
      restoreCorrectionFocusRef.current = false;
      correctionTriggerRef.current?.focus();
    }
  }, [correctingEmail]);

  const [cooldown, setCooldown] = useState(60);
  const [codeTtl, setCodeTtl] = useState(300);

  const toNonNegativeInt = (value: unknown, fallback: number) => {
    if (typeof value === "number" && Number.isFinite(value)) {
      return Math.max(0, Math.floor(value));
    }

    if (typeof value === "string") {
      const parsed = Number.parseInt(value, 10);
      if (Number.isFinite(parsed)) {
        return Math.max(0, parsed);
      }
    }

    return fallback;
  };

  const syncVerificationStatus = useCallback(async (
    onCurrentFailure?: () => void,
  ): Promise<boolean> => {
    if (!hasEmail) return false;
    const lifetime = pageLifetimeRef.current;
    const sequence = ++statusSequenceRef.current;
    const isCurrent = () => (
      lifetime === pageLifetimeRef.current && sequence === statusSequenceRef.current
    );

    try {
      const status = await authApi.checkVerification(normalizedEmail);
      if (!isCurrent()) return false;
      setCooldown(toNonNegativeInt(status?.resend_cooldown_seconds, 0));
      setCodeTtl(toNonNegativeInt(status?.verification_code_ttl_seconds, 0));
      return true;
    } catch {
      if (isCurrent()) onCurrentFailure?.();
      return false;
    }
  }, [hasEmail, normalizedEmail]);

  useEffect(() => {
    if (cooldown > 0) {
      const timer = setTimeout(() => setCooldown(cooldown - 1), 1000);
      return () => clearTimeout(timer);
    }
    // The wait is over, so "wait before resending" no longer applies.
    setNotice("");
  }, [cooldown]);

  useEffect(() => {
    if (codeTtl > 0 && !success) {
      const timer = setTimeout(() => setCodeTtl(codeTtl - 1), 1000);
      return () => clearTimeout(timer);
    }
  }, [codeTtl, success]);

  useEffect(() => {
    if (hasEmail && inputRefs.current[0]) {
      inputRefs.current[0]?.focus();
    }
  }, [hasEmail]);

  useEffect(() => {
    const lifetime = pageLifetimeRef.current;
    setLoading(false);
    if (hasEmail) void syncVerificationStatus();
    return () => {
      cancelAutomaticSubmit();
      pageLifetimeRef.current = lifetime + 1;
      activeOperationRef.current = null;
    };
  }, [hasEmail, syncVerificationStatus, cancelAutomaticSubmit]);

  const beginOperation = () => {
    if (activeOperationRef.current !== null || success) return null;
    const operation = { lifetime: pageLifetimeRef.current };
    activeOperationRef.current = operation;
    setLoading(true);
    return operation;
  };

  const ownsOperation = (operation: { lifetime: number }) => (
    operation.lifetime === pageLifetimeRef.current && activeOperationRef.current === operation
  );

  const scheduleAutomaticSubmit = (verificationCode: string) => {
    cancelAutomaticSubmit();
    const lifetime = pageLifetimeRef.current;
    automaticSubmitTimerRef.current = setTimeout(() => {
      automaticSubmitTimerRef.current = null;
      if (lifetime === pageLifetimeRef.current) void handleSubmit(verificationCode);
    }, 100);
  };

  const handleInputChange = (index: number, value: string) => {
    cancelAutomaticSubmit();
    const numValue = value.replace(/[^0-9]/g, "");

    const newCode = [...code];
    newCode[index] = numValue;
    setCode(newCode);

    if (numValue && index < 5 && inputRefs.current[index + 1]) {
      inputRefs.current[index + 1]?.focus();
    }

    if (error) setError("");

    if (index === 5 && numValue) {
      scheduleAutomaticSubmit(newCode.join(""));
    }
  };

  const handleKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Backspace" && !code[index] && index > 0) {
      inputRefs.current[index - 1]?.focus();
    }
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLInputElement>) => {
    e.preventDefault();
    cancelAutomaticSubmit();
    const pastedData = e.clipboardData.getData("text/plain");
    const numbers = pastedData.replace(/[^0-9]/g, "").slice(0, 6);

    if (numbers.length > 0) {
      const newCode = [...code];
      for (let i = 0; i < numbers.length; i++) {
        newCode[i] = numbers[i];
      }
      setCode(newCode);

      const nextIndex = Math.min(numbers.length, 5);
      if (inputRefs.current[nextIndex]) {
        inputRefs.current[nextIndex]?.focus();
      }

      if (numbers.length === 6) {
        scheduleAutomaticSubmit(numbers);
      }
    }
  };

  const handleSubmit = async (verificationCode: string) => {
    if (!hasEmail) {
      setError(t('auth:errors.missingVerificationEmail'));
      return;
    }

    if (verificationCode.length !== 6) {
      setError(t('auth:errors.incompleteCode'));
      return;
    }

    const operation = beginOperation();
    if (!operation) return;
    cancelAutomaticSubmit();
    setError("");
    setNotice("");

    try {
      await verifyEmail(normalizedEmail, verificationCode);
      if (!ownsOperation(operation)) return;
      setSuccess(true);

      // Signing in usually routes the author on before this fires; once the page is gone the
      // redirect must not pull them back from wherever they are now.
      const lifetime = pageLifetimeRef.current;
      setTimeout(() => {
        if (lifetime !== pageLifetimeRef.current) return;
        if (shouldGoToBilling && planIntent) {
          navigate(planIntentBillingPath(planIntent));
          return;
        }
        navigate("/dashboard");
      }, 1500);
    } catch (err: unknown) {
      if (!ownsOperation(operation)) return;
      if (err instanceof DOMException && err.name === 'AbortError') return;
      const error = err as { message?: string };
      setError(error.message || t('auth:errors.verificationFailed'));
      setCode(["", "", "", "", "", ""]);
      if (inputRefs.current[0]) {
        inputRefs.current[0]?.focus();
      }
    } finally {
      if (ownsOperation(operation)) {
        activeOperationRef.current = null;
        setLoading(false);
      }
    }
  };

  const handleResend = async () => {
    if (!hasEmail) {
      setError(t('auth:errors.missingVerificationEmail'));
      return;
    }

    if (cooldown > 0) return;

    const operation = beginOperation();
    if (!operation) return;
    cancelAutomaticSubmit();
    setError("");
    setNotice("");

    try {
      await resendVerification(normalizedEmail);
      if (!ownsOperation(operation)) return;
      setDeliveryPending(false);
      await syncVerificationStatus(() => {
        setCooldown(60);
        setCodeTtl(300);
      });
      if (!ownsOperation(operation)) return;
      setSuccess(false);
      setCode(["", "", "", "", "", ""]);
      if (inputRefs.current[0]) {
        inputRefs.current[0]?.focus();
      }
    } catch (err: unknown) {
      if (!ownsOperation(operation)) return;
      if (err instanceof ApiError && err.errorCode === 'ERR_AUTH_VERIFICATION_COOLDOWN') {
        const seconds = toNonNegativeInt(err.details?.retry_after_seconds, 60);
        setCooldown(seconds);
        setNotice(t('auth:verifyEmail.resendCooldownHint'));
        return;
      }
      const error = err as { message?: string };
      setError(error.message || t('auth:errors.resendFailed'));
    } finally {
      if (ownsOperation(operation)) {
        activeOperationRef.current = null;
        setLoading(false);
      }
    }
  };

  const handleSendToAddress = async (event: React.FormEvent) => {
    event.preventDefault();
    const address = addressInput.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
      setError(t('auth:errors.invalidEmail'));
      return;
    }
    const operation = beginOperation();
    if (!operation) return;
    setError('');
    const continueToCode = () => {
      const path = planIntent ? `/verify-email?plan=${encodeURIComponent(planIntent)}` : '/verify-email';
      navigate(path, { replace: true, state: { email: address, verificationSent: true } });
    };
    try {
      await resendVerification(address);
      if (ownsOperation(operation)) continueToCode();
    } catch (err: unknown) {
      if (!ownsOperation(operation)) return;
      // A code went out moments ago; the author can enter it right away.
      if (err instanceof ApiError && err.errorCode === 'ERR_AUTH_VERIFICATION_COOLDOWN') {
        continueToCode();
        return;
      }
      const error = err as { message?: string };
      setError(error.message || t('auth:errors.resendFailed'));
    } finally {
      if (ownsOperation(operation)) {
        activeOperationRef.current = null;
        setLoading(false);
      }
    }
  };

  const formatTime = (seconds: number) => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins}:${secs.toString().padStart(2, "0")}`;
  };

  const handleCorrectEmail = async (event: React.FormEvent) => {
    event.preventDefault();
    const operation = beginOperation();
    if (!operation) return;
    cancelAutomaticSubmit();
    setError('');
    try {
      const result = await authApi.correctRegistrationEmail({
        email: normalizedEmail, password: registrationPassword, new_email: newEmail.trim(),
        language: i18n?.language && !i18n.language.toLowerCase().startsWith('zh') ? 'en' : 'zh',
      });
      if (!ownsOperation(operation)) return;
      setRegistrationPassword('');
      setCorrectingEmail(false);
      setDeliveryPending(false);
      setCode(['', '', '', '', '', '']);
      const path = planIntent ? `/verify-email?plan=${encodeURIComponent(planIntent)}` : '/verify-email';
      navigate(path, { replace: true, state: { email: result.email, verificationSent: true } });
    } catch (err) {
      if (ownsOperation(operation)) setError(err instanceof Error ? err.message : t('auth:errors.resendFailed'));
    } finally {
      if (ownsOperation(operation)) {
        activeOperationRef.current = null;
        setLoading(false);
      }
    }
  };

  return (
    <div className="min-h-screen bg-[hsl(var(--bg-primary))] flex flex-col">
      <PublicHeader variant="auth" maxWidth="max-w-6xl" />

      <div className="flex-1 flex items-center justify-center p-4">
        <div className="w-full max-w-md">
          <div className="bg-[hsl(var(--bg-secondary))] rounded-2xl p-5 sm:p-8 shadow-lg border border-[hsl(var(--border-color))]">
            <div className="text-center mb-8">
              <div className="inline-flex items-center justify-center w-16 h-16 rounded-full bg-[hsl(var(--accent-primary)/0.1)] mb-4">
                {success ? (
                  <CheckCircle className="w-8 h-8 text-[hsl(var(--success-text))]" />
                ) : (
                  <Mail className="w-8 h-8 text-[hsl(var(--accent-primary))]" />
                )}
              </div>
              <h1 className="text-2xl font-bold text-[hsl(var(--text-primary))] mb-2">
                {correctingEmail ? t('auth:verifyEmail.changeEmail') : success ? t('auth:verifyEmail.successTitle') : t('auth:verifyEmail.title')}
              </h1>
              <p className="text-[hsl(var(--text-secondary))] text-sm break-words">
                {correctingEmail ? t('auth:verifyEmail.changeEmailHint') : success
                  ? t('auth:verifyEmail.successSubtitle')
                  : hasEmail
                    ? deliveryPending ? t('auth:verifyEmail.deliveryPending', { email: normalizedEmail }) : t('auth:verifyEmail.subtitle', { email: normalizedEmail })
                    : t('auth:verifyEmail.missingEmailSubtitle')
                }
              </p>
            </div>

            {error && (
              <div id="verification-error" role="alert" className="bg-[hsl(var(--error)/0.1)] border border-[hsl(var(--error)/0.3)] rounded-xl p-4 mb-6 flex items-start gap-3">
                <AlertCircle aria-hidden="true" className="w-5 h-5 text-[hsl(var(--error-text))] flex-shrink-0 mt-0.5" />
                <p className="text-[hsl(var(--error-text))] text-sm break-words">{error}</p>
              </div>
            )}

            {notice && !error && !success && !correctingEmail && (
              <p role="status" className="mb-6 text-center text-sm text-[hsl(var(--text-secondary))] break-words">{notice}</p>
            )}

            {!success && hasEmail && correctingEmail && (
              <form onSubmit={handleCorrectEmail} aria-busy={loading} className="space-y-4">
                <div>
                  <label htmlFor="registration-new-email" className="mb-2 block text-sm font-medium text-[hsl(var(--text-secondary))]">{t('auth:verifyEmail.newEmail')}</label>
                  <input ref={newEmailRef} id="registration-new-email" type="text" inputMode="email" autoComplete="email" required disabled={loading}
                    value={newEmail} onChange={event => setNewEmail(event.target.value)}
                    aria-describedby={error ? "verification-error" : undefined}
                    className="input min-h-11" />
                </div>
                <div>
                  <label htmlFor="registration-password" className="mb-2 block text-sm font-medium text-[hsl(var(--text-secondary))]">{t('auth:verifyEmail.registrationPassword')}</label>
                  <input id="registration-password" type="password" autoComplete="current-password" required disabled={loading}
                    value={registrationPassword} onChange={event => setRegistrationPassword(event.target.value)}
                    aria-describedby={error ? "verification-error" : undefined}
                    className="input min-h-11" />
                </div>
                <Button
                  type="submit"
                  size="touch"
                  disabled={loading}
                  isLoading={loading}
                  loadingText={t('auth:verifyEmail.updatingEmail')}
                  className="w-full"
                >
                  {t('auth:verifyEmail.confirmChange')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="touch"
                  disabled={loading}
                  onClick={() => { restoreCorrectionFocusRef.current = true; setCorrectingEmail(false); setRegistrationPassword(''); setError(''); }}
                  className="w-full"
                >
                  {t('auth:verifyEmail.cancelChange')}
                </Button>
              </form>
            )}

            {!success && hasEmail && !correctingEmail && (
              <>
                {!deliveryPending && <><div className="grid grid-cols-6 gap-1.5 sm:gap-2 mb-6">
                  {code.map((digit, index) => (
                    <input
                      key={index}
                      ref={(el) => { if (el) inputRefs.current[index] = el }}
                      type="text"
                      inputMode="numeric"
                      aria-label={t('auth:verifyEmail.digitLabel', { index: index + 1, count: code.length })}
                      autoComplete={index === 0 ? 'one-time-code' : 'off'}
                      aria-describedby={error ? "verification-error" : undefined}
                      maxLength={1}
                      value={digit}
                      onChange={(e) => handleInputChange(index, e.target.value)}
                      onKeyDown={(e) => handleKeyDown(index, e)}
                      onPaste={handlePaste}
                      disabled={loading}
                      className="w-full h-12 sm:h-14 text-center text-xl sm:text-2xl font-bold bg-[hsl(var(--bg-tertiary))] border-2 border-[hsl(var(--border-color))] rounded-xl focus:border-[hsl(var(--accent-primary))] focus:outline-none disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                    />
                  ))}
                </div>

                <div className="text-center mb-4">
                  <p className="text-[hsl(var(--text-secondary))] text-sm">
                    {codeTtl > 0 ? (
                      t('auth:verifyEmail.codeExpiring', { time: formatTime(codeTtl) })
                    ) : (
                      <span className="text-[hsl(var(--error-text))]">{t('auth:verifyEmail.codeExpired')}</span>
                    )}
                  </p>
                </div>
                </>}

                <Button
                  type="button"
                  variant="secondary"
                  size="lg"
                  onClick={handleResend}
                  disabled={cooldown > 0 || loading}
                  className="w-full"
                >
                  {cooldown > 0 ? (
                    t('auth:verifyEmail.resendButtonWithCount', { count: cooldown })
                  ) : (
                    t('auth:verifyEmail.resendButton')
                  )}
                </Button>

                {!deliveryPending && (
                  <p className="mt-4 text-center text-xs text-[hsl(var(--text-secondary))]">
                    {t('auth:verifyEmail.notReceivedHint')}
                  </p>
                )}

                <div className="mt-6 text-center">
                  <button ref={correctionTriggerRef} type="button" disabled={loading} onClick={() => { cancelAutomaticSubmit(); setCorrectingEmail(true); setError(''); }}
                    className="min-h-11 rounded-lg px-3 text-sm text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))] transition-colors">
                    {t('auth:verifyEmail.changeEmail')}
                  </button>
                  <button
                    type="button"
                    onClick={() => navigate(loginLink)}
                    className="min-h-11 rounded-lg px-3 text-sm text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))] transition-colors"
                  >
                    {t('auth:verifyEmail.backToLogin')}
                  </button>
                </div>
              </>
            )}

            {!success && !hasEmail && (
              <div className="space-y-3">
                <form onSubmit={handleSendToAddress} aria-busy={loading} className="space-y-3" noValidate>
                  <div>
                    <label htmlFor="verification-address" className="mb-2 block text-sm font-medium text-[hsl(var(--text-secondary))]">{t('auth:verifyEmail.emailLabel')}</label>
                    <input id="verification-address" type="email" inputMode="email" autoComplete="email" autoFocus required disabled={loading}
                      value={addressInput} onChange={event => { setAddressInput(event.target.value); if (error) setError(''); }}
                      aria-describedby={error ? "verification-error" : undefined}
                      className="input min-h-11" />
                  </div>
                  <Button
                    type="submit"
                    size="lg"
                    disabled={loading}
                    isLoading={loading}
                    loadingText={t('auth:verifyEmail.sendingCode')}
                    className="w-full"
                  >
                    {t('auth:verifyEmail.sendCode')}
                  </Button>
                </form>
                {authConfig.registrationEnabled && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="lg"
                    onClick={() => navigate(registerLink)}
                    className="w-full"
                  >
                    {t('auth:verifyEmail.goToRegister')}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="secondary"
                  size="lg"
                  onClick={() => navigate(loginLink)}
                  className="w-full"
                >
                  {t('auth:verifyEmail.backToLogin')}
                </Button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
