import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import i18next from 'i18next';
import { authApi } from '../lib/api';
import type { UserSubscription, UsageQuota } from '../types/subscription';
import { logger } from '../lib/logger';
import { AUTH_BEFORE_LOGOUT_EVENT, clearApiEtagCache, clearAuthStorage, getApiBase, resolveOwnedAuthSession, tryRefreshToken as tryRefreshTokenSingleFlight } from '../lib/apiClient';
import { clearPreloadedFileCache } from '../lib/preloadedFileCache';
import { clearThinkingBlockCache } from '../lib/thinkingBlockCache';
import { identifyUser, resetAnalytics, trackEvent } from '../lib/analytics';
import { getEntrySource } from '../lib/entrySource';
import { getAcquisition } from '../lib/acquisition';
import { getLocale } from '../lib/i18n-helpers';
import { saveOAuthPlanIntent, type PlanIntent } from '../lib/authFlow';
import { clearPendingUpgradeFunnelEvents } from '../lib/upgradeAnalytics';
import { claimPreferredProjectType } from '../lib/preferredProjectType';
import { supportedAccountLanguage, syncAccountLanguage } from '../lib/accountLanguage';
import { clearPendingAgentRun } from '../lib/pendingAgentRun';
import { clearKnownProjectTrees } from '../lib/fileRemovalEvents';
import {
  clearAuthSessionUserSnapshot,
  clearWorkbenchSwrCache,
  readAuthSessionUserSnapshot,
  writeAuthSessionUserSnapshot,
} from '../lib/workbenchSwrCache';

export interface User {
  id: string;
  username: string;
  email: string;
  email_verified: boolean;
  avatar_url?: string;
  nickname?: string;
  is_active: boolean;
  is_superuser: boolean;
  created_at: string;
  updated_at: string;
  /** Interface language saved on the account; null until the user signs up with or switches to one. */
  ui_language?: string | null;
  subscription?: UserSubscription;
  quota?: UsageQuota;
}

export interface AuthContextType {
  user: User | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  register: (email: string, password: string) => Promise<{ email: string; email_verified: boolean; verification_sent?: boolean }>;
  logout: () => void;
  handleOAuthCallback: (
    accessToken: string,
    refreshToken: string,
    options?: { isNewUser?: boolean },
  ) => Promise<void>;
  verifyEmail: (email: string, code: string) => Promise<void>;
  resendVerification: (email: string) => Promise<void>;
  googleLogin: (options?: { redirectUrl?: string; planIntent?: PlanIntent | null }) => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

/**
 * Clears identity-bound React Query state before descendants for a new user
 * are allowed to mount. AuthProvider intentionally stays independent from
 * QueryClientProvider so its unit and embedded consumers keep working.
 */
export const AuthIdentityQueryBoundary: React.FC<{ children: ReactNode }> = ({ children }) => {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const identity = user?.id ?? null;
  const [clearedIdentity, setClearedIdentity] = useState<string | null>(identity);

  React.useLayoutEffect(() => {
    if (clearedIdentity === identity) return;

    // Cancellation prevents cooperative query functions from finishing, while
    // removal also detaches non-cooperative in-flight requests from the cache.
    void queryClient.cancelQueries();
    queryClient.removeQueries();
    clearApiEtagCache();
    clearPreloadedFileCache();
    clearThinkingBlockCache();
    clearKnownProjectTrees();
    setClearedIdentity(identity);
  }, [clearedIdentity, identity, queryClient]);

  if (clearedIdentity !== identity) return null;

  return <React.Fragment key={identity ?? 'anonymous'}>{children}</React.Fragment>;
};

// Cache TTL: 5 minutes (conservative to balance performance and security)
const AUTH_CACHE_TTL_MS = 5 * 60 * 1000;
const INACTIVE_USER_ERROR_CODE = 'ERR_AUTH_INACTIVE_USER';

function areUsersEqual(a: User | null, b: User | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.id === b.id &&
    a.username === b.username &&
    a.email === b.email &&
    a.email_verified === b.email_verified &&
    a.avatar_url === b.avatar_url &&
    a.nickname === b.nickname &&
    a.is_active === b.is_active &&
    a.is_superuser === b.is_superuser &&
    a.created_at === b.created_at &&
    a.updated_at === b.updated_at &&
    a.ui_language === b.ui_language &&
    JSON.stringify(a.subscription ?? null) === JSON.stringify(b.subscription ?? null) &&
    JSON.stringify(a.quota ?? null) === JSON.stringify(b.quota ?? null)
  );
}

