import { expect, test } from '@playwright/test';
import { STANDARD_USER, bootstrapMockSession } from './fixtures/mock-api';

test.describe('Admin route guard', () => {
  test('redirects unauthenticated users from admin pages to login', async ({ page }) => {
    await page.goto('/admin/users');
    await expect(page).toHaveURL(/\/login/, { timeout: 10000 });
    await expect(page.getByRole('button', { name: /登录|log in|login/i }).first()).toBeVisible();
  });

  test('shows permission denied page for authenticated non-admin user', async ({ page }) => {
    await bootstrapMockSession(page, STANDARD_USER);

    await page.goto('/admin');
    await expect(page).not.toHaveURL(/\/login/, { timeout: 10000 });
    await expect(page.getByText(/无权访问|No access|admin\.insufficientPermission/i)).toBeVisible();
  });
});
