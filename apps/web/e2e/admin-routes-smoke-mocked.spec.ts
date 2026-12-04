import { expect, test, type Page } from '@playwright/test';
import {
  EMPTY_PAGE,
  GROWTH_DASHBOARD,
  MOCK_STAMP,
  STANDARD_USER,
  bootstrapAdminSession as bootstrapBaseAdminSession,
  buildStageLatencyPayload,
  buildUxHealthPayload,
  mockJson,
} from './fixtures/mock-api';

const USAGE_METRICS = {
  calls: 2, cache_hit_tokens: 1000, cache_miss_tokens: 200, output_tokens: 50,
  cost_cny: '0.0010', peak_cost_cny: '0.0000', offpeak_cost_cny: '0.0010',
};
const USAGE_PERIOD = {
  timezone: 'Asia/Shanghai', period_start: '2026-10-07', period_end: '2026-10-07',
  pricing_version: 'deepseek-flash-2026-10',
  prices: { peak: { cache_hit: '0.04', cache_miss: '2', output: '8' }, offpeak: { cache_hit: '0.02', cache_miss: '1', output: '4' } },
};

const STATIC_GET_ROUTES: Record<string, unknown> = {
  '/api/admin/dashboard/growth': GROWTH_DASHBOARD,
  '/api/admin/dashboard/ux-health': buildUxHealthPayload(),
  '/api/admin/prompts': [],
  '/api/admin/plans': [],
  '/api/admin/skills/pending': [],
  '/api/admin/usage/summary': {
    window: 'today', ...USAGE_PERIOD,
    totals: { users: 1, ...USAGE_METRICS },
    by_source: [{ source: 'agent', ...USAGE_METRICS }],
    daily: [{ date: '2026-10-07', users: 1, ...USAGE_METRICS }],
  },
  '/api/admin/usage/users': {
    window: 'today', ...USAGE_PERIOD,
    items: [{ user_id: 'user-1', username: 'writer', email: 'writer@example.com', last_used_at: '2026-10-07T01:00:00Z', ...USAGE_METRICS }],
    total: 1, page: 1, page_size: 20,
  },
  '/api/admin/dashboard/stats': {
    total_users: 43, active_users: 31, new_users_today: 4, total_projects: 20, author_created_projects: 14,
    auto_initialized_projects: 6, total_inspirations: 5, pending_inspirations: 1, active_subscriptions: 8,
    pro_users: 8, total_points_in_circulation: 1200, today_check_ins: 10, active_invite_codes: 3, week_referrals: 2,
  },
  '/api/admin/dashboard/activation-funnel': {
    window_days: 7, period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z', steps: [], activation_rate: 0,
  },
  '/api/admin/dashboard/upgrade-conversion': {
    window_days: 7, period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z',
    total_conversions: 0, paid_conversions: 0, unattributed_conversions: 0, sources: [], channels: [],
    after_ai_quota_wall_conversions: 0, paid_after_ai_quota_wall_conversions: 0,
  },
  '/api/admin/dashboard/upgrade-funnel': {
    window_days: 7, period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z',
    totals: { expose: 0, click: 0, conversion: 0 }, sources: [], surfaces: [],
  },
  '/api/admin/dashboard/acquisition': {
    window_days: 30, period_start: '2026-02-07T00:00:00Z', period_end: '2026-03-08T00:00:00Z',
    total_signups: 0, attributed_signups: 0, channels: [], sources: [],
  },
  '/api/admin/audit-logs': EMPTY_PAGE,
  '/api/admin/users': { items: [STANDARD_USER], total: 1 },
  '/api/admin/subscriptions': EMPTY_PAGE,
  '/api/admin/quota/usage': {
    period_start: MOCK_STAMP, period_end: '2026-04-01T00:00:00Z',
    material_decompositions: 0, inspiration_copies: 0, skills_created: 0,
  },
  '/api/admin/points/stats': { total_points_issued: 0, total_points_spent: 0, total_points_expired: 0, active_users_with_points: 0 },
  '/api/admin/payment-orders': { ...EMPTY_PAGE, needs_attention_total: 0 },
  '/api/admin/codes': EMPTY_PAGE,
  '/api/admin/inspirations': { items: [], total: 0 },
  '/api/admin/feedback': { items: [], total: 0 },
  '/api/admin/feedback/chat-votes': {
    days: 7, timezone: 'Asia/Shanghai', period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z',
    summary: { up: 0, down: 0, total_votes: 0, up_rate: null, preset_counts: [] }, ...EMPTY_PAGE,
  },
  '/api/admin/check-in/stats': { today_count: 0, yesterday_count: 0, week_total: 0, streak_distribution: {} },
  '/api/admin/check-in/records': EMPTY_PAGE,
  '/api/admin/referrals/stats': { total_codes: 0, active_codes: 0, total_referrals: 0, successful_referrals: 0, pending_rewards: 0, total_points_awarded: 0 },
  '/api/admin/invites': EMPTY_PAGE,
  '/api/admin/referrals/rewards': EMPTY_PAGE,
  '/api/admin/announcements/current': {
    exists: false, enabled: false, title: '', description: '', action_label: null, action_url: null, version: 0, updated_at: null,
  },
};

