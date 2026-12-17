// cognito mode, in a real browser, without Google or AWS: the signed-out panel offers "Sign in with
// Google" (no upload picker), and clicking it sends the browser to Cognito's authorize endpoint with
// Authorization Code + PKCE and Google preselected. Both Cognito URLs are intercepted below.
// Signed out, the 3D viewer still works for the sample parts and your own STL, with no API calls.
import { expect, test } from '@playwright/test';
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

  // Your own file: read in the browser, never uploaded.
  await page.getByLabel(/Open your own STL/).setInputFiles('../api/samples/open_box_10mm.stl');
  await expect(page.getByRole('img', { name: '3D preview of open_box_10mm.stl' })).toHaveAttribute('data-state', 'ready');

  await expect(page.getByRole('button', { name: 'Sign in with Google' })).toBeVisible(); // still signed out
  expect(apiCalls).toEqual([]);
});
