// Makes the README images (docs/images/hero.png, demo.gif) and the link preview (client/public/og-image.png). Run `npm run screenshots`
// (needs ffmpeg for the GIF). Local mode with the fake dev users, so no real name, email or address
// ends up in a picture. Not part of `npm run test:e2e`.
import { expect, test, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const IMAGES = fileURLToPath(new URL('../../docs/images/', import.meta.url));
const VIEWPORT = { width: 1280, height: 760 };

/** Wait until a sample part is analyzed: its DFM card shows the expected count. */
async function openSample(page: Page, label: string, passed: string) {
  await page.getByRole('button', { name: label }).click();
  await expect(page.getByLabel('DFM checks')).toContainText(passed, { timeout: 20_000 });
}

test('hero screenshot: open box with its open edges shown in 3D', async ({ browser }) => {
  mkdirSync(IMAGES, { recursive: true });
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });
  await page.goto('/');
  await openSample(page, 'Open box 10 mm', '4/5 passed');
  await page.locator('.check', { hasText: 'Closed solid' }).getByRole('button', { name: 'Show in 3D' }).click();
  await page.mouse.move(640, 700); // no hover highlight on a button
  await page.waitForTimeout(800); // let the camera settle
  await page.screenshot({ path: `${IMAGES}hero.png` });
  await page.close();
});

test('link preview: public/og-image.png, 1200 x 630 for og:image', async ({ browser }) => {
  // The size LinkedIn, X and Slack expect (1.91:1). Served from the site root, see index.html.
  const page = await browser.newPage({ viewport: { width: 1200, height: 630 }, deviceScaleFactor: 1 });
  await page.goto('/');
  await openSample(page, 'Open box 10 mm', '4/5 passed');
  await page.locator('.check', { hasText: 'Closed solid' }).getByRole('button', { name: 'Show in 3D' }).click();
  await page.mouse.move(600, 600);
  await page.waitForTimeout(800);
  await page.screenshot({ path: fileURLToPath(new URL('../public/og-image.png', import.meta.url)) });
  await page.close();
});

test('demo GIF: pick a part, DFM checks, quote, show in 3D, section', async ({ browser }) => {
  const videos = fileURLToPath(new URL('../test-results/demo-video/', import.meta.url));
  rmSync(videos, { recursive: true, force: true });
  const context = await browser.newContext({ viewport: VIEWPORT, recordVideo: { dir: videos, size: VIEWPORT } });
  const page = await context.newPage();
  const pause = (ms: number) => page.waitForTimeout(ms);

  await page.goto('/');
  await pause(1200);
  await openSample(page, 'Cube 10 mm', '5/5 passed');
  await pause(1500);
  await page.getByRole('button', { name: 'Get quote' }).click();
  const total = page.locator('.total');
  await expect(total).toHaveText(/\$/, { timeout: 20_000 });
  await total.scrollIntoViewIfNeeded();
  await pause(2200);

  await page.locator('.panel').evaluate((panel) => panel.scrollTo({ top: 0 }));
  await openSample(page, 'Open box 10 mm', '4/5 passed');
  await pause(800);
  await page.locator('.check', { hasText: 'Closed solid' }).getByRole('button', { name: 'Show in 3D' }).click();
  await pause(2000);

  await page.getByRole('button', { name: 'Section' }).click();
  const section = page.getByRole('group', { name: 'Section plane' });
  // X: the iso camera sits on the +X side, so the cut face looks at you (a Y cut would face away).
  await section.getByRole('button', { name: 'X', exact: true }).click();
  for (const position of [0.75, 0.65, 0.55, 0.45, 0.35]) {
    await section.getByRole('slider').fill(String(position));
    await pause(300);
  }
  await pause(1800);

  const video = page.video()!;
  await context.close(); // finishes the video file
  // 10 fps, 960 px wide, 64 colours: the UI is flat and dark, so this stays sharp at about 1-2 MB.
  const palette = 'fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle';
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', '0.8', '-i', await video.path(), '-vf', palette, `${IMAGES}demo.gif`]);
});
