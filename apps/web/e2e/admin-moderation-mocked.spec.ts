import { expect, test } from '@playwright/test';
import { bootstrapAdminSession, mockJson } from './fixtures/mock-api';

const makeFeedback = (overrides: Record<string, unknown> = {}) => ({
  id: 'fb-1', user_id: 'user-1', username: 'writer', email: 'writer@example.com',
  source_page: 'editor', source_route: '/project/1', issue_text: 'Save button is not responsive',
  has_screenshot: false, screenshot_original_name: null, screenshot_size_bytes: null,
  status: 'open', created_at: '2026-03-08T00:00:00Z', updated_at: '2026-03-08T00:00:00Z',
  ...overrides,
});

test.describe('Admin moderation flows (mocked)', () => {
  test.beforeEach(async ({ page }, testInfo) => {
    void page;
    test.skip(testInfo.project.name === 'mobile', 'Desktop-focused admin moderation mocked scenarios');
  });

  test('can approve and reject pending skills', async ({ page }) => {
    await bootstrapAdminSession(page);

    let approveCalled = 0;
    let rejectPayload: Record<string, unknown> | null = null;
    let skills = [
      { id: 'skill-1', name: 'Plot Doctor', description: 'Fix plot consistency', instructions: 'Use timeline checks', category: 'writing', author_name: 'alice', status: 'pending', created_at: '2026-03-08T00:00:00Z' },
      { id: 'skill-2', name: 'Dialogue Refiner', description: 'Polish dialogue', instructions: 'Improve rhythm', category: 'editing', author_name: 'bob', status: 'pending', created_at: '2026-03-08T00:00:00Z' },
    ];

    await page.route('**/api/admin/skills/**', (route) => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      if (request.method() === 'GET' && pathname.endsWith('/api/admin/skills/pending')) return mockJson(route, skills);
      if (request.method() === 'POST' && pathname.endsWith('/api/admin/skills/skill-1/approve')) {
        approveCalled += 1;
        skills = skills.filter((item) => item.id !== 'skill-1');
        return mockJson(route, { message: 'ok', skill_id: 'skill-1' });
      }
      if (request.method() === 'POST' && pathname.endsWith('/api/admin/skills/skill-2/reject')) {
        rejectPayload = request.postDataJSON() as Record<string, unknown>;
        skills = skills.filter((item) => item.id !== 'skill-2');
        return mockJson(route, { message: 'ok', skill_id: 'skill-2' });
      }
      return route.continue();
    });

    await page.goto('/admin/skills');
    const skillCards = page.locator('.space-y-4 > div');
    const plotDoctor = skillCards.filter({ has: page.getByRole('heading', { name: 'Plot Doctor', exact: true }) });
    await expect(plotDoctor).toBeVisible();
    await plotDoctor.getByRole('button', { name: /^批准$|^Approve$/i }).click();
    const confirmation = page.getByRole('dialog');
    await expect(confirmation).toBeVisible();
    expect(approveCalled).toBe(0);
    await confirmation.getByRole('button', { name: /批准并公开|Approve and publish|skills\.confirmApprove/i }).click();
    await expect.poll(() => approveCalled).toBe(1);

    await expect(page.getByRole('heading', { name: 'Plot Doctor', exact: true })).toHaveCount(0);
    const dialogueRefiner = skillCards.filter({ has: page.getByRole('heading', { name: 'Dialogue Refiner', exact: true }) });
    await expect(dialogueRefiner).toBeVisible();
    await dialogueRefiner.getByRole('button', { name: /^拒绝$|^Reject$/i }).click();
    await page.locator('textarea').fill('not enough detail');
    await page.getByRole('button', { name: /确认拒绝|confirm reject|skills\.confirmReject/i }).click();

    await expect.poll(() => rejectPayload).not.toBeNull();
    expect(rejectPayload).toEqual({ rejection_reason: 'not enough detail' });
    await expect(page.locator('text=Dialogue Refiner')).toHaveCount(0);
  });

  test('can search feedback and update status', async ({ page }) => {
    await bootstrapAdminSession(page);

    let statusPayload: Record<string, unknown> | null = null;
    const searched: string[] = [];

    await page.route('**/api/admin/feedback**', (route) => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      if (request.method() === 'GET' && pathname.endsWith('/api/admin/feedback')) {
        const keyword = searchParams.get('search');
        if (keyword) searched.push(keyword);
        return mockJson(route, { items: [makeFeedback()], total: 1 });
      }
      if (request.method() === 'PATCH' && pathname.endsWith('/api/admin/feedback/fb-1/status')) {
        statusPayload = request.postDataJSON() as Record<string, unknown>;
        return mockJson(route, makeFeedback({ status: 'processing' }));
      }
      return route.continue();
    });

    await page.goto('/admin/feedback');
    const row = page.locator('table tbody tr', { hasText: 'writer@example.com' }).first();
    await expect(row).toBeVisible();

    await page.getByPlaceholder(/搜索|search/i).fill('writer');
    await page.getByRole('button', { name: /搜索|search/i }).click();
    await expect.poll(() => searched.includes('writer')).toBe(true);

    await row.getByRole('combobox').selectOption('processing');
    await expect.poll(() => statusPayload).toEqual({ status: 'processing' });
  });

  test('applies feedback filters and pagination query params', async ({ page }) => {
    await bootstrapAdminSession(page);

    const feedbackQueries: Array<Record<string, string | null>> = [];

    await page.route('**/api/admin/feedback**', (route) => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      if (request.method() === 'GET' && pathname.endsWith('/api/admin/feedback')) {
        const queryRecord = {
          status: searchParams.get('status'), source_page: searchParams.get('source_page'),
          has_screenshot: searchParams.get('has_screenshot'), search: searchParams.get('search'),
          skip: searchParams.get('skip'), limit: searchParams.get('limit'),
        };
        feedbackQueries.push(queryRecord);
        const isSecondPage = queryRecord.skip === '20';
        return mockJson(route, {
          items: [makeFeedback({
            id: isSecondPage ? 'fb-21' : 'fb-1',
            username: isSecondPage ? 'writer-page-2' : 'writer-page-1',
            email: isSecondPage ? 'writer2@example.com' : 'writer1@example.com',
            issue_text: isSecondPage ? 'Second page issue' : 'First page issue',
            has_screenshot: true, screenshot_original_name: 'bug.png', screenshot_size_bytes: 1024,
          })],
          total: 41,
        });
      }
      return route.continue();
    });

    await page.goto('/admin/feedback');
    await expect(page.locator('table tbody tr', { hasText: 'writer1@example.com' }).first()).toBeVisible();

    await page.locator('form select').nth(0).selectOption('open');
    await page.locator('form select').nth(1).selectOption('editor');
    await page.locator('form select').nth(2).selectOption('with');
    await page.getByPlaceholder(/搜索|search/i).fill('writer');
    await page.getByRole('button', { name: /搜索|search|common:search/i }).click();

    const matchesFilter = (q: Record<string, string | null>, skip: string) =>
      q.status === 'open' && q.source_page === 'editor' && q.has_screenshot === 'true'
      && q.search === 'writer' && q.skip === skip && q.limit === '20';

    await expect.poll(() => feedbackQueries.some((q) => matchesFilter(q, '0'))).toBe(true);
    await page.getByRole('button', { name: /下一页|下一步|next|common:next/i }).click();
    await expect.poll(() => feedbackQueries.some((q) => matchesFilter(q, '20'))).toBe(true);
    await expect(page.locator('table tbody tr', { hasText: 'writer2@example.com' }).first()).toBeVisible();
  });

  test('can open feedback screenshot preview modal', async ({ page }) => {
    await bootstrapAdminSession(page);

    let screenshotRequested = 0;
    const onePixelPng = Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAoMBgQf0A1sAAAAASUVORK5CYII=',
      'base64',
    );

    await page.route('**/api/admin/feedback**', (route) => {
      const request = route.request();
      if (request.method() === 'GET' && new URL(request.url()).pathname.endsWith('/api/admin/feedback')) {
        return mockJson(route, {
          items: [makeFeedback({
            issue_text: 'Screenshot issue', has_screenshot: true,
            screenshot_original_name: 'bug.png', screenshot_content_type: 'image/png', screenshot_size_bytes: 128,
          })],
          total: 1,
        });
      }
      return route.continue();
    });

    await page.route('**/api/admin/feedback/fb-1/screenshot', (route) => {
      screenshotRequested += 1;
      return route.fulfill({ status: 200, contentType: 'image/png', body: onePixelPng });
    });

    await page.goto('/admin/feedback');
    await page.getByRole('button', { name: /查看截图|view screenshot/i }).click();

    await expect.poll(() => screenshotRequested).toBe(1);
    await expect(page.getByText(/反馈截图预览|screenshot preview|feedback\.screenshotPreviewTitle/i)).toBeVisible();
    await page.getByRole('button', { name: /^关闭$|^close$/i }).click({ force: true });
    await expect(page.getByText(/反馈截图预览|screenshot preview|feedback\.screenshotPreviewTitle/i)).toHaveCount(0);
  });

  test('can switch to chat votes sub-tab and filter by vote', async ({ page }) => {
    await bootstrapAdminSession(page);

    const voteQueries: Array<{ days: string | null; vote: string | null }> = [];
    const allItems = [
      { message_id: 'msg-1', user_id: 'user-1', username: 'novelist', vote: 'down', preset: 'too_slow', comment: 'Took too long to respond', created_at: '2026-03-08T00:00:00Z' },
      { message_id: 'msg-2', user_id: 'user-2', username: 'playwright_author', vote: 'up', preset: null, comment: 'Great dialogue pacing', created_at: '2026-03-07T00:00:00Z' },
    ];

    await page.route('**/api/admin/feedback**', (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() === 'GET' && url.pathname.endsWith('/api/admin/feedback')) {
        return mockJson(route, { items: [], total: 0 });
      }
      if (request.method() === 'GET' && url.pathname.endsWith('/api/admin/feedback/chat-votes')) {
        const vote = url.searchParams.get('vote');
        voteQueries.push({ days: url.searchParams.get('days'), vote });
        const filtered = vote && vote !== 'all' ? allItems.filter((item) => item.vote === vote) : allItems;
        return mockJson(route, {
          days: 7, timezone: 'Asia/Shanghai', period_start: '2026-03-01T00:00:00Z', period_end: '2026-03-08T00:00:00Z',
          summary: { up: 1, down: 1, total_votes: 2, up_rate: 0.5, preset_counts: [{ preset: 'too_slow', count: 1 }] },
          items: filtered, total: filtered.length, page: 1, page_size: 20,
        });
      }
      return route.continue();
    });

    await page.goto('/admin/feedback');
    await page.getByRole('button', { name: /^(对话反馈|Chat Votes)$/ }).click();
    await expect(page.getByText('50.0%')).toBeVisible();
    await expect(page.getByText('Took too long to respond')).toBeVisible();
    await expect(page.getByText('Great dialogue pacing')).toBeVisible();

    await page.getByRole('combobox', { name: /^(评价筛选|Vote filter)$/ }).selectOption('down');
    await expect.poll(() => voteQueries.some((q) => q.vote === 'down')).toBe(true);
    await expect(page.getByText('Took too long to respond')).toBeVisible();
    await expect(page.getByText('Great dialogue pacing')).toHaveCount(0);
  });
});
