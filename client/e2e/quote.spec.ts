// Happy path in a real browser: pick an STL → it is uploaded and analyzed → Get quote → $25.30.
// Run with `npm run test:e2e` (starts the local API and the client itself; see playwright.config.ts).
import { expect, test } from '@playwright/test';
import { fileURLToPath } from 'node:url';

const sample = (name: string): string => fileURLToPath(new URL(`../../api/samples/${name}`, import.meta.url));

test('pick an STL file and get a quote', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByText('CAD plugin simulator')).toBeVisible();
  await expect(page.getByText('Demo · fake prices')).toBeVisible(); // said before any price is shown

  await page.getByLabel(/Part file/).setInputFiles(sample('cube_10mm.stl'));

  // The CAD viewport draws the part in 3D (three.js, from the file in the browser): a cube is 12 triangles.
  const preview = page.getByRole('img', { name: '3D preview of cube_10mm.stl' });
  await expect(preview).toHaveAttribute('data-state', 'ready');
  await expect(preview).toHaveAttribute('data-triangles', '12');
  await expect(preview.locator('canvas')).toBeVisible();

  // Measured in the browser, under the viewport, as soon as the part loads.
  await expect(page.getByLabel('Dimensions')).toContainText('10.00 mm (0.394 in)');
  await expect(page.getByLabel('Dimensions')).toContainText('1,000.00 mm³');

  // The button only appears once the file is uploaded and analyzed.
  const getQuote = page.getByRole('button', { name: 'Get quote' });
  await expect(getQuote).toBeEnabled({ timeout: 20_000 });
  await expect(page.getByLabel('DFM checks')).toContainText('5/5 passed'); // every DFM check, all passed
  await getQuote.click();

  await expect(page.locator('.total')).toHaveText('$25.30', { timeout: 20_000 });
  await expect(page.getByText('5 days')).toBeVisible();
  await expect(page.locator('.quote-header')).toContainText('Fake quote');
  await expect(page.getByText('FAKE QUOTE for a learning project. Not a real price or offer.')).toBeVisible();
});

test('a sample part button runs the same upload → DFM → quote flow', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Open box 10 mm' }).click();

  const box = page.getByRole('img', { name: '3D preview of open_box_10mm.stl' });
  await expect(box).toHaveAttribute('data-state', 'ready');
  await expect(box).toHaveAttribute('data-open-edges', '4'); // the rim of the missing side
  await expect(page.getByLabel('Dimensions')).toContainText('Open mesh');
  // Analyzed on the server: an open box is not watertight, so it gets a DFM warning but can still be quoted.
  const closedSolid = page.locator('.check', { hasText: 'Closed solid' });
  await expect(closedSolid).toHaveClass(/check-warning/, { timeout: 20_000 });
  await expect(page.getByLabel('DFM checks')).toContainText('4/5 passed');
  // The worst failed check shows on the part by itself, no click needed.
  await expect(box).toHaveAttribute('data-highlight', 'NOT_WATERTIGHT');
  const hide = closedSolid.getByRole('button', { name: 'Hide in 3D' });
  await expect(hide).toHaveAttribute('aria-pressed', 'true');
  await expect(closedSolid).toContainText('The open edges show in red.');
  // Hidden stays hidden for this file: the next status poll or the quote doesn't bring it back.
  await hide.click();
  await expect(box).toHaveAttribute('data-highlight', 'none');
  const getQuote = page.getByRole('button', { name: 'Get quote' });
  await expect(getQuote).toBeEnabled();
  await getQuote.click();
  await expect(page.locator('.total')).toHaveText(/^\$\d+\.\d{2}$/, { timeout: 20_000 });
  await expect(box).toHaveAttribute('data-highlight', 'none');

  // The long bar is too big for the printer: a DFM error, so no quote.
  await page.getByRole('button', { name: 'Bar 400 × 20 × 20 mm' }).click();
  await expect(page.getByText("The part has DFM errors, so it can't be quoted.")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('button', { name: 'Get quote' })).toBeDisabled();
  const buildVolume = page.locator('.check', { hasText: 'Fits the build volume' });
  await expect(buildVolume).toHaveClass(/check-error/);
  // A new file is shown again by itself, even though the last one was hidden.
  await expect(page.getByRole('img', { name: '3D preview of bar_400x20x20mm.stl' })).toHaveAttribute('data-highlight', 'EXCEEDS_BUILD_VOLUME');
  await expect(buildVolume.getByRole('button', { name: 'Hide in 3D' })).toBeVisible();
});