async function bootstrapAdminSession(page: Page) {
  await bootstrapBaseAdminSession(page);

  await page.route('**/api/admin/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const { pathname } = url;

    if (request.method() === 'GET') {
      if (pathname in STATIC_GET_ROUTES) return mockJson(route, STATIC_GET_ROUTES[pathname]);

      if (pathname.endsWith('/api/admin/usage/models')) {
        const source = url.searchParams.get('source');
        const dist = (p50: number | null, p95: number | null, samples: number) => ({ p50, p95, samples });
        const row = {
          attempts: 10, success: 4, error: 3, timeout: 1, cancelled: 1, not_recorded: 1, success_rate: 0.5,
          latency_ms: dist(5000, 20000, 4), ttft_ms: dist(850, 4000, 3), decode_tps: { value: 100, samples: 2 },
          cache_hit_tokens: 0, cache_miss_tokens: 400, output_tokens: 3000, cost_cny: '0.0120',
        };
        const routerRow = {
          ...row, attempts: 1, success: 1, error: 0, timeout: 0, cancelled: 0, not_recorded: 0, success_rate: 1,
          latency_ms: dist(900, 900, 1), ttft_ms: dist(null, null, 0), decode_tps: { value: null, samples: 0 },
        };
        const items = source === 'polish' ? [] : [{ model: 'deepseek-flash', ...row }, { model: 'MiniMax-M3.1-Flash', ...routerRow }];
        return mockJson(route, {
          window: 'today', ...USAGE_PERIOD, source, items,
          totals: items.length ? { ...row, attempts: 11, success: 5, success_rate: 0.5556 } : { ...row, attempts: 0, success_rate: null },
        });
      }

      if (pathname.endsWith('/api/admin/usage/stage-latency')) {
        return mockJson(route, buildStageLatencyPayload(Number(url.searchParams.get('days') || '7')));
      }
      if (/\/api\/admin\/usage\/users\/[^/]+\/daily$/.test(pathname)) {
        return mockJson(route, {
          user_id: 'user-1', username: 'writer', email: 'writer@example.com', days: 7, ...USAGE_PERIOD,
          totals: USAGE_METRICS, by_source: [{ source: 'agent', ...USAGE_METRICS }], daily: [{ date: '2026-10-07', ...USAGE_METRICS }],
        });
      }
      if (/\/api\/admin\/users\/[^/]+$/.test(pathname)) return mockJson(route, STANDARD_USER);
      if (/\/api\/admin\/subscriptions\/[^/]+$/.test(pathname)) {
        return mockJson(route, {
          subscription: {
            id: 'sub-1', user_id: STANDARD_USER.id, plan_id: 'plan-pro', status: 'active',
            current_period_start: MOCK_STAMP, current_period_end: '2099-01-01T00:00:00Z',
            cancel_at_period_end: false, stripe_subscription_id: null, stripe_customer_id: null,
            created_at: MOCK_STAMP, updated_at: MOCK_STAMP,
          },
          plan: {
            id: 'plan-pro', name: 'pro', display_name: '专业版', display_name_en: 'Pro',
            price_monthly_cents: 2900, price_yearly_cents: 29000, stripe_price_id_monthly: null,
            stripe_price_id_yearly: null, features: {}, is_active: true, created_at: MOCK_STAMP, updated_at: MOCK_STAMP,
          },
        });
      }
      if (/\/api\/admin\/quota\/[^/]+$/.test(pathname)) {
        return mockJson(route, {
          user_id: STANDARD_USER.id, username: STANDARD_USER.username, email: STANDARD_USER.email,
          plan_name: 'pro', plan_display_name: '专业版', plan_display_name_en: 'Pro',
          ai_conversations: { used: 3, limit: -1, reset_at: null },
          material_decompositions: { used: 1, limit: 5, reset_at: '2026-04-01T00:00:00Z' },
          inspiration_copies: { used: 0, limit: -1, reset_at: null },
          custom_skills: { used: 2, limit: 20, reset_at: null },
        });
      }
      if (/\/api\/admin\/points\/[^/]+\/transactions$/.test(pathname)) return mockJson(route, { items: [], total: 0, page: 1, page_size: 10 });
      if (/\/api\/admin\/points\/[^/]+$/.test(pathname)) {
        return mockJson(route, {
          user_id: STANDARD_USER.id, username: STANDARD_USER.username, email: STANDARD_USER.email,
          available: 120, pending_expiration: 0, total_earned: 150, total_spent: 30,
        });
      }
    }

    return mockJson(route, { detail: `Unmocked admin route: ${request.method()} ${pathname}` }, 404);
  });
}

