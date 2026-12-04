import { expect, test } from '@playwright/test';
import { STANDARD_USER, bootstrapAdminSession, mockJson } from './fixtures/mock-api';

test.describe('Admin users (mocked)', () => {
  test('can search, edit, and deactivate a user', async ({ page }) => {
    await bootstrapAdminSession(page);

    const searchedTerms: string[] = [];
    let updatePayload: Record<string, unknown> | null = null;
    let deleteCalled = 0;

    await page.route('**/api/admin/users**', async (route) => {
      const request = route.request();
      if (request.method() === 'GET') {
        const search = new URL(request.url()).searchParams.get('search');
        if (search) searchedTerms.push(search);
        const items = search && search !== 'writer' ? [] : [STANDARD_USER];
        return mockJson(route, { items, total: items.length });
      }
      if (request.method() === 'PUT') {
        updatePayload = request.postDataJSON() as Record<string, unknown>;
        return mockJson(route, { ...STANDARD_USER, ...updatePayload, updated_at: '2026-03-08T00:00:00Z' });
      }
      if (request.method() === 'DELETE') {
        deleteCalled += 1;
        return mockJson(route, { message: 'deleted' });
      }
      return route.continue();
    });

    await page.goto('/admin/users');
    const row = page.locator('table tbody tr', { hasText: 'writer@example.com' }).first();
    await expect(row).toBeVisible();

    await page.locator('input[placeholder*="搜索"], input[placeholder*="Search"]').fill('writer');
    await page.getByRole('button', { name: /搜索|search/i }).click();
    await expect.poll(() => searchedTerms.includes('writer')).toBe(true);

    await row.locator('button').first().click();
    const editModal = page.getByRole('dialog');
    await editModal.locator('input[type="text"]').fill('writer-updated');
    await editModal.getByRole('button', { name: /保存|save/i }).click();

    await expect.poll(() => updatePayload).not.toBeNull();
    expect(updatePayload).toMatchObject({ username: 'writer-updated', email: 'writer@example.com', is_active: true, is_superuser: false });

    await row.getByRole('button', { name: /^(停用用户|Deactivate user)$/i }).click();
    const deactivateModal = page.getByRole('dialog');
    await expect(deactivateModal).not.toContainText(/无法恢复|can't be undone/i);
    await deactivateModal.getByRole('button', { name: /^(停用|Deactivate)$/i }).click();
    await expect.poll(() => deleteCalled).toBe(1);
  });

  test('shows the filtered total, not the rows loaded so far, on every page', async ({ page }) => {
    await bootstrapAdminSession(page);
    const users = Array.from({ length: 92 }, (_, index) => ({
      ...STANDARD_USER,
      id: `user-${index + 1}`,
      username: index < 7 ? `reader-${index + 1}` : `writer-${index + 1}`,
      email: `user-${index + 1}@example.com`,
    }));

    await page.route('**/api/admin/users**', (route) => {
      const url = new URL(route.request().url());
      const skip = Number(url.searchParams.get('skip') ?? 0);
      const limit = Number(url.searchParams.get('limit') ?? 20);
      const search = url.searchParams.get('search');
      const matching = search ? users.filter((user) => user.username.includes(search)) : users;
      return mockJson(route, { items: matching.slice(skip, skip + limit), total: matching.length });
    });

    await page.goto('/admin/users');
    const summary = page.getByText(/(第|Showing) \d+[–-]\d+/);
    const next = page.getByRole('button', { name: /^(下一步|下一页|next)$/i });

    await expect(summary).toHaveText(/1[–-]20\D+92/);
    await expect(page.getByText('1 / 5')).toBeVisible();

    await next.click();
    await expect(summary).toHaveText(/21[–-]40\D+92/);
    await expect(page.getByText('2 / 5')).toBeVisible();

    for (let i = 0; i < 3; i += 1) await next.click();
    await expect(summary).toHaveText(/81[–-]92\D+92/);
    await expect(page.getByText('5 / 5')).toBeVisible();
    await expect(next).toBeDisabled();

    await page.locator('input[placeholder*="搜索"], input[placeholder*="Search"]').fill('writer');
    await page.getByRole('button', { name: /^(搜索|search)$/i }).click();
    await expect(summary).toHaveText(/1[–-]20\D+85/);
    await expect(page.getByText('1 / 5')).toBeVisible();
  });
});
