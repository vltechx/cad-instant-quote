// Browser end-to-end test: starts the local API and the plugin simulator, then drives a real browser.
// `npm run test:e2e`. No AWS: the API runs in local mode with in-memory store and queues.
//
// Own ports (API 8010, client 5174), so it never reuses a dev server you already have running, and
// it ignores client/.env.local (which may point at a deployed API): env vars beat .env files in Vite.
import { defineConfig } from '@playwright/test';

const API_PORT = 8010;
const CLIENT_PORT = 5174;
const CLIENT_URL = `http://localhost:${CLIENT_PORT}`;

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: CLIENT_URL,
    // Uses your installed Google Chrome, so no browser download is needed. Without Chrome:
    // `npx playwright install chromium`, then run with E2E_BROWSER_CHANNEL=chromium.
    channel: process.env.E2E_BROWSER_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: `.venv/bin/python -m uvicorn app.main:app --port ${API_PORT}`,
      cwd: '../api',
      url: `http://localhost:${API_PORT}/health`,
      reuseExistingServer: false,
      env: {
        APP_MODE: 'local',
        PUBLIC_BASE_URL: `http://localhost:${API_PORT}`,
        ALLOWED_ORIGINS: CLIENT_URL,
        STEP_ENABLED: 'false',
      },
    },
    {
      command: `npx vite --port ${CLIENT_PORT} --strictPort`,
      url: CLIENT_URL,
      reuseExistingServer: false,
      env: {
        VITE_API_URL: `http://localhost:${API_PORT}`,
        VITE_DEV_TOKENS: 'dev-acme-alice=alice @ acme,dev-globex-bob=bob @ globex',
      },
    },
  ],
});
