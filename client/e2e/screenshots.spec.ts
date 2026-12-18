// Makes the README images (docs/images/hero.png, demo.gif) and the link preview (client/public/og-image.png). Run `npm run screenshots`
// (needs ffmpeg for the GIF). Local mode with the fake dev users, so no real name, email or address
// ends up in a picture. Not part of `npm run test:e2e`.
import { expect, test, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const IMAGES = fileURLToPath(new URL('../../docs/images/', import.meta.url));
const VIEWPORT = { width: 1280, height: 760 };

/** Wait until the viewer shows a failed check on the part (it picks the worst one by itself). */
async function expectHighlight(page: Page, code: string) {
  await expect(page.locator('.part-viewer [data-highlight]')).toHaveAttribute('data-highlight', code);
}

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
  await expectHighlight(page, 'NOT_WATERTIGHT'); // shown by itself, no click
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
  await expectHighlight(page, 'NOT_WATERTIGHT'); // shown by itself, no click
  await page.mouse.move(600, 600);
  await page.waitForTimeout(800);
  await page.screenshot({ path: fileURLToPath(new URL('../public/og-image.png', import.meta.url)) });
  await page.close();
});

test('demo GIF: quote a part, then see its DFM problems on the part itself', async ({ browser }) => {
  // Frames are 2x screenshots (2560 x 1520), see startScreencast.
  const frames = fileURLToPath(new URL('../test-results/demo-frames/', import.meta.url));
  rmSync(frames, { recursive: true, force: true });
  mkdirSync(frames, { recursive: true });
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });
  const pause = (ms: number) => page.waitForTimeout(ms);
  const panel = page.locator('.panel');
  await page.goto('/');
  const shots = await startScreencast(page, frames);

  // 1. A good part: 5/5 checks, then a quote.
  await pause(1200);
  await openSample(page, 'Cube 10 mm', '5/5 passed');
  await pause(1500);
  await page.getByRole('button', { name: 'Get quote' }).click();
  const total = page.locator('.total');
  await expect(total).toHaveText(/\$/, { timeout: 20_000 });
  await total.scrollIntoViewIfNeeded();
  await pause(2200);

  // 2. An open box: "Closed solid" fails, and its open edges show in red without a click.
  await panel.evaluate((el) => el.scrollTo({ top: 0 }));
  await openSample(page, 'Open box 10 mm', '4/5 passed');
  await pause(800);
  await expectHighlight(page, 'NOT_WATERTIGHT'); // shown by itself, no click
  await pause(2200);

  // 3. A bracket with a 0.6 mm wall: the thin wall turns red on the part as soon as it's analyzed.
  await panel.evaluate((el) => el.scrollTo({ top: 0 }));
  await page.getByRole('button', { name: 'Thin-wall bracket' }).click();
  const walls = page.locator('.check', { hasText: 'Walls at least 1 mm thick' });
  await expect(walls).toHaveClass(/check-warning/, { timeout: 20_000 });
  await panel.evaluate((el) => {
    const card = el.querySelector('.dfm') as HTMLElement; // start the panel at the DFM checks
    el.scrollTo({ top: card.offsetTop - 120, behavior: 'smooth' });
  });
  await expectHighlight(page, 'THIN_WALLS'); // red by itself, no click
  await pause(2600);

  // A slow drag in the viewport turns the part, like a user orbiting it.
  await page.mouse.move(330, 420);
  await page.mouse.down();
  await page.mouse.move(530, 400, { steps: 40 });
  await page.mouse.up();
  await pause(1200);

  // Section: from the front, cut through the middle (Y) and keep the far half, so the cut face looks
  // at you: the 0.6 mm wall next to the 4 mm base.
  await page.getByRole('button', { name: 'Front', exact: true }).click();
  await pause(900);
  await page.getByRole('button', { name: 'Zoom in' }).click();
  await pause(600);
  await page.getByRole('button', { name: 'Section' }).click();
  const section = page.getByRole('group', { name: 'Section plane' });
  await section.getByRole('button', { name: 'Y', exact: true }).click();
  await section.getByRole('button', { name: 'Flip side' }).click();
  for (const position of [0.2, 0.3, 0.4, 0.5]) {
    await section.getByRole('slider').fill(String(position));
    await pause(300);
  }
  await page.getByRole('button', { name: 'Section' }).click(); // close the popover; the cut stays on
  await page.mouse.move(640, 740); // no hover highlight on a button
  await pause(2800);

  await shots.stop();
  await page.close();
  // 10 fps, 1600 px wide, 64 colours: the UI is flat and dark, so this stays sharp at a few MB.
  const palette = 'fps=10,scale=1600:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle';
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', shots.list, '-vf', palette, `${IMAGES}demo.gif`]);
});

/**
 * Record the page as a stream of 2x screenshots (CDP). Chrome's screencast and Playwright's video
 * both capture at 1x, which is too soft for a large GIF. Each frame keeps the time it was taken;
 * stop() writes an ffmpeg concat list with each frame's duration, so the GIF plays in real time.
 */
async function startScreencast(page: Page, dir: string) {
  const cdp = await page.context().newCDPSession(page);
  const shots: { file: string; at: number }[] = [];
  let recording = true;
  // Without clip.scale, CDP returns 1x pixels even on a deviceScaleFactor: 2 page.
  const clip = { x: 0, y: 0, ...VIEWPORT, scale: 2 };
  const loop = (async () => {
    while (recording) {
      const at = Date.now() / 1000;
      const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', optimizeForSpeed: true, clip });
      const file = `${dir}f${String(shots.length).padStart(5, '0')}.png`;
      writeFileSync(file, Buffer.from(data, 'base64'));
      shots.push({ file, at });
    }
  })();
  const list = `${dir}frames.txt`;
  return {
    list,
    async stop() {
      recording = false;
      await loop;
      const last = shots.at(-1);
      if (!last) throw new Error('no frames were captured');
      const end = last.at + 0.5; // hold the last frame briefly
      const lines = shots.map((s, i) => `file '${s.file}'\nduration ${((shots[i + 1]?.at ?? end) - s.at).toFixed(3)}`);
      writeFileSync(list, `${lines.join('\n')}\nfile '${last.file}'\n`);
    },
  };
}