async function isInactiveUserAuthFailure(response: Response): Promise<boolean> {
  if (response.status !== 400 || typeof response.json !== 'function') return false;
  try {
    const body = (await response.json()) as { error_code?: unknown; detail?: unknown } | null;
    return body?.error_code === INACTIVE_USER_ERROR_CODE || body?.detail === INACTIVE_USER_ERROR_CODE;
  } catch {
    return false;
  }
}

// Cache keys
const CACHE_KEYS = {
  USER: 'user',
  VALIDATED_AT: 'auth_validated_at',
  ACCESS_TOKEN: 'access_token',
  REFRESH_TOKEN: 'refresh_token',
} as const;

// Helper to clear auth state (including cache)
const clearAuthState = (setUser: (user: User | null) => void, reason = 'auth_state_cleared') => {
  clearAuthStorage(reason);
  clearApiEtagCache();
  clearPreloadedFileCache();
  clearThinkingBlockCache();
  clearKnownProjectTrees();
  // Queued funnel events belong to the account that is signing out.
  clearPendingUpgradeFunnelEvents();
  setUser(null);
};

// Helper to save user cache with timestamp
const saveUserCache = (userData: User) => {
  try {
    localStorage.setItem(CACHE_KEYS.USER, JSON.stringify(userData));
    localStorage.setItem(CACHE_KEYS.VALIDATED_AT, Date.now().toString());
  } catch {
    logger.warn('[Auth] Failed to save user cache (localStorage may be unavailable)');
  }
  // Keep a lightweight tab-scoped user snapshot (no tokens/secrets) so reloads
  // past the 5-minute TTL still mount protected routes without blocking on /api/auth/me.
  writeAuthSessionUserSnapshot(userData);
};

// Helper to read cached user if valid (within TTL)
const getValidCachedUser = (): User | null => {
  try {
    const cachedUserStr = localStorage.getItem(CACHE_KEYS.USER);
    const lastValidatedStr = localStorage.getItem(CACHE_KEYS.VALIDATED_AT);

    if (!cachedUserStr || !lastValidatedStr) {
      return null;
    }

    const lastValidated = parseInt(lastValidatedStr, 10);
    const now = Date.now();

    // Check if cache is still within TTL
    if (now - lastValidated < AUTH_CACHE_TTL_MS) {
      return JSON.parse(cachedUserStr) as User;
    }

    return null;
  } catch {
    logger.warn('[Auth] Failed to read user cache (corrupted data)');
    return null;
  }
};

// Helper to read optimistic boot user when an active access_token exists:
// prefers the 5-min localStorage cache, then falls back to the tab-scoped
// sessionStorage user snapshot (strictly cross-checked against localStorage.user.id
// to prevent stale cross-tab identity leaks). Never stores or reads secrets here.
const getOptimisticBootUser = (): User | null => {
  let accessToken: string | null = null;
  try {
    accessToken = localStorage.getItem(CACHE_KEYS.ACCESS_TOKEN);
  } catch {
    return null;
  }
  if (!accessToken) return null;

  const validCached = getValidCachedUser();
  if (validCached) {
    const existingSessionSnapshot = readAuthSessionUserSnapshot<User>();
    if (existingSessionSnapshot && existingSessionSnapshot.id !== validCached.id) {
      clearAuthSessionUserSnapshot();
      clearWorkbenchSwrCache();
    }
    return validCached;
  }

  const sessionUser = readAuthSessionUserSnapshot<User>();
  if (!sessionUser) return null;

  try {
    const storedUserStr = localStorage.getItem(CACHE_KEYS.USER);
    if (!storedUserStr) {
      clearAuthSessionUserSnapshot();
      clearWorkbenchSwrCache();
      return null;
    }
    const storedUser = JSON.parse(storedUserStr) as Partial<User> | null;
    if (!storedUser || typeof storedUser.id !== 'string' || !storedUser.id || storedUser.id !== sessionUser.id) {
      clearAuthSessionUserSnapshot();
      clearWorkbenchSwrCache();
      return null;
    }
  } catch {
    clearAuthSessionUserSnapshot();
    clearWorkbenchSwrCache();
    return null;
  }

  return sessionUser;
};

