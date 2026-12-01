export const PLAN_INTENTS = ["free", "pro"] as const;

export type PlanIntent = (typeof PLAN_INTENTS)[number];

const PLAN_INTENT_SET = new Set<string>(PLAN_INTENTS);
const OAUTH_PLAN_INTENT_KEY = 'oauth_plan_intent';
const OAUTH_RETURN_TO_KEY = 'oauth_return_to';
const AUTH_LOOP_PATHS = new Set([
  '/login',
  '/register',
  '/auth/callback',
  '/verify-email',
  '/forgot-password',
  '/reset-password',
]);

/**
 * Normalize plan intent query param into a known value.
 *
 * Unknown values are treated as null to avoid unsafe redirects.
 */
export function normalizePlanIntent(rawPlan: string | null | undefined): PlanIntent | null {
  if (!rawPlan) return null;
  const normalized = rawPlan.trim().toLowerCase();
  if (!PLAN_INTENT_SET.has(normalized)) return null;
  return normalized as PlanIntent;
}

/**
 * Upgrade-funnel source for a sign-in or sign-up that started with a paid plan intent
 * (`/register?plan=pro`, `/login?plan=pro`, or the same through Google). The billing page
 * records its landing under it and the checkout keeps it as `upgrade_source`, so this path
 * is no longer counted as the billing page's own header button.
 */
export const AUTH_PLAN_INTENT_SOURCE = 'auth_plan_intent';

/** Where a signed-in author with a paid plan intent continues: billing, with the checkout open. */
export function planIntentBillingPath(planIntent: PlanIntent): string {
  return `/dashboard/billing?${new URLSearchParams({ plan: planIntent, source: AUTH_PLAN_INTENT_SOURCE }).toString()}`;
}

export function saveOAuthPlanIntent(rawPlan: string | null | undefined): void {
  const plan = normalizePlanIntent(rawPlan);
  if (plan) {
    sessionStorage.setItem(OAUTH_PLAN_INTENT_KEY, plan);
  } else {
    sessionStorage.removeItem(OAUTH_PLAN_INTENT_KEY);
  }
}

export function consumeOAuthPlanIntent(): PlanIntent | null {
  const plan = normalizePlanIntent(sessionStorage.getItem(OAUTH_PLAN_INTENT_KEY));
  sessionStorage.removeItem(OAUTH_PLAN_INTENT_KEY);
  return plan;
}

export type SavedOAuthReturnTarget = {
  path: string;
  owner?: string;
};

/**
 * Validate and normalize a relative in-app return path (pathname + search + hash).
 * Rejects protocol-relative URLs, external origins, backslashes, control chars,
 * and auth pages that would create a redirect loop.
 */
export function normalizeOAuthReturnPath(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || !trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
    return null;
  }
  if (trimmed.includes('\\')) return null;
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return null;
  }
  try {
    const parsed = new URL(trimmed, 'https://app.invalid');
    if (parsed.origin !== 'https://app.invalid') return null;
    if (!parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) return null;
    if (AUTH_LOOP_PATHS.has(parsed.pathname.toLowerCase())) return null;
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return null;
  }
}

/**
 * Persist a safe relative return target from Login's router state before
 * leaving the SPA for Google OAuth. Clears any stale stored target when absent
 * or invalid so unrelated logins never inherit an old redirect.
 */
export function saveOAuthReturnTarget(state: Record<string, unknown> | null | undefined): void {
  const from = state?.from as Partial<ReturnTarget> | undefined;
  const raw =
    from && typeof from.pathname === 'string'
      ? `${from.pathname}${typeof from.search === 'string' ? from.search : ''}${typeof from.hash === 'string' ? from.hash : ''}`
      : null;
  const normalized = normalizeOAuthReturnPath(raw);
  try {
    if (!normalized) {
      sessionStorage.removeItem(OAUTH_RETURN_TO_KEY);
      return;
    }
    const owner = typeof state?.[RETURN_OWNER_KEY] === 'string' ? state[RETURN_OWNER_KEY] : undefined;
    const payload: SavedOAuthReturnTarget = owner ? { path: normalized, owner } : { path: normalized };
    sessionStorage.setItem(OAUTH_RETURN_TO_KEY, JSON.stringify(payload));
  } catch {
    // Storage unavailable; OAuth login still completes and falls back to dashboard.
  }
}

/** Read and remove the stored OAuth return target once. */
export function consumeOAuthReturnTarget(): SavedOAuthReturnTarget | null {
  let raw: string | null = null;
  try {
    raw = sessionStorage.getItem(OAUTH_RETURN_TO_KEY);
    sessionStorage.removeItem(OAUTH_RETURN_TO_KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as { path?: unknown; owner?: unknown } | null;
    if (parsed && typeof parsed === 'object' && typeof parsed.path === 'string') {
      const path = normalizeOAuthReturnPath(parsed.path);
      if (!path) return null;
      const owner = typeof parsed.owner === 'string' ? parsed.owner : undefined;
      return owner ? { path, owner } : { path };
    }
  } catch {
    // Allow plain relative path strings in sessionStorage as well.
  }
  const path = normalizeOAuthReturnPath(raw);
  return path ? { path } : null;
}

/** Return the validated path only when unowned (cold deep-link) or owned by the signed-in account. */
export function resolveOAuthReturnPath(
  target: SavedOAuthReturnTarget | null | undefined,
  userId: string | null | undefined,
): string | null {
  if (!target) return null;
  const path = normalizeOAuthReturnPath(target.path);
  if (!path) return null;
  if (target.owner !== undefined && target.owner !== userId) return null;
  return path;
}

// Private router-entry provenance for a successful Login continuation.
export const LOGIN_ATTEMPT_KEY = 'zenstoryLoginAttempt';
export type LoginAttempt = { kind: 'login'; id: string };

// 登录后回跳目标（ProtectedRoute 写入的 router state `from`）的账号归属。
// 身份变化时 AuthIdentityQueryBoundary 会整棵重挂路由，组件内 state/ref 记不住
// 上一个账号，所以最近登录过的用户 id 放在模块内存里（按标签页、按页面加载）。
let lastSignedInUserId: string | null = null;

// 传 null 用于测试之间重置（同一测试文件共享模块状态）。
export function rememberSignedInUser(id: string | null): void {
  lastSignedInUserId = id;
}

export function lastSignedInUser(): string | null {
  return lastSignedInUserId;
}

export const RETURN_OWNER_KEY = 'fromUserId';

export type ReturnTarget = { pathname: string; search?: string; hash?: string; state?: object };

/**
 * 只把回跳目标交给它所属的账号：带归属且与当前登录账号不一致时丢弃，
 * 避免登出 A 再登入 B 时被送回 A 的项目。无归属（冷启动深链接）保持原行为。
 */
export function ownedReturnTarget(
  state: Record<string, unknown> | null | undefined,
  userId: string | null | undefined,
): ReturnTarget | undefined {
  const from = state?.from as Partial<ReturnTarget> | undefined;
  if (!from || typeof from.pathname !== 'string') return undefined;
  const owner = state?.[RETURN_OWNER_KEY];
  if (owner !== undefined && owner !== userId) return undefined;
  return from as ReturnTarget;
}
