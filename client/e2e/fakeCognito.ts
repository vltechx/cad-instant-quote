// Made-up, public-shaped Cognito settings for the cognito-mode browser test. Nothing here exists in AWS:
// the test intercepts every request to these URLs.
export const FAKE_COGNITO = {
  authority: 'https://cognito-idp.us-east-2.amazonaws.com/us-east-2_E2ETEST',
  clientId: 'e2e-test-client',
  domain: 'https://e2e-test.auth.us-east-2.amazoncognito.com',
};
