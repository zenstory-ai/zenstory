import type { Page, Route } from '@playwright/test';

export const MOCK_STAMP = '2026-03-01T00:00:00Z';

export interface MockAuthUser {
  id: string;
  username: string;
  email: string;
  email_verified: boolean;
  avatar_url?: string | null;
  is_active: boolean;
  is_superuser: boolean;
  created_at: string;
  updated_at: string;
}

export const ADMIN_USER: MockAuthUser = {
  id: 'admin-1',
  username: 'admin',
  email: 'admin@example.com',
  email_verified: true,
  avatar_url: null,
  is_active: true,
  is_superuser: true,
  created_at: MOCK_STAMP,
  updated_at: MOCK_STAMP,
};

export const STANDARD_USER: MockAuthUser = {
  id: 'user-1',
  username: 'writer',
  email: 'writer@example.com',
  email_verified: true,
  avatar_url: null,
  is_active: true,
  is_superuser: false,
  created_at: MOCK_STAMP,
  updated_at: MOCK_STAMP,
};

export const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 };

export const MOCK_ADMIN_PLANS = [
  { id: 'plan-free', name: 'free', display_name: '免费版', display_name_en: 'Free', price_monthly_cents: 0, price_yearly_cents: 0, features: {}, is_active: true },
  { id: 'plan-pro', name: 'pro', display_name: '专业版', display_name_en: 'Pro', price_monthly_cents: 2900, price_yearly_cents: 29000, features: {}, is_active: true },
];

export const mockJson = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

export async function bootstrapMockSession(page: Page, user: MockAuthUser = ADMIN_USER) {
  await page.route('**/api/auth/me', (route) => mockJson(route, user));
  await page.route('**/api/auth/me/preferences', (route) => {
    const payload = route.request().postDataJSON() as { ui_language?: string } | null;
    return mockJson(route, { ui_language: payload?.ui_language ?? 'zh' });
  });
  await page.route('**/api/auth/refresh', (route) =>
    mockJson(route, { access_token: 'mock-access-token', refresh_token: 'mock-refresh-token', user }),
  );
  await page.route('**/api/v1/projects**', (route) => mockJson(route, []));
  await page.route('**/api/v1/subscription/me', (route) =>
    mockJson(route, {
      tier: 'pro',
      status: 'active',
      display_name: 'Pro',
      display_name_en: 'Pro',
      current_period_end: null,
      days_remaining: null,
      features: { materials_library_access: true },
    }),
  );
  await page.route('**/api/v1/materials/library-summary**', (route) => mockJson(route, []));
  await page.addInitScript((sessionUser) => {
    localStorage.setItem('access_token', 'mock-access-token');
    localStorage.setItem('refresh_token', 'mock-refresh-token');
    localStorage.setItem('token_type', 'bearer');
    localStorage.setItem('user', JSON.stringify(sessionUser));
    localStorage.setItem('auth_validated_at', Date.now().toString());
  }, user);
}

export const bootstrapAdminSession = (page: Page) => bootstrapMockSession(page, ADMIN_USER);

const GROWTH_METRICS = {
  new_users: 43, ai_active_users: 31, cohort_activated_users: 19, cohort_activation_rate: 0.4419,
  paid_orders: 9, revenue_cents: 123456, paid_users: 8, cohort_paid_users: 5,
  signup_to_paid_rate: 0.1163, grant_upgrade_events: 4, grant_upgrade_users: 3,
  grant_channels: [{ channel: 'admin_update', events: 4, users: 3 }],
};

