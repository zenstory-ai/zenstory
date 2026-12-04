import { expect, test } from '@playwright/test';
import { bootstrapAdminSession, mockJson } from './fixtures/mock-api';

test.describe('Admin audit logs (mocked)', () => {
  test.beforeEach(async ({ page }, testInfo) => {
    void page;
    test.skip(testInfo.project.name === 'mobile', 'Desktop-focused admin audit scenarios');
  });

  test('applies audit filters and requests next page with same query params', async ({ page }) => {
    await bootstrapAdminSession(page);

    const capturedQueries: Array<Record<string, string | null>> = [];

    await page.route('**/api/admin/audit-logs**', (route) => {
      const url = new URL(route.request().url());
      const queryRecord = {
        page: url.searchParams.get('page'),
        page_size: url.searchParams.get('page_size'),
        resource_type: url.searchParams.get('resource_type'),
        action: url.searchParams.get('action'),
      };
      capturedQueries.push(queryRecord);

      const pageNum = Number(queryRecord.page ?? '1');
      const items = Array.from({ length: pageNum === 1 ? 20 : 1 }, (_, index) => ({
        id: `log-${pageNum}-${index + 1}`,
        admin_id: 'admin-1',
        admin_name: pageNum === 1 ? 'admin-page-1' : 'admin-page-2',
        action: queryRecord.action || 'update',
        resource_type: queryRecord.resource_type || 'subscription',
        resource_id: `res-${pageNum}-${index + 1}`,
        details: 'changed fields',
        old_value: { before: 'v1' },
        new_value: { after: 'v2' },
        ip_address: '127.0.0.1',
        user_agent: 'playwright',
        created_at: '2026-03-08T00:00:00Z',
      }));

      return mockJson(route, { items, total: 40, page: pageNum, page_size: 20 });
    });

    await page.goto('/admin/audit-logs');
    await expect(page.locator('table tbody tr', { hasText: 'admin-page-1' }).first()).toBeVisible();

    await page.locator('select').nth(0).selectOption('subscription');
    await page.locator('select').nth(1).selectOption('update_subscription');

    await expect.poll(() =>
      capturedQueries.some((q) =>
        q.page === '1' && q.page_size === '20' && q.resource_type === 'subscription' && q.action === 'update_subscription',
      ),
    ).toBe(true);

    await page.getByRole('button', { name: /下一页|下一步|next|common:next/i }).click();

    await expect.poll(() =>
      capturedQueries.some((q) =>
        q.page === '2' && q.page_size === '20' && q.resource_type === 'subscription' && q.action === 'update_subscription',
      ),
    ).toBe(true);

    await expect(page.locator('table tbody tr', { hasText: 'admin-page-2' }).first()).toBeVisible();
  });

  test('opens and closes audit log details modal', async ({ page }) => {
    await bootstrapAdminSession(page);

    await page.route('**/api/admin/audit-logs**', (route) =>
      mockJson(route, {
        items: [{
          id: 'log-1', admin_id: 'admin-1', admin_name: 'super-admin', action: 'update', resource_type: 'plan',
          resource_id: 'pro', details: 'changed subscription tier',
          old_value: { price_monthly_cents: 2900 }, new_value: { price_monthly_cents: 3900 },
          ip_address: '127.0.0.1', user_agent: 'playwright', created_at: '2026-03-08T00:00:00Z',
        }],
        total: 1, page: 1, page_size: 20,
      }),
    );

    await page.goto('/admin/audit-logs');
    await expect(page.locator('table tbody tr', { hasText: 'super-admin' }).first()).toBeVisible();

    await page.locator('button[title*="查看"], button[title*="details"], button[title*="auditLogs.viewDetails"]').first().click();

    const detailModal = page.getByRole('dialog');
    await expect(detailModal).toBeVisible();
    await expect(detailModal.getByText(/3900/)).toBeVisible();

    await detailModal.getByRole('button', { name: /^关闭$|^close$|^common:close$/i }).first().click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
  });
});
