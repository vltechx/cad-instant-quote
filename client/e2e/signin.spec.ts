// cognito mode, in a real browser, without Google or AWS: the signed-out panel offers only
// "Sign in with Google", and clicking it sends the browser to Cognito's authorize endpoint with
// Authorization Code + PKCE and Google preselected. Both Cognito URLs are intercepted below.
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