export const GROWTH_DASHBOARD = {
  days: 7,
  timezone: 'Asia/Shanghai',
  current: { period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z', metrics: GROWTH_METRICS },
  previous: {
    period_start: '2026-02-22T00:00:00Z',
    period_end: MOCK_STAMP,
    metrics: { ...GROWTH_METRICS, new_users: 35, ai_active_users: 24, paid_orders: 6, revenue_cents: 84500, paid_users: 6 },
  },
  daily: [{ date: '2026-03-07', ...GROWTH_METRICS, new_users: 17, ai_active_users: 13, paid_orders: 4, revenue_cents: 32109 }],
  definitions: {
    window: 'Beijing-time half-open reporting window ending at the request cutoff.',
    activation: 'Signup cohort with a live model call observed by the period cutoff.',
    paid: 'Confirmed paid orders; pending, refunded, and granted upgrades are excluded.',
    grants: 'Non-payment subscription upgrades grouped separately from revenue.',
  },
};

export function buildUxHealthPayload(deltaOverrides: Record<string, number> = {}) {
  const metrics = {
    ttft_p50_ms: 1400, ttft_p95_ms: 8200, ttft_samples: 40, ttft_slow_tail_count: 2, ttft_slow_tail_rate: 0.05,
    duration_samples: 45, duration_slow_tail_count: 9, duration_slow_tail_rate: 0.2,
    cache_hit_tokens: 80000, cache_miss_tokens: 20000, prompt_cache_hit_rate: 0.8,
    total_rounds: 50, healthy_rounds: 44, healthy_round_rate: 0.88,
    user_stopped_rounds: 2, user_stopped_rate: 0.04, client_disconnected_rounds: 1, client_disconnected_rate: 0.02,
    paused_rounds: 2, paused_rate: 0.04,
    pauses: [{ reason: 'run_deadline_exceeded', count: 2, rate: 0.04 }],
    abnormal_stop_rounds: 1, abnormal_stop_rate: 0.02,
    abnormal_stops: [{ reason: 'tool_failure_circuit_open', count: 1, rate: 0.02 }],
    ai_edit_cards: 20, ai_edit_undone: 2, ai_edit_undo_rate: 0.1,
    ai_delete_cards: 4, ai_delete_restored: 1, ai_delete_restore_rate: 0.25,
    feedback_up: 16, feedback_down: 4, feedback_total: 20, thumbs_up_rate: 0.8,
    top_dislike_presets: [{ preset: 'too_slow', count: 3 }],
    ttfv_p50_minutes: 8.5, ttfv_samples: 12,
    w1_returning_writers: 7, w1_eligible_writers: 10, w1_retention_rate: 0.7,
    chapters_written: 18, net_words_written: 24500, mobile_users: 6, desktop_users: 14, mobile_share: 0.3,
  };
  return {
    days: 7,
    timezone: 'Asia/Shanghai',
    current: { period_start: MOCK_STAMP, period_end: '2026-03-08T00:00:00Z', metrics },
    previous: { period_start: '2026-02-22T00:00:00Z', period_end: MOCK_STAMP, metrics },
    delta: {
      ttft_p50_ms: 0, ttft_p95_ms: 0, ttft_slow_tail_rate: 0, duration_slow_tail_rate: 0,
      prompt_cache_hit_rate: 0, healthy_round_rate: 0, user_stopped_rate: 0, client_disconnected_rate: 0,
      paused_rate: 0, abnormal_stop_rate: 0, ai_edit_undo_rate: 0, ai_delete_restore_rate: 0, thumbs_up_rate: 0,
      ttfv_p50_minutes: 0, w1_retention_rate: 0, chapters_written: 0, net_words_written: 0, mobile_share: 0,
      ...deltaOverrides,
    },
    daily: [{ date: '2026-03-07', rounds: 15, healthy_rate: 0.9333, undo_rate: 0.05, ttft_p95_ms: 4200, thumbs_up_rate: 0.85 }],
    friction: {
      affected_users: 7, occurrences: 52, problem_count: 3,
      items: [
        { code: 'ERR_FILE_TOO_LARGE', surface: 'POST /api/v1/projects/{project_id}/files/upload-drafts', affected_users: 4, occurrences: 7, last_at: MOCK_STAMP },
        { code: 'IMPORT_NOT_SPLIT', surface: 'POST /api/v1/projects/{project_id}/files/upload-drafts', affected_users: 2, occurrences: 4, last_at: MOCK_STAMP },
        { code: 'HTTP_429', surface: 'GET /api/v1/projects/{project_id}/a-long-route-without-a-plain-name', affected_users: 1, occurrences: 41, last_at: MOCK_STAMP },
      ],
    },
    definitions: {},
  };
}

export function buildStageLatencyPayload(days: number, period = { start: '2026-10-01', end: '2026-10-07', date: '2026-10-07' }) {
  return {
    days,
    timezone: 'Asia/Shanghai',
    period_start: period.start,
    period_end: period.end,
    slow_threshold_ms: 10000,
    total_rounds: 20,
    prepare_context_ms: { p50: 180, p95: 620, samples: 20 },
    first_output_ms: { p50: 3200, p95: 12500, samples: 18, slow_count: 3, slow_rate: 0.1667 },
    chapter_first_prose_ms: { p50: 4500, p90: 11000, p95: 14000, samples: 10, slow_count: 2, slow_rate: 0.2 },
    first_body_persisted_ms: { p50: 9000, p95: 25000, samples: 10 },
    file_body_pending_rounds: 2, file_body_pending_rate: 0.1,
    leaked_tool_call_rounds: 1, leaked_tool_call_rate: 0.05,
    user_stopped_rounds: 3, user_stopped_rate: 0.15,
    client_disconnected_rounds: 1, client_disconnected_rate: 0.05,
    desktop_vs_mobile: {
      desktop: {
        rounds: 15,
        first_output_ms: { p50: 2800, p95: 11000, samples: 14, slow_count: 2, slow_rate: 0.1429 },
        chapter_first_prose_ms: { p50: 4000, p90: 10000, p95: 13000, samples: 8, slow_count: 1, slow_rate: 0.125 },
        client_disconnected_rounds: 0, client_disconnected_rate: 0,
      },
      mobile: {
        rounds: 5,
        first_output_ms: { p50: 5000, p95: 14000, samples: 4, slow_count: 1, slow_rate: 0.25 },
        chapter_first_prose_ms: { p50: 6000, p90: 14000, p95: 14000, samples: 2, slow_count: 1, slow_rate: 0.5 },
        client_disconnected_rounds: 1, client_disconnected_rate: 0.2,
      },
      unknown: {
        rounds: 0,
        first_output_ms: { p50: null, p95: null, samples: 0, slow_count: 0, slow_rate: null },
        chapter_first_prose_ms: { p50: null, p90: null, p95: null, samples: 0, slow_count: 0, slow_rate: null },
        client_disconnected_rounds: 0, client_disconnected_rate: null,
      },
    },
    ai_draft_survival: {
      eligible_drafts: 8, survived_drafts: 6, co_edited_drafts: 4,
      deleted_or_reverted_drafts: 2, survival_rate: 0.75, co_edit_rate: 0.5, observation_hours: 24,
    },
    daily: [{
      date: period.date, rounds: 6, prepare_context_p50_ms: 190,
      first_output_p50_ms: 3100, first_output_p95_ms: 12000, first_output_slow_rate: 0.1667,
      chapter_first_prose_p50_ms: 4200, chapter_first_prose_p95_ms: 13500, chapter_first_prose_slow_rate: 0.25,
      file_body_pending_rate: 0.1667, leaked_tool_call_rate: 0, user_stopped_rate: 0.1667, client_disconnected_rate: 0,
    }],
  };
}
