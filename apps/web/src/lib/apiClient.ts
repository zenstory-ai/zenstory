/**
 * API Client with automatic authentication token handling.
 *
 * This module provides a centralized HTTP client for making authenticated API calls
 * to the backend. It handles:
 * - Automatic JWT token injection in Authorization header
 * - Token refresh when access tokens expire (401 responses)
 * - Request retry after successful token refresh
 * - Concurrent refresh request deduplication
 * - Network error resilience with cooldown mechanisms
 *
 * @module apiClient
 * @example
 * ```typescript
 * import { api } from './apiClient';
 *
 * // Simple GET request
 * const projects = await api.get<Project[]>('/api/v1/projects');
 *
 * // POST with data
 * const newProject = await api.post<Project>('/api/v1/projects', { name: 'My Novel' });
 * ```
 */

import i18next from 'i18next';
import { resolveApiErrorMessage, toUserErrorMessage } from './errorHandler';
import { resolveSupportedLocale, type LocaleLanguage } from './localeNamespaces';
import { logger } from './logger';
import { clearThinkingBlockCache } from './thinkingBlockCache';
import {
  clearAuthSessionUserSnapshot,
  clearWorkbenchSwrCache,
  writeAuthSessionUserSnapshot,
} from './workbenchSwrCache';
import { clearPreloadedFileCache } from './preloadedFileCache';

/**
 * Resolve the active UI language for request headers (`Accept-Language`) and
 * email language parameters. Prefers live `i18next.language`, falls back to
 * `localStorage('zenstory-language')`, and defaults to `'en'` (matching i18n fallback).
 */
export function getCurrentRequestLanguage(): LocaleLanguage {
  const active = resolveSupportedLocale(i18next.resolvedLanguage || i18next.language);
  if (active) {
    return active;
  }
  try {
    const stored = resolveSupportedLocale(localStorage.getItem('zenstory-language'));
    if (stored) {
      return stored;
    }
  } catch {
    // Ignore storage access errors.
  }
  return 'en';
}

/**
 * Dispatched on `window` just before a user-initiated sign-out clears the tokens, while
 * requests can still authenticate (a round in flight is stopped on this event).
 */
export const AUTH_BEFORE_LOGOUT_EVENT = 'auth:before-logout';

const API_BASE_RAW = import.meta.env.VITE_API_BASE_URL ||
  (import.meta.env.PROD
    ? window.location.origin
    : 'http://localhost:8000');

/**
 * Get the API base URL, auto-upgrading to HTTPS if needed.
 *
 * This function ensures that when the page is served over HTTPS,
 * API calls are also made over HTTPS to prevent mixed content errors.
 *
 * @returns The appropriate API base URL
 */
export function getApiBase(): string {
  if (window.location.protocol === 'https:' &&
      API_BASE_RAW.startsWith('http:')) {
    return API_BASE_RAW.replace('http:', 'https:');
  }
  return API_BASE_RAW;
}

/**
 * Global lock to prevent concurrent token refresh requests.
 * When multiple API calls fail with 401 simultaneously, this ensures only one
 * refresh request is sent while others wait for the result.
 */
let refreshPromise: Promise<boolean> | null = null;
let refreshPromiseToken: string | null = null;

/**
 * Timestamp of the last failed refresh attempt.
 * Used to implement cooldown and prevent infinite refresh loops.
 */
let lastRefreshFailTime = 0;
let lastFailedRefreshToken: string | null = null;
const refreshLineage = new Map<string, { accessToken: string; refreshToken: string }>();

type AuthTokens = { accessToken: string; refreshToken: string };

function rememberRefreshDescendant(previous: string, next: AuthTokens): void {
  for (const [ancestor, latest] of refreshLineage) {
    if (latest.refreshToken === previous) refreshLineage.set(ancestor, next);
  }
  refreshLineage.set(previous, next);
}

function readTokenClaims(token: string | null): Record<string, unknown> | null {
  try {
    if (!token || token.split('.').length !== 3) return null;
    const encoded = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const claims: unknown = JSON.parse(atob(encoded));
    return claims && typeof claims === 'object' && !Array.isArray(claims)
      ? claims as Record<string, unknown> : null;
  } catch { return null; }
}

