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

test('a sample part button runs the same upload → DFM → quote flow', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Open box 10 mm' }).click();

  await expect(page.getByRole('img', { name: '3D preview of open_box_10mm.stl' })).toHaveAttribute('data-state', 'ready');
  // Analyzed on the server: an open box is not watertight, so it gets a DFM warning but can still be quoted.
  await expect(page.getByText(/watertight/i).first()).toBeVisible({ timeout: 20_000 });
  const getQuote = page.getByRole('button', { name: 'Get quote' });
  await expect(getQuote).toBeEnabled();
  await getQuote.click();
  await expect(page.locator('.total')).toHaveText(/^\$\d+\.\d{2}$/, { timeout: 20_000 });

  // The long bar is too big for the printer: a DFM error, so no quote.
  await page.getByRole('button', { name: 'Bar 400 × 20 × 20 mm' }).click();
  await expect(page.getByText("The part has DFM errors, so it can't be quoted.")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('button', { name: 'Get quote' })).toBeDisabled();
});
