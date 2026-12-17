// Browser end-to-end tests: start the local API and the plugin simulator, then drive a real browser.
// `npm run test:e2e`. No AWS and no Google: the API runs in local mode with in-memory store and queues.
//
// Two projects, each with its own client dev server:
// - local   (port 5174): VITE_AUTH_MODE=dev, the full quote flow against the local API.
// - cognito (port 5175): VITE_AUTH_MODE=cognito with made-up public IDs (e2e/fakeCognito.ts); checks
//   that "Sign in with Google" sends the browser to Cognito with PKCE. The test intercepts those
//   requests, so nothing leaves the machine.
//
// Own ports, so it never reuses a dev server you already have running, and every VITE_ setting is
// given here: env vars beat client/.env.local (which may point at a deployed API) in Vite.
import { defineConfig } from '@playwright/test';
import { FAKE_COGNITO } from './e2e/fakeCognito';

const API_PORT = 8010;
const LOCAL_PORT = 5174;
const COGNITO_PORT = 5175;
const LOCAL_URL = `http://localhost:${LOCAL_PORT}`;
const COGNITO_URL = `http://localhost:${COGNITO_PORT}`;

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  reporter: 'list',
  use: {
    // Uses your installed Google Chrome, so no browser download is needed. Without Chrome:
    // `npx playwright install chromium`, then run with E2E_BROWSER_CHANNEL=chromium.
    channel: process.env.E2E_BROWSER_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'local', testMatch: 'quote.spec.ts', use: { baseURL: LOCAL_URL } },
    { name: 'cognito', testMatch: 'signin.spec.ts', use: { baseURL: COGNITO_URL } },
    // README images (docs/images/). Only with `npm run screenshots`, never in a normal test run.
    ...(process.env.SCREENSHOTS ? [{ name: 'docs', testMatch: 'screenshots.spec.ts', timeout: 120_000, use: { baseURL: LOCAL_URL } }] : []),
  ],
  webServer: [
    {
      command: `.venv/bin/python -m uvicorn app.main:app --port ${API_PORT}`,
      cwd: '../api',
      url: `http://localhost:${API_PORT}/health`,
      reuseExistingServer: false,
      env: {
        APP_MODE: 'local',
        PUBLIC_BASE_URL: `http://localhost:${API_PORT}`,
        ALLOWED_ORIGINS: LOCAL_URL,
        STEP_ENABLED: 'false',
      },
    },
    {
      command: `npx vite --port ${LOCAL_PORT} --strictPort`,
      url: LOCAL_URL,
      reuseExistingServer: false,
      env: {
        VITE_AUTH_MODE: 'dev',
        VITE_API_URL: `http://localhost:${API_PORT}`,
        VITE_DEV_TOKENS: 'dev-acme-alice=alice @ acme,dev-globex-bob=bob @ globex',
      },
    },
    {
      command: `npx vite --port ${COGNITO_PORT} --strictPort`,
      url: COGNITO_URL,
      reuseExistingServer: false,
      env: {
        VITE_AUTH_MODE: 'cognito',
        VITE_API_URL: `http://localhost:${API_PORT}`,
        VITE_COGNITO_AUTHORITY: FAKE_COGNITO.authority,
        VITE_COGNITO_CLIENT_ID: FAKE_COGNITO.clientId,
        VITE_COGNITO_DOMAIN: FAKE_COGNITO.domain,
      },
    },
  ],
});