/** Match local session ownership only; the API still verifies JWT signatures. */
function sharedRefreshDescendant(entryAccess: string | null, entryRefresh: string): AuthTokens | null {
  const accessToken = localStorage.getItem('access_token');
  const refreshToken = localStorage.getItem('refresh_token');
  if (!accessToken || !refreshToken || refreshToken === entryRefresh) return null;
  const original = readTokenClaims(entryRefresh);
  const originalAccess = readTokenClaims(entryAccess);
  const current = readTokenClaims(refreshToken);
  const currentAccess = readTokenClaims(accessToken);
  const now = Date.now() / 1000;
  if (
    !original || !current || !currentAccess || original.typ !== 'refresh' || current.typ !== 'refresh' ||
    currentAccess.typ !== 'access' || originalAccess?.typ !== 'access' ||
    typeof original.sub !== 'string' || originalAccess.sub !== original.sub ||
    current.sub !== original.sub || currentAccess.sub !== original.sub ||
    typeof original.family_id !== 'string' || !original.family_id || current.family_id !== original.family_id ||
    typeof original.jti !== 'string' || typeof current.jti !== 'string' || !current.jti || current.jti === original.jti ||
    typeof current.exp !== 'number' || current.exp <= now ||
    typeof currentAccess.exp !== 'number' || currentAccess.exp <= now
  ) return null;
  return { accessToken, refreshToken };
}

function adoptSharedRefresh(entryAccess: string | null, entryRefresh: string): boolean {
  const descendant = sharedRefreshDescendant(entryAccess, entryRefresh);
  if (!descendant) return false;
  rememberRefreshDescendant(entryRefresh, descendant);
  return true;
}

function waitForNextTask(): Promise<void> {
  return new Promise(resolve => {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
      channel.port1.close();
      channel.port2.close();
      resolve();
    };
    channel.port2.postMessage(undefined);
  });
}

/** Resolve only the captured token pair or its confirmed refresh descendant. */
export function resolveOwnedAuthSession(entryAccess: string | null, entryRefresh: string | null): {
  accessToken: string | null;
  refreshToken: string | null;
} | null {
  const accessToken = localStorage.getItem('access_token');
  const refreshToken = localStorage.getItem('refresh_token');
  if (accessToken === entryAccess && refreshToken === entryRefresh) {
    return { accessToken, refreshToken };
  }
  const descendant = entryAccess && entryRefresh ? refreshLineage.get(entryRefresh) : undefined;
  return descendant && accessToken === descendant.accessToken && refreshToken === descendant.refreshToken
    ? { accessToken, refreshToken }
    : entryRefresh ? sharedRefreshDescendant(entryAccess, entryRefresh) : null;
}

const isCredentialFailure = (status: number): boolean => status === 401 || status === 403;

/**
 * Cooldown period in milliseconds after a refresh failure.
 * Prevents rapid-fire refresh attempts that could overwhelm the server.
 * @constant {number}
 */
const REFRESH_COOLDOWN_MS = 5000; // 5 seconds cooldown after refresh failure

/**
 * Clear all authentication data from localStorage and notify listeners.
 *
 * Removes access token, refresh token, user data, and authentication
 * validation timestamp from localStorage. Dispatches a custom 'auth:logout'
 * event to notify AuthContext in the same tab.
 *
 * @param reason - Optional reason for clearing auth (e.g., 'refresh_failed', 'missing_token')
 * @fires window#auth:logout - Custom event with reason in detail
 *
 * @example
 * ```typescript
 * // Manual logout
 * clearAuthStorage('user_initiated');
 *
 * // Clear on token expiration
 * clearAuthStorage('token_expired');
 * ```
 */
const API_ETAG_CACHE_MAX_ENTRIES = 64;
/** ~2 MB estimated UTF-16 payload cap across all cached GET JSON responses. */
const API_ETAG_CACHE_MAX_BYTES = 2 * 1024 * 1024;

interface ApiEtagCacheEntry {
  etag: string;
  bodyText: string;
  bytes: number;
  userScope: string;
  path: string;
}

const apiEtagCache = new Map<string, ApiEtagCacheEntry>();
let apiEtagCacheBytes = 0;
let apiEtagCacheEpoch = 0;

function fnv1aHash(input: string): string {
  let hash = 2166136261;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(36);
}

function resolveEtagUserScope(accessToken: string | null): string {
  if (!accessToken) return 'anon';
  const claims = readTokenClaims(accessToken);
  if (typeof claims?.sub === 'string' && claims.sub.length > 0) {
    return `u:${claims.sub}`;
  }
  return `t:${fnv1aHash(accessToken)}`;
}

