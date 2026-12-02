import { test, expect } from '@playwright/test';
import { snap } from './helpers/ux';

const DESKTOP = { width: 1440, height: 900 };
const MOBILE = { width: 390, height: 844 };

async function settle(page: any, ms = 1200) {
  await page.waitForTimeout(ms);
}

async function openStock(page: any, symbol: string) {
  const search = page.getByPlaceholder(/search any stock/i);
  await search.click();
  await search.fill(symbol);
  await settle(page, 1300);
  const result = page.getByText(new RegExp(symbol === 'AAPL' ? 'Apple' : symbol, 'i')).first();
  if (await result.isVisible().catch(() => false)) await result.click();
  else await search.press('Enter');
  await settle(page, 2000);
}

async function skipMissionCard(page: import('@playwright/test').Page) {
  const skip = page.getByText('Skip setup for now');
  if (await skip.isVisible().catch(() => false)) {
    await skip.click();
    await page.waitForTimeout(600);
  }
}

test.describe('UX audit — desktop sweep', () => {
  test.use({ viewport: DESKTOP });

  test('capture every primary screen', async ({ page }, testInfo) => {
    await page.goto('/');
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await settle(page, 1500);

    await skipMissionCard(page);

    // 1. Today desk
    await snap(page, testInfo, '01-today');

    // 2. Top-bar search dropdown
    const search = page.getByPlaceholder(/search any stock/i);
    await search.click();
    await search.fill('NVDA');
    await settle(page, 1400);
    await snap(page, testInfo, '02-search-dropdown');
    await page.keyboard.press('Escape');

    // 3. Portfolio & Watch hub + sub-tabs
    await page.getByTestId('nav-portfolio').click();
    await settle(page, 1600);
    await snap(page, testInfo, '03-portfolio-book');

    for (const [tab, shot] of [
      ['earnings', '04-portfolio-earnings'],
      ['checks', '05-portfolio-checks'],
      ['trading', '06-portfolio-trading'],
    ] as const) {
      await page.getByTestId(`portfolio-tab-${tab}`).click();
      await settle(page, 1200);
      await snap(page, testInfo, shot);
    }

    // 4. Screener & Workspace
    await page.getByTestId('nav-screener').click();
    await settle(page, 1600);
    await snap(page, testInfo, '07-screener');

    await page.getByTestId('nav-workspace').click();
    await settle(page, 1200);
    await snap(page, testInfo, '08-workspace');

    // 5. Unified Ask Finch (New chat)
    await page.getByTestId('nav-new-chat').click();
    await settle(page);
    await snap(page, testInfo, '09-chat-empty');
  });

  test('capture stock detail — all tabs', async ({ page }, testInfo) => {
    await page.goto('/');
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await skipMissionCard(page);
    await openStock(page, 'AAPL');
    await snap(page, testInfo, '10-stock-overview');

    const TABS = ['Financials', 'Earnings', 'Analysis', 'News'];
    for (const tab of TABS) {
      const t = page.getByRole('button', { name: new RegExp(`^${tab}$`) }).first();
      if (await t.isVisible().catch(() => false)) {
        await t.click();
        await settle(page, 1600);
        await snap(page, testInfo, `1x-stock-${tab.toLowerCase()}`);
      }
    }
  });
});

test.describe('UX audit — mobile sweep', () => {
  test.use({ viewport: MOBILE });

  test('capture key screens at mobile width', async ({ page }, testInfo) => {
    await page.goto('/');
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await settle(page, 1500);
    await skipMissionCard(page);
    await snap(page, testInfo, '20-m-today');

    await openStock(page, 'AAPL');
    await snap(page, testInfo, '21-m-stock');
  });
});