test('all admin routes are reachable for superuser with mocked APIs', async ({ page }) => {
  await bootstrapAdminSession(page);

  const routes = [
    '/admin', '/admin/ux-health', '/admin/acquisition', '/admin/users', '/admin/usage',
    '/admin/users/user-1', '/admin/prompts', '/admin/prompts/new', '/admin/skills',
    '/admin/codes', '/admin/subscriptions', '/admin/payment-orders', '/admin/plans',
    '/admin/audit-logs', '/admin/feedback', '/admin/announcements',
  ];

  for (const route of routes) {
    await page.goto(route);
    await expect.poll(() => new URL(page.url()).pathname).toBe(route);
    await expect(page).not.toHaveURL(/\/login/);
    await expect(page.locator('main')).toBeVisible();
  }
});

test('removed dormant and duplicate admin routes redirect cleanly', async ({ page }) => {
  await bootstrapAdminSession(page);

  const redirects: Array<[string, RegExp]> = [
    ['/admin/points', /\/admin$/],
    ['/admin/check-in', /\/admin$/],
    ['/admin/referrals', /\/admin$/],
    ['/admin/inspirations', /\/admin$/],
    ['/admin/quota', /\/admin\/users$/],
  ];

  for (const [from, target] of redirects) {
    await page.goto(from);
    await expect(page).toHaveURL(target);
    await expect(page.locator('main')).toBeVisible();
  }
});

test('admin sidebar shows 6 flat items and sub-tabs keep parent nav active', async ({ page }) => {
  await bootstrapAdminSession(page);
  await page.goto('/admin');

  const sidebarNav = page.locator('aside nav');
  if (await sidebarNav.isVisible()) {
    await expect(sidebarNav.getByRole('link')).toHaveCount(6);
    await sidebarNav.getByRole('link', { name: /^(营收|Billing)$/ }).click();
    await expect(page).toHaveURL(/\/admin\/payment-orders$/);
    await expect(sidebarNav.getByRole('link', { name: /^(营收|Billing)$/ })).toHaveAttribute('aria-current', 'page');

    const subNav = page.locator('main nav');
    await subNav.getByRole('link', { name: /^(套餐配置|Plans)$/ }).click();
    await expect(page).toHaveURL(/\/admin\/plans$/);
    await expect(sidebarNav.getByRole('link', { name: /^(营收|Billing)$/ })).toHaveAttribute('aria-current', 'page');
  }
});

test('usage page opens a user from a ?user= link', async ({ page }) => {
  await bootstrapAdminSession(page);

  await page.goto('/admin/usage?user=user-1');
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('writer@example.com');
});

test('usage page shows per-model call metrics, filters by feature and explains each metric', async ({ page }) => {
  await bootstrapAdminSession(page);
  const requests: string[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/api/admin/usage/models')) requests.push(new URL(request.url()).search);
  });

  await page.goto('/admin/usage');
  const section = page.locator('section').filter({ has: page.getByRole('heading', { name: /^(按模型|By model)$/ }) });
  const deepseek = section.getByRole('row').filter({ hasText: 'deepseek-flash' });
  await expect(deepseek).toContainText('50%');
  await expect(deepseek).toContainText('4 / 8');
  await expect(deepseek).toContainText(/100 tokens\/(秒|s)/);
  await expect(section.getByRole('row').filter({ hasText: 'MiniMax-M3.1-Flash' })).toContainText('N/A');
  await expect(section.getByRole('row').filter({ hasText: /全部模型|All models/ })).toContainText('55.6%');

  await section.getByRole('combobox', { name: /^(功能|Feature)$/ }).selectOption('polish');
  await expect(section).toContainText(/这段时间没有模型调用|No model calls in this period/);
  expect(requests.at(-1)).toBe('?window=today&source=polish');

  await section.getByText(/指标怎么算|How these are counted/).click();
  await expect(section).toContainText(/成功率 = 成功 ÷|Success rate = succeeded ÷/);
  await expect(section).toContainText(/解码速度 = 输出 tokens 合计|Decode speed = total output tokens/);

  const stageSection = page.locator('section').filter({
    has: page.getByRole('heading', { name: /^(阶段耗时与慢尾|Stage latency & slow tails)$/ }),
  });
  await expect(stageSection).toContainText('180 ms / 620 ms');
  await expect(stageSection).toContainText('3.2 s / 12.5 s');
  await expect(stageSection).toContainText('4.5 s / 11 s / 14 s');
  await expect(stageSection).toContainText('75%');
});

test('user detail page links to usage and lists active sections', async ({ page }) => {
  await bootstrapAdminSession(page);

  await page.goto('/admin/users/user-1');

  await expect(page.locator('main')).toBeVisible();
  await expect(page.getByRole('link', { name: /查看用量|View usage/ })).toHaveAttribute('href', '/admin/usage?user=user-1');
  for (const section of [/^(账号|Account)$/, /^(会员|Membership)$/, /^(配额|Quota)$/, /^(支付订单|Payment orders)$/]) {
    await expect(page.getByRole('heading', { name: section })).toBeVisible();
  }
  await expect(page.getByRole('heading', { name: /^(积分|Points)$/ })).toHaveCount(0);
});