function normalizeEndpointPath(endpoint: string): string {
  return endpoint.split(/[?#]/, 1)[0];
}

function extractResourceCollectionPrefix(path: string): string {
  const parts = path.split('/').filter(Boolean);
  if (parts.length >= 3 && parts[0] === 'api' && parts[1] === 'v1') {
    return `/${parts[0]}/${parts[1]}/${parts[2]}`;
  }
  if (parts.length >= 2 && parts[0] === 'api') {
    return `/${parts[0]}/${parts[1]}`;
  }
  return path;
}

function deleteApiEtagCacheKey(key: string): void {
  const existing = apiEtagCache.get(key);
  if (!existing) return;
  apiEtagCache.delete(key);
  apiEtagCacheBytes = Math.max(0, apiEtagCacheBytes - existing.bytes);
}

function getApiEtagCacheEntry(key: string): ApiEtagCacheEntry | undefined {
  const entry = apiEtagCache.get(key);
  if (!entry) return undefined;
  // Touch LRU order
  apiEtagCache.delete(key);
  apiEtagCache.set(key, entry);
  return entry;
}

function setApiEtagCacheEntry(key: string, entry: ApiEtagCacheEntry): void {
  deleteApiEtagCacheKey(key);
  if (entry.bytes > API_ETAG_CACHE_MAX_BYTES) {
    return;
  }
  while (
    apiEtagCache.size >= API_ETAG_CACHE_MAX_ENTRIES ||
    apiEtagCacheBytes + entry.bytes > API_ETAG_CACHE_MAX_BYTES
  ) {
    const oldestKey = apiEtagCache.keys().next().value;
    if (oldestKey === undefined) break;
    deleteApiEtagCacheKey(oldestKey);
  }
  apiEtagCache.set(key, entry);
  apiEtagCacheBytes += entry.bytes;
}

function invalidateApiEtagCacheForMutation(userScope: string, endpoint: string): void {
  if (apiEtagCache.size === 0) return;
  const mutPath = normalizeEndpointPath(endpoint);
  const collectionPrefix = extractResourceCollectionPrefix(mutPath);
  const keysToDelete: string[] = [];

  for (const [key, entry] of apiEtagCache) {
    if (entry.userScope !== userScope) continue;
    const pathMatches =
      entry.path === mutPath ||
      entry.path.startsWith(`${mutPath}/`) ||
      mutPath.startsWith(`${entry.path}/`) ||
      entry.path === collectionPrefix ||
      entry.path.startsWith(`${collectionPrefix}/`) ||
      (collectionPrefix === '/api/v1/files' &&
        entry.path.startsWith('/api/v1/projects/') &&
        (entry.path.endsWith('/file-tree') || entry.path.endsWith('/bootstrap'))) ||
      (collectionPrefix === '/api/v1/public-skills' &&
        (entry.path === '/api/v1/skills' || entry.path.startsWith('/api/v1/skills/'))) ||
      (collectionPrefix === '/api/v1/materials' &&
        (entry.path.startsWith('/api/v1/subscription/') ||
          (entry.path.startsWith('/api/v1/projects/') && entry.path.endsWith('/file-tree')))) ||
      (collectionPrefix === '/api/v1/payments' &&
        entry.path.startsWith('/api/v1/subscription/')) ||
      (collectionPrefix === '/api/v1/projects' &&
        entry.path.startsWith('/api/v1/files/')) ||
      ((collectionPrefix === '/api/v1/agent' || collectionPrefix === '/api/v1/chat') &&
        entry.path.startsWith('/api/v1/subscription/'));
    if (pathMatches) {
      keysToDelete.push(key);
    }
  }

  for (const key of keysToDelete) {
    deleteApiEtagCacheKey(key);
  }
}

/**
 * Purge all cached ETag/304 GET responses (called on logout and account switch).
 */
export function clearApiEtagCache(): void {
  apiEtagCacheEpoch += 1;
  apiEtagCache.clear();
  apiEtagCacheBytes = 0;
}

function normalizeHeadersToRecord(headers: HeadersInit | undefined): Record<string, string> {
  const result: Record<string, string> = {};
  if (!headers) return result;
  if (headers instanceof Headers) {
    headers.forEach((value, key) => {
      result[key] = value;
    });
  } else if (Array.isArray(headers)) {
    for (const [key, value] of headers) {
      result[key] = value;
    }
  } else {
    Object.assign(result, headers);
  }
  return result;
}

function getHeaderIgnoreCase(headers: Record<string, string>, name: string): string | undefined {
  const lower = name.toLowerCase();
  for (const [key, value] of Object.entries(headers)) {
    if (key.toLowerCase() === lower) return value;
  }
  return undefined;
}

export function clearAuthStorage(reason?: string): void {
  refreshLineage.clear();
  clearApiEtagCache();
  clearPreloadedFileCache();
  clearThinkingBlockCache();
  localStorage.removeItem('access_token');
  localStorage.removeItem('refresh_token');
  localStorage.removeItem('user');
  localStorage.removeItem('auth_validated_at'); // Clear cache timestamp
  clearAuthSessionUserSnapshot();
  clearWorkbenchSwrCache();

  // Notify AuthContext to update state (same-tab)
  window.dispatchEvent(
    new CustomEvent('auth:logout', {
      detail: {
        reason: reason || 'unknown',
      },
    }),
  );
}

/**
 * Attempt to refresh the access token using the stored refresh token.
 *
 * This function implements several safety mechanisms:
 * - **Cooldown**: Skips refresh if a recent attempt failed (5s cooldown)
 * - **Deduplication**: Returns existing promise if refresh is already in progress
 * - **Network resilience**: Does NOT clear tokens on network errors
 * - **State cleanup**: Clears tokens only when refresh is definitively rejected
 *
 * @returns Promise resolving to `true` if refresh succeeded, `false` otherwise
 *
 * @example
 * ```typescript
 * const refreshed = await tryRefreshToken();
 * if (refreshed) {
 *   // New access token is now in localStorage
 *   const newToken = getAccessToken();
 * }
 * ```
 */
export async function tryRefreshToken(): Promise<boolean> {
  const refreshToken = localStorage.getItem('refresh_token');
  const entryAccess = localStorage.getItem('access_token');

  // Check if we're in cooldown period after a recent refresh failure
  if (
    refreshToken === lastFailedRefreshToken &&
    Date.now() - lastRefreshFailTime < REFRESH_COOLDOWN_MS
  ) {
    logger.warn('[Auth] Refresh in cooldown, skipping refresh attempt');
    return false;
  }

  if (!refreshToken) {
    logger.warn('[Auth] No refresh token available');
    return false;
  }

  // Wait for any ongoing refresh to complete
  if (refreshPromise) {
    logger.log('[Auth] Waiting for ongoing token refresh...');
    if (refreshPromiseToken === refreshToken) return refreshPromise;
    await refreshPromise;
    if (localStorage.getItem('refresh_token') !== refreshToken) return false;
    return tryRefreshToken();
  }

  // This request is responsible for performing the refresh
  logger.log('[Auth] Starting token refresh...');
  refreshPromiseToken = refreshToken;
  refreshPromise = (async () => {
    try {
      const refreshUnderLock = async (): Promise<boolean> => {
        if (localStorage.getItem('refresh_token') !== refreshToken) {
          return adoptSharedRefresh(entryAccess, refreshToken);
        }
        const response = await fetch(`${getApiBase()}/api/auth/refresh`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });

        if (response.ok) {
          const data = await response.json();
          if (localStorage.getItem('refresh_token') !== refreshToken) {
            logger.warn('[Auth] Ignoring stale token refresh result');
            return false;
          }
          localStorage.setItem('access_token', data.access_token);
          localStorage.setItem('refresh_token', data.refresh_token);
          localStorage.setItem('user', JSON.stringify(data.user));
          localStorage.setItem('auth_validated_at', Date.now().toString()); // Update cache timestamp
          writeAuthSessionUserSnapshot(data.user);
          lastFailedRefreshToken = null;
          rememberRefreshDescendant(refreshToken, {
            accessToken: data.access_token,
            refreshToken: data.refresh_token,
          });
          logger.log('[Auth] Token refresh successful');
          return true;
        } else {
          if (response.status === 409 && adoptSharedRefresh(entryAccess, refreshToken)) return true;
          logger.warn('[Auth] Token refresh failed', response.status);
          lastRefreshFailTime = Date.now();
          lastFailedRefreshToken = refreshToken;
          if (
            isCredentialFailure(response.status) &&
            localStorage.getItem('refresh_token') === refreshToken
          ) {
            clearAuthStorage('refresh_failed');
          }
          return false;
        }
      };
      if (!navigator.locks) return await refreshUnderLock();
      return await navigator.locks.request('zenstory-auth-refresh', async () => {
        let refreshed = false;
        try {
          refreshed = await refreshUnderLock();
        } finally {
          // Firefox publishes localStorage writes at task checkpoints, not when
          // this promise settles. Keep the same lock until that task has ended.
          await waitForNextTask();
        }
        return refreshed && resolveOwnedAuthSession(entryAccess, refreshToken) !== null;
      });
    } catch (error) {
      logger.error('[Auth] Token refresh network error:', error);
      lastRefreshFailTime = Date.now();
      lastFailedRefreshToken = refreshToken;
      // Do NOT clear tokens on network error - network is transient
      // User can retry later when network recovers
      return false;
    } finally {
      refreshPromise = null;
      refreshPromiseToken = null;
    }
  })();

  return refreshPromise;
}

/**
 * Result of token validation returned by {@link validateToken}.
 *
 * @interface TokenValidationResult
 * @property {boolean} valid - Whether the token is valid
 * @property {unknown} [user] - User data returned from /api/auth/me if token is valid
 * @property {boolean} [isNetworkError] - True if validation failed due to network error
 *                                        (distinguishes from invalid token scenarios)
 */
export interface TokenValidationResult {
  valid: boolean;
  user?: unknown;
  isNetworkError?: boolean;  // Distinguish network errors from invalid tokens
}

/**
 * Validate current access token by calling the /api/auth/me endpoint.
 *
 * This function checks if the stored access token is still valid by making
 * an authenticated request to the backend. It distinguishes between:
 * - **Valid tokens**: Returns user data
 * - **Invalid/expired tokens**: Returns valid=false without network error
 * - **Network errors**: Returns valid=false with isNetworkError=true
 *
 * The distinction allows callers to handle network issues gracefully
 * without forcing re-authentication.
 *
 * @returns Promise resolving to validation result with optional user data
 *
 * @example
 * ```typescript
 * const result = await validateToken();
 * if (result.valid) {
 *   logger.log('User:', result.user);
 * } else if (result.isNetworkError) {
 *   // Network issue - may want to retry or proceed optimistically
 *   logger.log('Network error during validation');
 * } else {
 *   // Token is definitely invalid - need to re-authenticate
 *   redirectToLogin();
 * }
 * ```
 */
export async function validateToken(): Promise<TokenValidationResult> {
  const accessToken = localStorage.getItem('access_token');

  if (!accessToken) {
    return { valid: false };
  }

  try {
    const response = await fetch(`${getApiBase()}/api/auth/me`, {
      headers: {
        'Authorization': `Bearer ${accessToken}`,
      },
    });

    if (response.ok) {
      const user = await response.json();
      return { valid: true, user, isNetworkError: false };
    }

    return {
      valid: false,
      isNetworkError: !isCredentialFailure(response.status),
    };
  } catch (error) {
    logger.warn('[Auth] Network error during token validation:', error);
    // Network error - distinguish from invalid token
    // Caller may want to try refresh or proceed optimistically
    return { valid: false, isNetworkError: true };
  }
}

/**
 * Get the current access token from localStorage.
 *
 * Returns the raw JWT access token string, or null if not authenticated.
 * Use this when you need direct access to the token (e.g., for WebSocket auth).
 *
 * @returns The access token string, or null if not stored
 *
 * @example
 * ```typescript
 * const token = getAccessToken();
 * if (token) {
 *   websocket.send({ type: 'auth', token });
 * }
 * ```
 */
export function getAccessToken(): string | null {
  return localStorage.getItem('access_token');
}

/**
 * Error codes whose string `error_detail` is a user-facing reason worth
 * showing after the localized headline (the generic headline alone would not
 * tell the user what to fix).
 */
export const ERROR_CODES_WITH_REASON: ReadonlySet<string> = new Set([
  'ERR_SKILL_PACKAGE_INVALID',
  'ERR_SKILL_PACKAGE_TOO_LARGE',
]);

/**
 * Custom error class for API errors with HTTP status code.
 *
 * Extends the standard Error class with an HTTP status code for better
 * error handling. Automatically translates error codes (starting with 'ERR_')
 * using the i18n error handler.
 *
 * @extends Error
 *
 * @example
 * ```typescript
 * try {
 *   await api.get('/api/v1/protected');
 * } catch (error) {
 *   if (error instanceof ApiError) {
 *     logger.log(`Status: ${error.status}, Message: ${error.message}`);
 *     if (error.status === 404) {
 *       handleNotFound();
 *     }
 *   }
 * }
 * ```
 */
export class ApiError extends Error {
  /**
   * HTTP status code from the failed response.
   * @type {number}
   */
  public status: number;

  /**
   * Raw backend error token/message before i18n translation.
   * Useful for programmatic branching (e.g. upgrade prompts).
   */
  public rawMessage: string;

  /**
   * Backend error code when available (e.g. ERR_QUOTA_PROJECTS_EXCEEDED).
   */
  public errorCode?: string;

  /**
   * Structured `error_detail` payload from the backend, when it is an object.
   *
   * Some errors carry machine-readable context that the caller must act on —
   * e.g. a 409 `ERR_RESOURCE_CONFLICT` from `PUT /files/{id}` ships
   * `{ reason: "stale_write", current_content, current_updated_at }` so the
   * editor can refresh instead of silently losing the user's edit. Flattening
   * everything into a string would throw that away.
   */
  public details?: Record<string, unknown>;

  /**
   * Plain-text `error_detail` from the backend, when it is a string.
   *
   * For codes in {@link ERROR_CODES_WITH_REASON} this is the user-facing reason
   * (e.g. which file in a skill package is invalid) and is appended to the
   * localized headline in `message`.
   */
  public detailText?: string;

  /**
   * Create a new ApiError.
   *
   * @param status - HTTP status code (e.g., 401, 404, 500)
   * @param message - Error message or error code (will be translated if starts with 'ERR_')
   * @param details - Structured error_detail object when the backend provides one
   * @param detailText - String error_detail when the backend provides one
   */
  constructor(
    status: number,
    message: string,
    details?: Record<string, unknown>,
    detailText?: string,
  ) {
    const normalized = message.trim();
    const headline = toUserErrorMessage(normalized);
    const reason = detailText?.trim() || undefined;
    super(
      reason && reason !== normalized && ERROR_CODES_WITH_REASON.has(normalized)
        ? `${headline}: ${reason}`
        : headline,
    );
    this.status = status;
    this.name = 'ApiError';
    this.rawMessage = normalized;
    this.errorCode = normalized.startsWith('ERR_') ? normalized : undefined;
    this.details = details;
    this.detailText = reason;
  }
}

/**
 * The object form of a failed response's `error_detail` (e.g. a 409's
 * current_content, the address to verify, the seconds to wait), or undefined.
 */
export function errorDetailObject(errorData: unknown): Record<string, unknown> | undefined {
  const rawDetail = (errorData as Record<string, unknown> | null)?.error_detail;
  return rawDetail && typeof rawDetail === 'object' && !Array.isArray(rawDetail)
    ? (rawDetail as Record<string, unknown>)
    : undefined;
}

/**
 * Build an ApiError from a failed response's parsed JSON body (or null when
 * the body could not be parsed).
 */
export function apiErrorFromPayload(status: number, errorData: unknown): ApiError {
  const errorMessage = resolveApiErrorMessage(errorData, `API error: ${status}`);
  const rawDetail = (errorData as Record<string, unknown> | null)?.error_detail;
  // 保留结构化的 error_detail：409 冲突等场景需要里面的 current_content /
  // current_updated_at 才能正确恢复，压成一句文案就没法用了
  const details = errorDetailObject(errorData);
  const detailText = typeof rawDetail === 'string' ? rawDetail : undefined;
  return new ApiError(status, errorMessage, details, detailText);
}

/**
 * Parse a failed HTTP response body (when valid JSON) into a structured ApiError.
 */
export async function readApiError(response: Response): Promise<ApiError> {
  let errorData: unknown = null;
  try {
    errorData = await response.json();
  } catch {
    // Non-JSON gateway or proxy error body; fall back to status-based ApiError
  }
  return apiErrorFromPayload(response.status, errorData);
}

export interface AuthenticatedFetchOptions {
  /**
   * Inject `Accept-Language` from `localStorage.getItem('zenstory-language') || 'zh'`
   * unless already provided by the caller's headers.
   */
  includeLanguage?: boolean;
  /**
   * Clear auth storage when a 401 cannot be recovered because entry tokens are missing
   * or the post-refresh retry still returns 401 while the caller owns the session.
   */
  clearOnUnrecoverable401?: boolean;
  /**
   * If set and a 401 cannot be recovered via token refresh while the caller still owns
   * the session, clear auth storage with this reason (e.g. `'agent_auth_failed'`).
   */
  clearOnRefreshFailureReason?: string;
  /**
   * Observer invoked on each HTTP response (attempt 0 = initial, attempt 1 = post-refresh retry).
   */
  onResponse?: (response: Response, attempt: number) => void;
}

/**
 * Execute an authenticated `fetch` against the API base URL with single-flight,
 * session-owned 401 token refresh and one retry.
 *
 * Preserves multi-tab `resolveOwnedAuthSession` lineage so a late 401 from an
 * obsolete session can never refresh, replay under, or clear a replacement session.
 */
export async function authenticatedFetch(
  endpoint: string,
  init: RequestInit = {},
  options: AuthenticatedFetchOptions = {},
): Promise<Response> {
  const entryAccess = getAccessToken();
  const entryRefresh = localStorage.getItem('refresh_token');

  const baseHeaders: Record<string, string> = {};
  if (options.includeLanguage) {
    baseHeaders['Accept-Language'] = getCurrentRequestLanguage();
  }
  if (init.headers) {
    if (init.headers instanceof Headers) {
      init.headers.forEach((value, key) => {
        baseHeaders[key] = value;
      });
    } else if (Array.isArray(init.headers)) {
      for (const [key, value] of init.headers) {
        baseHeaders[key] = value;
      }
    } else {
      Object.assign(baseHeaders, init.headers);
    }
  }

  const fetchOnce = async (accessToken: string | null): Promise<Response> => {
    const headers: Record<string, string> = {
      ...baseHeaders,
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    };
    return fetch(`${getApiBase()}${endpoint}`, {
      ...init,
      headers: Object.keys(headers).length > 0 ? headers : undefined,
    });
  };

  let response = await fetchOnce(entryAccess);
  options.onResponse?.(response, 0);

  if (response.status === 401) {
    const currentAccessToken = localStorage.getItem('access_token');
    const currentRefreshToken = localStorage.getItem('refresh_token');
    const stillOwnsRequestSession =
      currentAccessToken === entryAccess &&
      currentRefreshToken === entryRefresh;
    const initialOwnedSession = resolveOwnedAuthSession(entryAccess, entryRefresh);

    if (!stillOwnsRequestSession && !initialOwnedSession) {
      return response;
    }

    if (!entryAccess || !entryRefresh) {
      if (options.clearOnUnrecoverable401 && stillOwnsRequestSession) {
        clearAuthStorage('missing_token');
      } else if (options.clearOnRefreshFailureReason && initialOwnedSession) {
        clearAuthStorage(options.clearOnRefreshFailureReason);
      }
      return response;
    }

    let ownedSession = initialOwnedSession;
    if (ownedSession?.accessToken && ownedSession.refreshToken) {
      if (
        ownedSession.accessToken === entryAccess &&
        ownedSession.refreshToken === entryRefresh
      ) {
        const refreshed = await tryRefreshToken();
        ownedSession = refreshed ? resolveOwnedAuthSession(entryAccess, entryRefresh) : null;
      }
      if (ownedSession?.accessToken && ownedSession.refreshToken) {
        const { accessToken: retryAccess, refreshToken: retryRefresh } = ownedSession;
        response = await fetchOnce(retryAccess);
        options.onResponse?.(response, 1);
        if (
          response.status === 401 &&
          options.clearOnUnrecoverable401 &&
          localStorage.getItem('access_token') === retryAccess &&
          localStorage.getItem('refresh_token') === retryRefresh
        ) {
          clearAuthStorage('retry_still_unauthorized');
        }
        return response;
      }
    }

    if (
      options.clearOnRefreshFailureReason &&
      resolveOwnedAuthSession(entryAccess, entryRefresh)
    ) {
      clearAuthStorage(options.clearOnRefreshFailureReason);
    }
  }

  return response;
}

/**
 * Make an authenticated API call with automatic token handling.
 *
 * This is the core HTTP client function that:
 * 1. Injects the Authorization header with the access token
 * 2. Adds Accept-Language header for i18n
 * 3. Automatically retries with token refresh on 401 responses
 * 4. Throws typed ApiError for non-successful responses
 *
 * For most use cases, prefer the convenience methods in the {@link api} object.
 *
 * @typeParam T - Expected response type
 * @param endpoint - API endpoint path (e.g., '/api/v1/projects')
 * @param options - Fetch options (method, headers, body, etc.)
 * @returns Promise resolving to parsed JSON response of type T
 * @throws {ApiError} On HTTP errors (includes status code)
 *
 * @example
 * ```typescript
 * // GET request
 * const user = await apiCall<User>('/api/v1/users/me');
 *
 * // POST request
 * const created = await apiCall<Project>('/api/v1/projects', {
 *   method: 'POST',
 *   body: JSON.stringify({ name: 'New Project' }),
 * });
 * ```
 */
export async function apiCall<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const method = (options.method || 'GET').toUpperCase();
  const isMutating =
    method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE';
  const callerHeaders = normalizeHeadersToRecord(options.headers);
  const requestHeaders: Record<string, string> = {
    'Content-Type': 'application/json',
    ...callerHeaders,
  };

  const entryAccess = getAccessToken();
  const entryRefresh = localStorage.getItem('refresh_token');
  const userScope = resolveEtagUserScope(entryAccess);
  const requestLang =
    getHeaderIgnoreCase(requestHeaders, 'accept-language') ?? getCurrentRequestLanguage();
  const canUseEtagCache =
    method === 'GET' &&
    options.cache !== 'no-store' &&
    getHeaderIgnoreCase(callerHeaders, 'if-none-match') === undefined;
  const cacheKey = `${userScope}\0${requestLang}\0${getApiBase()}${endpoint}`;
  const etagEpoch = apiEtagCacheEpoch;
  const cachedEntry = canUseEtagCache ? getApiEtagCacheEntry(cacheKey) : undefined;

  if (cachedEntry) {
    requestHeaders['If-None-Match'] = cachedEntry.etag;
  }

  const response = await authenticatedFetch(
    endpoint,
    {
      ...options,
      headers: requestHeaders,
    },
    {
      includeLanguage: true,
      clearOnUnrecoverable401: true,
    },
  );

  if (isMutating) {
    invalidateApiEtagCacheForMutation(userScope, endpoint);
    const postScope = resolveEtagUserScope(getAccessToken());
    if (postScope !== userScope) {
      invalidateApiEtagCacheForMutation(postScope, endpoint);
    }
  }

  if (response.status === 401) {
    throw new ApiError(401, 'Not authenticated');
  }

  if (response.status === 304 && cachedEntry) {
    return JSON.parse(cachedEntry.bodyText) as T;
  }

  if (!response.ok) {
    throw await readApiError(response);
  }

  if (canUseEtagCache && response.status === 200) {
    const responseEtag =
      response.headers && typeof response.headers.get === 'function'
        ? response.headers.get('etag')?.trim() || null
        : null;
    const stillOwnsScope = entryAccess
      ? resolveOwnedAuthSession(entryAccess, entryRefresh) !== null
      : !getAccessToken();

    if (responseEtag && stillOwnsScope && etagEpoch === apiEtagCacheEpoch) {
      let bodyText: string;
      let parsed: T;
      if (typeof response.text === 'function') {
        bodyText = await response.text();
        parsed = JSON.parse(bodyText) as T;
      } else {
        parsed = (await response.json()) as T;
        bodyText = JSON.stringify(parsed);
      }
      const stillOwnsAfterRead = entryAccess
        ? resolveOwnedAuthSession(entryAccess, entryRefresh) !== null
        : !getAccessToken();
      if (stillOwnsAfterRead && etagEpoch === apiEtagCacheEpoch) {
        setApiEtagCacheEntry(cacheKey, {
          etag: responseEtag,
          bodyText,
          bytes: bodyText.length * 2,
          userScope,
          path: normalizeEndpointPath(endpoint),
        });
      }
      return parsed;
    }

    if (cachedEntry && !responseEtag) {
      deleteApiEtagCacheKey(cacheKey);
    }
  }

  return response.json();
}

