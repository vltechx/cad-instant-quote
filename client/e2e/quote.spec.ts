// Happy path in a real browser: pick an STL → it is uploaded and analyzed → Get quote → $25.30.
// Run with `npm run test:e2e` (starts the local API and the client itself; see playwright.config.ts).
import { expect, test } from '@playwright/test';
import { fileURLToPath } from 'node:url';

const sample = (name: string): string => fileURLToPath(new URL(`../../api/samples/${name}`, import.meta.url));

test('pick an STL file and get a quote', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByText('CAD plugin simulator')).toBeVisible();

  await page.getByLabel(/Part file/).setInputFiles(sample('cube_10mm.stl'));

  // The CAD viewport draws the part in 3D (three.js, from the file in the browser): a cube is 12 triangles.
  const preview = page.getByRole('img', { name: '3D preview of cube_10mm.stl' });
  await expect(preview).toHaveAttribute('data-state', 'ready');
  await expect(preview).toHaveAttribute('data-triangles', '12');
  await expect(preview.locator('canvas')).toBeVisible();

  // The button only appears once the file is uploaded and analyzed.
  const getQuote = page.getByRole('button', { name: 'Get quote' });
  await expect(getQuote).toBeEnabled({ timeout: 20_000 });
  await getQuote.click();

  await expect(page.locator('.total')).toHaveText('$25.30', { timeout: 20_000 });
  await expect(page.getByText('5 days')).toBeVisible();
  await expect(page.getByText(/fake/i).first()).toBeVisible();
});
