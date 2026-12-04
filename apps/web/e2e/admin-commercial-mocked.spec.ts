import { expect, test } from '@playwright/test';
import { EMPTY_PAGE, MOCK_ADMIN_PLANS, bootstrapAdminSession, mockJson } from './fixtures/mock-api';

async function bootstrapCommercialAdmin(page: import('@playwright/test').Page) {
  await bootstrapAdminSession(page);
  await page.route('**/api/admin/plans**', (route) => mockJson(route, MOCK_ADMIN_PLANS));
}

test.describe('Admin commercial flows (mocked)', () => {
  test('can toggle redemption code status', async ({ page }) => {
    await bootstrapCommercialAdmin(page);

    let updatePayload: Record<string, unknown> | null = null;
    const baseCode = {
      id: 'code-1', code: 'E2E-CODE', tier: 'pro', duration_days: 30, code_type: 'single_use',
      max_uses: 1, current_uses: 0, is_active: true, notes: null,
      created_at: '2026-03-08T00:00:00Z', updated_at: '2026-03-08T00:00:00Z',
    };

    await page.route('**/api/admin/codes**', (route) => {
      const request = route.request();
      if (request.method() === 'GET') return mockJson(route, { items: [baseCode], total: 1, page: 1, page_size: 20 });
      if (request.method() === 'PUT') {
        updatePayload = request.postDataJSON() as Record<string, unknown>;
        return mockJson(route, { ...baseCode, is_active: false });
      }
      return route.continue();
    });

    await page.goto('/admin/codes');
    await expect(page.locator('table').first().getByText('E2E-CODE')).toBeVisible();

    const row = page.locator('table tbody tr', { hasText: 'E2E-CODE' }).first();
    await row.locator('button').last().click();
    const confirmation = page.getByRole('dialog');
    await expect(confirmation).toBeVisible();
    expect(updatePayload).toBeNull();
    await confirmation.getByRole('button', { name: /^(禁用|Deactivate)$|codes\.confirmDeactivate/i }).click();

    await expect.poll(() => updatePayload).not.toBeNull();
    expect(updatePayload).toEqual({ is_active: false });
  });

  test('batch-creates multi-use codes with a use limit and shows them', async ({ page }) => {
    await bootstrapCommercialAdmin(page);

    let batchPayload: Record<string, unknown> | null = null;
    await page.route('**/api/admin/codes**', (route) => {
      const request = route.request();
      if (request.method() === 'POST' && new URL(request.url()).pathname.endsWith('/codes/batch')) {
        batchPayload = request.postDataJSON() as Record<string, unknown>;
        return mockJson(route, {
          created: 2, count: 2, codes: ['ERG-PRO-AAAA-11111111', 'ERG-PRO-BBBB-22222222'],
          code_type: 'multi_use', max_uses: 25,
        });
      }
      return mockJson(route, EMPTY_PAGE);
    });

    await page.goto('/admin/codes');
    await page.getByRole('button', { name: /^(批量生成|批量创建|Batch create|Bulk create|codes\.batchCreate)/i }).first().click();
    const modal = page.getByRole('dialog');
    await modal.locator('select').nth(1).selectOption('multi_use');
    await modal.locator('#batch-max-uses').fill('25');
    await modal.locator('input[type="number"]').nth(1).fill('2');
    await modal.getByRole('button', { name: /^(批量生成|批量创建|Batch create|Bulk create|codes\.batchCreate)/i }).click();

    await expect.poll(() => batchPayload).not.toBeNull();
    expect(batchPayload).toMatchObject({ tier: 'pro', code_type: 'multi_use', max_uses: 25, count: 2 });
    const result = page.getByRole('dialog');
    await expect(result).toBeVisible();
    await expect(result.getByRole('textbox')).toHaveValue('ERG-PRO-AAAA-11111111\nERG-PRO-BBBB-22222222');
  });

  test('can submit subscription duration update', async ({ page }) => {
    await bootstrapCommercialAdmin(page);

    let updatePayload: Record<string, unknown> | null = null;

    await page.route('**/api/admin/subscriptions**', (route) => {
      const request = route.request();
      if (request.method() === 'GET') {
        return mockJson(route, {
          items: [{
            id: 'sub-1', user_id: 'user-1', username: 'writer', email: 'writer@example.com',
            plan_name: 'pro', plan_display_name: 'Pro', status: 'active',
            current_period_start: '2026-03-01T00:00:00Z', current_period_end: '2026-04-01T00:00:00Z',
            created_at: '2026-03-01T00:00:00Z', updated_at: '2026-03-01T00:00:00Z', has_subscription_record: true,
          }],
          total: 1, page: 1, page_size: 20,
        });
      }
      if (request.method() === 'PUT') {
        updatePayload = request.postDataJSON() as Record<string, unknown>;
        return mockJson(route, { success: true });
      }
      return route.continue();
    });

    await page.route('**/api/admin/plans**', (route) =>
      mockJson(route, [{
        id: 'plan-pro', name: 'pro', display_name: 'Pro', display_name_en: 'Pro',
        price_monthly_cents: 1999, price_yearly_cents: 19999, features: {}, is_active: true,
      }]),
    );

    await page.goto('/admin/subscriptions');
    const row = page.locator('table tbody tr', { hasText: 'writer@example.com' }).first();
    await expect(row).toBeVisible();

    await row.locator('button').nth(1).click();
    await page.locator('input[type="number"]').fill('30');
    await page.getByRole('dialog').locator('button').last().click();

    await expect.poll(() => updatePayload).not.toBeNull();
    expect(updatePayload).toEqual({ plan_name: 'pro', duration_days: 30 });
  });
});
