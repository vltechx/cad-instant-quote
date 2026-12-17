// cognito mode, in a real browser, without Google or AWS: the signed-out panel offers "Sign in with
// Google" (no upload picker), and clicking it sends the browser to Cognito's authorize endpoint with
// Authorization Code + PKCE and Google preselected. Both Cognito URLs are intercepted below.
// Signed out, the 3D viewer still works for the sample parts and your own STL, with no API calls.
import { expect, test, type Page } from '@playwright/test';
import { FAKE_COGNITO } from './fakeCognito';

// The discovery document Cognito serves at <authority>/.well-known/openid-configuration (trimmed).
const discovery = {
  issuer: FAKE_COGNITO.authority,
  authorization_endpoint: `${FAKE_COGNITO.domain}/oauth2/authorize`,
  token_endpoint: `${FAKE_COGNITO.domain}/oauth2/token`,
  userinfo_endpoint: `${FAKE_COGNITO.domain}/oauth2/userInfo`,
  jwks_uri: `${FAKE_COGNITO.authority}/.well-known/jwks.json`,
  response_types_supported: ['code', 'token'],
  scopes_supported: ['openid', 'email', 'profile'],
  code_challenge_methods_supported: ['S256'],
};

test('signed out: Sign in with Google goes to Cognito with PKCE, no dev tokens anywhere', async ({ page }) => {
  await page.route(`${FAKE_COGNITO.authority}/.well-known/openid-configuration`, (route) =>
    route.fulfill({ json: discovery, headers: { 'access-control-allow-origin': '*' } }),
  );
  await page.route(`${FAKE_COGNITO.domain}/oauth2/authorize**`, (route) =>
    route.fulfill({ contentType: 'text/html', body: '<h1>Cognito login (stubbed by the test)</h1>' }),
  );
  const apiCalls: string[] = [];
  page.on('request', (request) => {
    if (request.url().includes('localhost:8010/v1/')) apiCalls.push(request.url());
  });

  await page.goto('/');

  // Only the sign-in card: no file picker, no dev-user switcher, no API calls before sign-in.
  const signIn = page.getByRole('button', { name: 'Sign in with Google' });
  await expect(signIn).toBeVisible();
  await expect(page.getByText('Demo · fake prices')).toBeVisible(); // even before sign-in
  await expect(page.getByLabel(/Part file/)).toHaveCount(0);
  await expect(page.getByText('dev token')).toHaveCount(0);
  expect(await page.evaluate(() => Object.keys(window.localStorage))).toEqual([]); // nothing stored

  const authorize = page.waitForRequest((request) => request.url().startsWith(`${FAKE_COGNITO.domain}/oauth2/authorize`));
  await signIn.click();
  const params = new URL((await authorize).url()).searchParams;

  expect(params.get('response_type')).toBe('code');
  expect(params.get('client_id')).toBe(FAKE_COGNITO.clientId);
  expect(params.get('redirect_uri')).toBe('http://localhost:5175/');
  expect(params.get('scope')?.split(' ')).toEqual(expect.arrayContaining(['openid', 'email', 'profile']));
  expect(params.get('identity_provider')).toBe('Google'); // straight to Google, skipping Cognito's page
  expect(params.get('code_challenge_method')).toBe('S256'); // PKCE
  expect(params.get('code_challenge')).toMatch(/^[A-Za-z0-9_-]{43}$/); // base64url SHA-256
  expect(params.get('state')).toBeTruthy();
  await expect(page.getByText('Cognito login (stubbed by the test)')).toBeVisible();
  expect(apiCalls).toEqual([]);
});

test('refused account: friendly message, and "Try another account" ends the Cognito session', async ({ page }) => {
  await page.route(`${FAKE_COGNITO.authority}/.well-known/openid-configuration`, (route) =>
    route.fulfill({ json: discovery, headers: { 'access-control-allow-origin': '*' } }),
  );
  // Cognito accepts the Google sign-in and sends the browser back with a code...
  await page.route(`${FAKE_COGNITO.domain}/oauth2/authorize**`, (route) => {
    const state = new URL(route.request().url()).searchParams.get('state') ?? '';
    return route.fulfill({ status: 302, headers: { location: `http://localhost:5175/?code=fake-code&state=${state}` } });
  });
  // ...but the allowlist trigger refuses the account when the code is swapped for tokens (real wording).
  await page.route(`${FAKE_COGNITO.domain}/oauth2/token`, (route) =>
    route.fulfill({
      status: 400,
      headers: { 'access-control-allow-origin': '*' },
      json: {
        error:
          'PreTokenGeneration failed with error This account is not allowed to use this app.. (Service: ' +
          'AWSCognitoIdentityProviderInternalService; Status Code: 400; Error Code: UserLambdaValidationException)',
      },
    }),
  );
  await page.route(`${FAKE_COGNITO.domain}/logout**`, (route) =>
    route.fulfill({ contentType: 'text/html', body: '<h1>Cognito logout (stubbed by the test)</h1>' }),
  );

  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with Google' }).click();

  const alert = page.getByRole('alert');
  await expect(alert).toContainText("This Google account isn't allowed to use this app.");
  await expect(alert).not.toContainText('UserLambdaValidationException'); // no raw Cognito text
  await expect(page).toHaveURL('http://localhost:5175/'); // ?code=...&state=... tidied away

  const logout = page.waitForRequest((request) => request.url().startsWith(`${FAKE_COGNITO.domain}/logout`));
  await alert.getByRole('button', { name: 'Try another account' }).click();
  const params = new URL((await logout).url()).searchParams;
  expect(params.get('client_id')).toBe(FAKE_COGNITO.clientId);
  expect(params.get('logout_uri')).toBe('http://localhost:5175/'); // must be one of the client's LogoutURLs
});