/**
 * Typed API client with convenience methods for common HTTP operations.
 *
 * Provides a cleaner interface over {@link apiCall} with pre-configured
 * methods for GET, POST, PUT, PATCH, and DELETE requests.
 *
 * All methods:
 * - Are type-safe with generic response types
 * - Automatically handle authentication
 * - Support optional RequestInit overrides
 *
 * @example
 * ```typescript
 * import { api } from './apiClient';
 *
 * // GET - fetch all projects
 * const projects = await api.get<Project[]>('/api/v1/projects');
 *
 * // POST - create new project
 * const newProject = await api.post<Project>('/api/v1/projects', {
 *   name: 'My Novel',
 *   description: 'A mystery thriller'
 * });
 *
 * // PUT - full update
 * await api.put(`/api/v1/projects/${id}`, { name: 'Updated Name' });
 *
 * // PATCH - partial update
 * await api.patch(`/api/v1/projects/${id}`, { description: 'New desc' });
 *
 * // DELETE - remove resource
 * await api.delete(`/api/v1/projects/${id}`);
 * ```
 */
export const api = {
  /**
   * Make a GET request.
   *
   * @typeParam T - Expected response type
   * @param endpoint - API endpoint path
   * @param options - Optional fetch options
   * @returns Promise resolving to parsed response
   */
  get: <T>(endpoint: string, options?: RequestInit) =>
    apiCall<T>(endpoint, { ...options, method: 'GET' }),

  /**
   * Make a POST request to create a resource.
   *
   * @typeParam T - Expected response type
   * @param endpoint - API endpoint path
   * @param data - Request body data (will be JSON stringified)
   * @param options - Optional fetch options
   * @returns Promise resolving to parsed response
   */
  post: <T>(endpoint: string, data?: unknown, options?: RequestInit) =>
    apiCall<T>(endpoint, {
      ...options,
      method: 'POST',
      body: data ? JSON.stringify(data) : undefined,
    }),

  /**
   * Make a PUT request to fully update a resource.
   *
   * @typeParam T - Expected response type
   * @param endpoint - API endpoint path
   * @param data - Request body data (will be JSON stringified)
   * @param options - Optional fetch options
   * @returns Promise resolving to parsed response
   */
  put: <T>(endpoint: string, data?: unknown, options?: RequestInit) =>
    apiCall<T>(endpoint, {
      ...options,
      method: 'PUT',
      body: data ? JSON.stringify(data) : undefined,
    }),

  /**
   * Make a PATCH request to partially update a resource.
   *
   * @typeParam T - Expected response type
   * @param endpoint - API endpoint path
   * @param data - Request body data (will be JSON stringified)
   * @param options - Optional fetch options
   * @returns Promise resolving to parsed response
   */
  patch: <T>(endpoint: string, data?: unknown, options?: RequestInit) =>
    apiCall<T>(endpoint, {
      ...options,
      method: 'PATCH',
      body: data ? JSON.stringify(data) : undefined,
    }),

  /**
   * Make a DELETE request to remove a resource.
   *
   * @typeParam T - Expected response type
   * @param endpoint - API endpoint path
   * @param options - Optional fetch options
   * @returns Promise resolving to parsed response
   */
  delete: <T>(endpoint: string, options?: RequestInit) =>
    apiCall<T>(endpoint, { ...options, method: 'DELETE' }),
};
