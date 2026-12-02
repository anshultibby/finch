import { test, expect } from '@playwright/test';
import { snap, watchHealth } from './helpers/ux';

/**
 * Authenticated UX tour. Reuses the saved session (see playwright.config `app`
 * project). Walks the primary views the way a thesis-driven investor would.
 */

const NAV_ITEMS = ['portfolio', 'screener', 'workspace'] as const;

async function skipMissionCard(page: import('@playwright/test').Page) {
  const skip = page.getByText('Skip setup for now');
  if (await skip.isVisible().catch(() => false)) { await skip.click(); await page.waitForTimeout(600); }
}

test.describe('Authenticated app tour', () => {
  test('lands on Today workspace without errors', async ({ page }, testInfo) => {
    const health = watchHealth(page);
    await page.goto('/');

    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await page.waitForLoadState('networkidle').catch(() => {});
    await page.waitForTimeout(1500);

    await skipMissionCard(page);
    await expect(page.getByTestId('finch-brief')).toBeVisible();
    await expect(page.getByTestId('today-stocks-panel')).toBeVisible();
    await snap(page, testInfo, 'home-initial');

    health.assertClean();
    await health.warn(testInfo);
  });

  test('each primary sidebar destination renders cleanly', async ({ page }, testInfo) => {
    const health = watchHealth(page);
    await page.goto('/');
    await expect(page.locator('input[type="password"]')).toHaveCount(0);

    await skipMissionCard(page);
    for (const id of NAV_ITEMS) {
      const btn = page.getByTestId(`nav-${id}`);
      await expect(btn, `Sidebar nav "${id}" should exist`).toBeVisible();
      await btn.click();
      await page.waitForTimeout(1200);
      await snap(page, testInfo, id);
    }

    await page.getByTestId('nav-home').click();
    await expect(page.getByTestId('finch-brief')).toBeVisible();

    health.assertClean();
    await health.warn(testInfo);
  });

  test('global stock search opens a stock detail view', async ({ page }, testInfo) => {
    await page.goto('/');
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await skipMissionCard(page);

    const search = page.getByPlaceholder(/search any stock/i);
    await expect(search).toBeVisible();
    await search.fill('AAPL');
    await page.waitForTimeout(1200);

    const firstResult = page.getByText(/Apple/i).first();
    if (await firstResult.isVisible().catch(() => false)) {
      await firstResult.click();
    } else {
      await search.press('Enter');
    }
    await page.waitForTimeout(2000);
    await snap(page, testInfo, 'stock-AAPL');

    await expect(page.getByText(/AAPL/).first()).toBeVisible();
  });
});