test('wall thickness: the thin wall is painted red by itself, the thick bracket passes', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Thin-wall bracket' }).click();
  const thin = page.getByRole('img', { name: '3D preview of l_bracket_thin_wall.stl' });
  await expect(thin).toHaveAttribute('data-state', 'ready');

  // Measured on the server: a ray cast inward from every triangle finds the 0.6 mm wall.
  const walls = page.locator('.check', { hasText: 'Walls at least 1 mm thick' });
  await expect(walls).toHaveClass(/check-warning/, { timeout: 20_000 });
  await expect(page.getByLabel('DFM checks')).toContainText('4/5 passed');
  await expect(walls).toContainText('thinnest 0.6 mm');
  await expect(thin).toHaveAttribute('data-highlight', 'THIN_WALLS'); // shown by itself
  await expect(thin).toHaveAttribute('data-thin-triangles', /^[1-9]\d*$/); // the map lined up with the file
  await expect(walls).toContainText('Walls under 1 mm show in red.');
  await expect(page.getByRole('button', { name: 'Get quote' })).toBeEnabled(); // a warning: still quoted

  await page.getByRole('button', { name: 'Thick-wall bracket' }).click();
  await expect(page.getByLabel('DFM checks')).toContainText('5/5 passed', { timeout: 20_000 });
  const thick = page.getByRole('img', { name: '3D preview of l_bracket_thick_wall.stl' });
  await expect(thick).toHaveAttribute('data-thin-triangles', '0');
  await expect(thick).toHaveAttribute('data-highlight', 'none'); // all passed: nothing to show
});

test('a file over 25 MB is refused in the browser, before anything is sent', async ({ page }) => {
  const registrations: string[] = [];
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/v1/files')) registrations.push(r.url());
  });
  await page.goto('/');

  const size = 26 * 1024 * 1024;
  await page.getByLabel(/Part file/).setInputFiles({ name: 'huge.stl', mimeType: 'model/stl', buffer: Buffer.alloc(size) });

  const error = page.getByRole('alert').filter({ hasText: 'File too large to upload.' });
  await expect(error).toContainText('File is too large: 26.0 MB. The limit is 25 MB.');
  await expect(page.getByRole('button', { name: 'Get quote' })).toHaveCount(0);
  expect(registrations).toEqual([]);

  // A normal file afterwards clears the message and uploads as usual.
  await page.getByRole('button', { name: 'Cube 10 mm' }).click();
  await expect(page.getByLabel('DFM checks')).toContainText('5/5 passed', { timeout: 20_000 });
  await expect(error).toHaveCount(0);
});

test('viewer tools: standard views, display modes and a section plane', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Cube 10 mm' }).click();
  const cube = page.getByRole('img', { name: '3D preview of cube_10mm.stl' });
  await expect(cube).toHaveAttribute('data-state', 'ready');

  await page.getByRole('button', { name: 'Top', exact: true }).click();
  await expect(cube).toHaveAttribute('data-view', 'top');
  await expect(page.getByRole('button', { name: 'Top', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Home' }).click();
  await expect(cube).toHaveAttribute('data-view', 'iso');

  await page.getByLabel('Display mode').selectOption('wireframe');
  await expect(cube).toHaveAttribute('data-display', 'wireframe');

  await page.getByRole('button', { name: 'Section' }).click();
  const section = page.getByRole('group', { name: 'Section plane' });
  await section.getByRole('button', { name: 'X', exact: true }).click();
  await expect(cube).toHaveAttribute('data-section', 'x');
  await expect(section).toContainText('x = 0.00 mm'); // starts through the middle
  await section.getByRole('slider').fill('1');
  await expect(section).toContainText('x = 5.00 mm');
  await section.getByRole('button', { name: 'Off' }).click();
  await expect(cube).toHaveAttribute('data-section', 'off');
});