// Helper to attempt token refresh
const attemptTokenRefresh = async (
  setUser: (user: User | null) => void,
  ownsGeneration: () => boolean,
): Promise<boolean> => {
  const refreshed = await tryRefreshTokenSingleFlight();
  if (!refreshed || !ownsGeneration()) return false;

  // tryRefreshTokenSingleFlight already persisted tokens + user cache.
  const cachedUserStr = localStorage.getItem(CACHE_KEYS.USER);
  if (cachedUserStr) {
    try {
      const cachedUser = JSON.parse(cachedUserStr) as User;
      if (ownsGeneration()) setUser(cachedUser);
    } catch {
      // Corrupted cache - fallback to unauthenticated state.
      if (ownsGeneration()) setUser(null);
    }
  }

  return ownsGeneration();
};

export const AuthProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const initialOptimisticUserRef = React.useRef<User | null | undefined>(undefined);
  if (initialOptimisticUserRef.current === undefined) {
    initialOptimisticUserRef.current = getOptimisticBootUser();
  }
  const [user, setUserState] = useState<User | null>(initialOptimisticUserRef.current);
  const activeUserIdRef = React.useRef<string | null>(initialOptimisticUserRef.current?.id ?? null);
  const setUser = React.useCallback((next: User | null) => {
    const prevId = activeUserIdRef.current;
    const nextId = next?.id ?? null;
    if (prevId !== nextId && prevId !== null) {
      clearWorkbenchSwrCache();
    }
    if (nextId === null) {
      clearAuthSessionUserSnapshot();
    }
    activeUserIdRef.current = nextId;
    if (next) claimPreferredProjectType(next.id, { currentTabOnly: true });
    setUserState((current) => (areUsersEqual(current, next) ? current : next));
  }, []);
  const [loading, setLoading] = useState<boolean>(initialOptimisticUserRef.current === null);
  const previousUserIdRef = React.useRef<string | null>(null);
  const authGenerationRef = React.useRef(0);
  // Tracks the language already synced (backfilled or switched) for the current signed-in user
  // so StrictMode double-mounts or a racing background /api/auth/me response with null ui_language
  // never trigger duplicate PUT /api/auth/me/preferences requests for the same account.
  const syncedLanguageRef = React.useRef<{ userId: string; language: string } | null>(null);

  const ownsSession = React.useCallback((generation: number, accessToken: string, refreshToken: string | null) => (
    authGenerationRef.current === generation &&
    resolveOwnedAuthSession(accessToken, refreshToken) !== null
  ), []);

  // Initialize user from localStorage on mount with validation
  // Cache Strategy: Use cached user within TTL for instant load, validate in background
  useEffect(() => {
    const initializeAuth = async () => {
      const generation = authGenerationRef.current;
      let accessToken: string | null = null;
      let refreshToken: string | null = null;
      const ownsOriginalSession = () => (
        authGenerationRef.current === generation &&
        localStorage.getItem(CACHE_KEYS.ACCESS_TOKEN) === accessToken &&
        localStorage.getItem(CACHE_KEYS.REFRESH_TOKEN) === refreshToken
      );
      try {
        accessToken = localStorage.getItem(CACHE_KEYS.ACCESS_TOKEN);
        refreshToken = localStorage.getItem(CACHE_KEYS.REFRESH_TOKEN);

        // No token at all - nothing to validate, clear any stale cache
        if (!accessToken) {
          clearAuthState(setUser);
          return;
        }

        // Check for valid cached user (within 5m localStorage TTL or tab-scoped sessionStorage snapshot)
        const cachedUser = getOptimisticBootUser();

        if (cachedUser) {
          // Cache hit and valid - immediately set user for fast initial render
          logger.log('[Auth] Using cached user for non-blocking boot');
          setUser(cachedUser);
          setLoading(false);

          // Validate token in background to ensure freshness
          // This doesn't block the UI - user sees cached data immediately while /bootstrap runs in parallel
          void (async () => {
            try {
              const response = await fetch(`${getApiBase()}/api/auth/me`, {
                headers: { 'Authorization': `Bearer ${accessToken}` },
              });
              if (!ownsSession(generation, accessToken, refreshToken)) return;
              if (response.ok) {
                const serverUser = await response.json();
                if (!ownsSession(generation, accessToken, refreshToken)) return;
                const synced = syncedLanguageRef.current;
                const hydratedUser =
                  !supportedAccountLanguage(serverUser?.ui_language) &&
                  synced &&
                  synced.userId === serverUser?.id
                    ? { ...serverUser, ui_language: synced.language }
                    : serverUser;
                setUser(hydratedUser);
                saveUserCache(hydratedUser);
              } else if (response.status === 401 && ownsOriginalSession()) {
                if (refreshToken) {
                  const refreshed = await attemptTokenRefresh(
                    setUser,
                    () => authGenerationRef.current === generation,
                  );
                  if (!refreshed && ownsOriginalSession()) {
                    // Transient refresh failure (e.g. 503): drop optimistic session cache and require re-validation.
                    clearAuthSessionUserSnapshot();
                    clearWorkbenchSwrCache();
                    setUser(null);
                  }
                } else {
                  clearAuthState(setUser, 'background_validation_failed');
                }
              } else if (response.status === 403 && ownsOriginalSession()) {
                clearAuthState(setUser, 'background_validation_failed');
              } else if (await isInactiveUserAuthFailure(response) && ownsOriginalSession()) {
                clearAuthState(setUser, 'background_validation_failed');
              }
            } catch (error) {
              logger.warn('[Auth] Background validation failed (network error):', error);
            }
          })();
          return;
        }

        // Cache miss or expired - normal validation flow
        logger.log('[Auth] Cache miss or expired, validating token...');
        try {
          const response = await fetch(`${getApiBase()}/api/auth/me`, {
            headers: { 'Authorization': `Bearer ${accessToken}` },
          });
          if (!ownsSession(generation, accessToken, refreshToken)) return;

          if (response.ok) {
            // Token valid - use server response and cache it
            const serverUser = await response.json();
            if (!ownsSession(generation, accessToken, refreshToken)) return;
            saveUserCache(serverUser);
            setUser(serverUser);
            logger.log('[Auth] Token validated on init');
          } else if (!ownsOriginalSession()) {
            return;
          } else if (await isInactiveUserAuthFailure(response)) {
            if (ownsOriginalSession()) {
              clearAuthState(setUser, 'background_validation_failed');
            }
          } else if (response.status === 401 || response.status === 403) {
            // Token invalid - try refresh
            logger.log('[Auth] Token invalid on init, attempting refresh...');
            if (refreshToken) {
              const refreshed = await attemptTokenRefresh(
                setUser,
                () => authGenerationRef.current === generation,
              );
              if (refreshed) {
                logger.log('[Auth] Token refreshed on init');
              } else {
                logger.warn('[Auth] Token refresh failed on init');
                // Definitive rejection clears storage inside apiClient. If the
                // captured token remains, the failure was transient.
                if (ownsOriginalSession()) {
                  setUser(null);
                }
              }
            } else {
              clearAuthState(setUser);
            }
          } else {
            logger.warn('[Auth] Transient validation failure during init:', response.status);
            setUser(null);
          }
        } catch {
          // Network error - avoid cached user to prevent stale SSO state,
          // but preserve tokens because the failure may be transient.
          logger.warn('[Auth] Network error during init, marking unauthenticated without clearing tokens');
          if (accessToken && ownsOriginalSession()) setUser(null);
        }
      } catch (error) {
        logger.error('Failed to initialize auth:', error);
        if (ownsOriginalSession()) {
          clearAuthState(setUser);
        }
      } finally {
        setLoading(false);
      }
    };

    initializeAuth();
    return () => {
      authGenerationRef.current += 1;
    };
  }, [ownsSession, setUser]);

  // Keep auth state in sync when API client clears tokens (same-tab)
  useEffect(() => {
    const onLogout = () => {
      logger.log('[Auth] Logout event received');
      authGenerationRef.current += 1;
      clearApiEtagCache();
      clearPreloadedFileCache();
      clearThinkingBlockCache();
      clearAuthSessionUserSnapshot();
      clearWorkbenchSwrCache();
      clearKnownProjectTrees();
      setUser(null);
    };

    window.addEventListener('auth:logout', onLogout as EventListener);
    return () => {
      window.removeEventListener('auth:logout', onLogout as EventListener);
    };
  }, [setUser]);

  // The interface language follows the account across devices (see lib/accountLanguage).
  // A switch updates the signed-in user and its cache at once, so a reload inside the cache
  // window does not bring back the previous language.
  const signedInUserId = user?.id;
  const signedInUserIdRef = React.useRef<string | undefined>(signedInUserId);
  signedInUserIdRef.current = signedInUserId;
  const accountLanguage = user?.ui_language;
  const rememberAccountLanguage = React.useCallback((language: string) => {
    if (!signedInUserId || signedInUserIdRef.current !== signedInUserId) return;
    syncedLanguageRef.current = { userId: signedInUserId, language };
    setUserState(current => (current && current.id === signedInUserId ? { ...current, ui_language: language } : current));
    const cached = getValidCachedUser();
    if (cached && cached.id === signedInUserId) saveUserCache({ ...cached, ui_language: language });
  }, [signedInUserId]);
  useEffect(() => {
    if (!signedInUserId) {
      syncedLanguageRef.current = null;
      return;
    }
    const effectiveAccountLanguage =
      supportedAccountLanguage(accountLanguage) ??
      (syncedLanguageRef.current?.userId === signedInUserId
        ? syncedLanguageRef.current.language
        : accountLanguage);
    return syncAccountLanguage(
      i18next,
      effectiveAccountLanguage,
      rememberAccountLanguage,
      () => signedInUserIdRef.current === signedInUserId,
    );
  }, [signedInUserId, accountLanguage, rememberAccountLanguage]);

  useEffect(() => {
    if (loading) return;

    if (user) {
      identifyUser(user);
      previousUserIdRef.current = user.id;
      return;
    }

    if (previousUserIdRef.current) {
      resetAnalytics();
      previousUserIdRef.current = null;
    }
  }, [loading, user]);

  const login = useCallback(async (username: string, password: string) => {
    const generation = ++authGenerationRef.current;
    const data = await authApi.login(username, password);
    if (authGenerationRef.current !== generation) {
      throw new DOMException('Auth establishment superseded', 'AbortError');
    }

    // Store tokens and user data with cache timestamp
    localStorage.setItem(CACHE_KEYS.ACCESS_TOKEN, data.access_token);
    localStorage.setItem(CACHE_KEYS.REFRESH_TOKEN, data.refresh_token);
    saveUserCache(data.user);

    claimPreferredProjectType(data.user.id);
    setUser(data.user);
    trackEvent('login_success', {
      login_method: 'password',
      is_superuser: data.user.is_superuser,
    });
  }, [setUser]);

  const register = useCallback(async (email: string, password: string) => {
    // The verification email goes out in the language the visitor is using; the
    // server names the account after the email prefix.
    const data = await authApi.register({ email, password, language: getLocale(), acquisition: getAcquisition() });
    trackEvent('register_success', {
      method: 'password',
      email_verified: data.email_verified,
      entry_source: getEntrySource(),
    });

    // Return email and verification status for redirect
    return {
      email: data.email,
      email_verified: data.email_verified,
      verification_sent: data.verification_sent,
    };
  }, []);

  const logout = useCallback(() => {
    const accessToken = localStorage.getItem(CACHE_KEYS.ACCESS_TOKEN);
    authGenerationRef.current += 1;
    trackEvent('logout');
    resetAnalytics();
    // Listeners send what still needs this session (a running round's stop) before it is gone.
    window.dispatchEvent(new Event(AUTH_BEFORE_LOGOUT_EVENT));
    // The message of a round still running belongs to the account that is signing out.
    // (An expired session keeps it: the same account signs back in and sees its round.)
    clearPendingAgentRun();
    clearAuthState(setUser, 'user_initiated');
    if (accessToken) {
      void Promise.resolve(fetch(`${getApiBase()}/api/auth/logout`, {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${accessToken}` },
      })).catch((error) => logger.warn('[Auth] Server logout failed:', error));
    }
  }, [setUser]);

  const verifyEmail = useCallback(async (email: string, code: string) => {
    const generation = ++authGenerationRef.current;
    const data = await authApi.verifyEmail(email, code);
    if (authGenerationRef.current !== generation) {
      throw new DOMException('Auth establishment superseded', 'AbortError');
    }

    // Store tokens and user data with cache timestamp
    localStorage.setItem(CACHE_KEYS.ACCESS_TOKEN, data.access_token);
    localStorage.setItem(CACHE_KEYS.REFRESH_TOKEN, data.refresh_token);
    saveUserCache(data.user);

    claimPreferredProjectType(data.user.id);
    setUser(data.user);
    trackEvent('verify_email_success', {
      email_verified: data.user.email_verified,
    });
  }, [setUser]);

  const resendVerification = useCallback(async (email: string) => {
    return await authApi.resendVerification(email);
  }, []);

  const handleOAuthCallback = useCallback(async (
    accessToken: string,
    refreshToken: string,
    options: { isNewUser?: boolean } = {},
  ) => {
    const generation = ++authGenerationRef.current;
    // After OAuth callback, we need to fetch user info using the access token
    const response = await fetch(`${getApiBase()}/api/auth/me`, {
      headers: {
        'Authorization': `Bearer ${accessToken}`,
      },
    });

    if (!response.ok) {
      if (authGenerationRef.current !== generation) {
        throw new DOMException('Auth establishment superseded', 'AbortError');
      }
      clearAuthState(setUser, 'oauth_callback_failed');
      throw new Error('Failed to fetch user info');
    }

    const fetchedUser = await response.json();
    if (authGenerationRef.current !== generation) {
      throw new DOMException('Auth establishment superseded', 'AbortError');
    }

    // Store tokens and user data with cache timestamp
    localStorage.setItem(CACHE_KEYS.ACCESS_TOKEN, accessToken);
    localStorage.setItem(CACHE_KEYS.REFRESH_TOKEN, refreshToken);
    saveUserCache(fetchedUser);

    claimPreferredProjectType(fetchedUser.id);
    setUser(fetchedUser);
    const isNewUser = options.isNewUser === true;
    if (isNewUser) {
      // Google sign-ups never pass through register(); count them here.
      trackEvent('register_success', {
        method: 'google',
        email_verified: true,
        entry_source: getEntrySource(),
      });
    }
    trackEvent('oauth_callback_success', { is_new_user: isNewUser });
  }, [setUser]);

  const googleLogin = useCallback((options?: { redirectUrl?: string; planIntent?: PlanIntent | null }) => {
    // Check for redirect parameter from external apps
    const params = new URLSearchParams(window.location.search);
    const redirectUrl = options?.redirectUrl ?? params.get('redirect');
    saveOAuthPlanIntent(options?.planIntent);

    // Redirect to backend Google OAuth endpoint
    const googleAuthUrl = `${getApiBase()}/api/auth/google`;
    const url = new URL(googleAuthUrl);

    if (redirectUrl) {
      // Pass redirect parameter to backend OAuth flow
      url.searchParams.set('redirect', redirectUrl);
    }
    const acquisition = getAcquisition();
    if (acquisition) {
      // Recorded on the account if this Google sign-in creates one.
      url.searchParams.set('acq', JSON.stringify(acquisition));
    }
    const currentLanguage = supportedAccountLanguage(i18next.language);
    if (currentLanguage) {
      // Recorded on the account if this Google sign-in creates one.
      url.searchParams.set('lang', currentLanguage);
    }

    window.location.href = url.toString();
  }, []);

  const contextValue = useMemo<AuthContextType>(() => ({
    user,
    loading,
    login,
    register,
    logout,
    handleOAuthCallback,
    verifyEmail,
    resendVerification,
    googleLogin,
  }), [user, loading, login, register, logout, handleOAuthCallback, verifyEmail, resendVerification, googleLogin]);

  return (
    <AuthContext.Provider value={contextValue}>
      {children}
    </AuthContext.Provider>
  );
};

// eslint-disable-next-line react-refresh/only-export-components
export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};

// eslint-disable-next-line react-refresh/only-export-components
export const useOptionalAuth = (): AuthContextType | undefined => useContext(AuthContext);