test('signed out: sample parts and your own STL open in the 3D viewer, with no API calls', async ({ page }) => {
  await page.route(`${FAKE_COGNITO.authority}/.well-known/openid-configuration`, (route) =>
    route.fulfill({ json: discovery, headers: { 'access-control-allow-origin': '*' } }),
  );
  const apiCalls: string[] = [];
  page.on('request', (request) => {
    if (request.url().includes('localhost:8010/v1/')) apiCalls.push(request.url());
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'Cube 10 mm' }).click();
  const cube = page.getByRole('img', { name: '3D preview of cube_10mm.stl' });
  await expect(cube).toHaveAttribute('data-state', 'ready');
  await expect(cube).toHaveAttribute('data-triangles', '12');
  await expect(page.getByLabel('Dimensions')).toContainText('10.00 mm'); // measured in the browser, no API

  // Your own file: read in the browser, never uploaded.
  await page.getByLabel(/Open your own STL/).setInputFiles('../api/samples/open_box_10mm.stl');
  await expect(page.getByRole('img', { name: '3D preview of open_box_10mm.stl' })).toHaveAttribute('data-state', 'ready');

  await expect(page.getByRole('button', { name: 'Sign in with Google' })).toBeVisible(); // still signed out
  expect(apiCalls).toEqual([]);
});

// --- Staying signed in across a reload (tokens in sessionStorage) ---

const b64url = (value: object): string => Buffer.from(JSON.stringify(value)).toString('base64url');
/** An ID token shaped like Cognito's. The client reads its claims but doesn't check the signature
 *  (the API does that for access tokens), so a dummy signature is enough here. */
function fakeIdToken(): string {
  const now = Math.floor(Date.now() / 1000);
  const claims = { iss: FAKE_COGNITO.authority, aud: FAKE_COGNITO.clientId, sub: 'user-1', email: 'alice@example.com', name: 'Alice Example', iat: now, exp: now + 3600 };
  return `${b64url({ alg: 'RS256', typ: 'JWT' })}.${b64url(claims)}.sig`;
}

/** Stubs Cognito for a full sign-in; returns the grant_type of every token request. */
async function stubCognitoSignIn(page: Page, refresh: 'works' | 'fails' = 'works'): Promise<string[]> {
  const grants: string[] = [];
  await page.route(`${FAKE_COGNITO.authority}/.well-known/openid-configuration`, (route) =>
    route.fulfill({ json: discovery, headers: { 'access-control-allow-origin': '*' } }),
  );
  await page.route(`${FAKE_COGNITO.domain}/oauth2/authorize**`, (route) => {
    const state = new URL(route.request().url()).searchParams.get('state') ?? '';
    return route.fulfill({ status: 302, headers: { location: `http://localhost:5175/?code=fake-code&state=${state}` } });
  });
  await page.route(`${FAKE_COGNITO.domain}/oauth2/token`, (route) => {
    const grant = new URLSearchParams(route.request().postData() ?? '').get('grant_type') ?? '';
    grants.push(grant);
    const headers = { 'access-control-allow-origin': '*' };
    if (grant === 'refresh_token' && refresh === 'fails') {
      return route.fulfill({ status: 400, headers, json: { error: 'invalid_grant' } });
    }
    return route.fulfill({
      headers,
      json: { access_token: `access-${grants.length}`, id_token: fakeIdToken(), refresh_token: 'refresh-1', token_type: 'Bearer', expires_in: 3600 },
    });
  });
  return grants;
}

const USER_KEY = `oidc.user:${FAKE_COGNITO.authority}:${FAKE_COGNITO.clientId}`;

/** Make the saved access token look expired, as after more than an hour away. */
async function expireSavedToken(page: Page): Promise<void> {
  await page.evaluate((key) => {
    const user = JSON.parse(window.sessionStorage.getItem(key)!) as { expires_at: number };
    user.expires_at = Math.floor(Date.now() / 1000) - 60;
    window.sessionStorage.setItem(key, JSON.stringify(user));
  }, USER_KEY);
}

test('a reload stays signed in: tokens in sessionStorage, nothing in localStorage', async ({ page }) => {
  const grants = await stubCognitoSignIn(page);
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with Google' }).click();
  await expect(page.getByText('Signed in as')).toContainText('Alice Example');

  await page.reload();
  await expect(page.getByText('Signed in as')).toContainText('Alice Example');
  await expect(page.getByText('alice@example.com')).toHaveCount(0); // the name shows, never the email
  expect(grants).toEqual(['authorization_code']); // the saved token was still valid: no new request
  expect(await page.evaluate((key) => window.sessionStorage.getItem(key) !== null, USER_KEY)).toBe(true);
  expect(await page.evaluate(() => Object.keys(window.localStorage))).toEqual([]);
});

test('after the access token expired, a reload renews it with the refresh token', async ({ page }) => {
  const grants = await stubCognitoSignIn(page);
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with Google' }).click();
  await expect(page.getByText('Signed in as')).toBeVisible();

  await expireSavedToken(page);
  await page.reload();
  await expect(page.getByText('Signed in as')).toContainText('Alice Example');
  expect(grants).toEqual(['authorization_code', 'refresh_token']);
});

test('if the refresh token is no longer valid, a reload shows the sign-in card, without an error', async ({ page }) => {
  await stubCognitoSignIn(page, 'fails');
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with Google' }).click();
  await expect(page.getByText('Signed in as')).toBeVisible();

  await expireSavedToken(page);
  await page.reload();
  await expect(page.getByRole('button', { name: 'Sign in with Google' })).toBeEnabled();
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect.poll(() => page.evaluate((key) => window.sessionStorage.getItem(key), USER_KEY)).toBeNull();
});
