// How the simulator signs in, chosen at build time by VITE_AUTH_MODE:
// - 'dev' (default): the local API's fake dev tokens, with a user switcher in the debug drawer.
// - 'cognito': Google sign-in through Amazon Cognito, for the deployed API. VITE_DEV_TOKENS is never read.
//
// Everything here is public: an issuer URL, an app client ID (the client has no secret) and a login
// domain. Safe in the browser bundle and in Vercel's environment variables.
//
// Flow: Authorization Code + PKCE. oidc-client-ts always sends a PKCE challenge, so a stolen code is
// useless without the verifier that never left this tab.

import { WebStorageStateStore } from 'oidc-client-ts';
import type { AuthProviderProps } from 'react-oidc-context';

export type AuthMode = 'dev' | 'cognito';

export const AUTH_MODE: AuthMode = import.meta.env.VITE_AUTH_MODE === 'cognito' ? 'cognito' : 'dev';

export interface CognitoSettings {
  /** Token issuer, e.g. https://cognito-idp.us-east-2.amazonaws.com/us-east-2_AbC123 (SAM output CognitoAuthority). */
  authority: string;
  /** App client ID (SAM output CognitoClientId). */
  clientId: string;
  /** Login domain, e.g. https://my-prefix.auth.us-east-2.amazoncognito.com (SAM output CognitoDomain). */
  domain: string;
}

function required(name: string, value: string | undefined): string {
  if (!value) throw new Error(`${name} must be set in .env.local when VITE_AUTH_MODE=cognito.`);
  return value.replace(/\/+$/, '');
}

// Each key is read by name, never `import.meta.env` as a whole: that would make Vite inline every
// VITE_ variable into the bundle, VITE_DEV_TOKENS included.
export function cognitoSettings(): CognitoSettings {
  return {
    authority: required('VITE_COGNITO_AUTHORITY', import.meta.env.VITE_COGNITO_AUTHORITY),
    clientId: required('VITE_COGNITO_CLIENT_ID', import.meta.env.VITE_COGNITO_CLIENT_ID),
    domain: required('VITE_COGNITO_DOMAIN', import.meta.env.VITE_COGNITO_DOMAIN),
  };
}

/** Settings for react-oidc-context's AuthProvider. `origin` is this app's own, e.g. http://localhost:5173. */
export function oidcConfig(settings: CognitoSettings, origin: string): AuthProviderProps {
  return {
    authority: settings.authority,
    client_id: settings.clientId,
    redirect_uri: `${origin}/`,
    post_logout_redirect_uri: `${origin}/`,
    response_type: 'code',
    scope: 'openid email profile',
    // Go straight to Google instead of Cognito's own page with a single "Continue with Google" button.
    extraQueryParams: { identity_provider: 'Google' },
    // Tokens live in sessionStorage: a reload stays signed in, closing the tab signs out, and other tabs
    // and sites can't see them. The trade-off: a script injected into this page could read them while
    // the tab is open (it could also call the API from the page anyway). Never localStorage, which would
    // keep them on disk across browser restarts. An expired token after a long break: useResumeSession.
    userStore: new WebStorageStateStore({ store: window.sessionStorage }),
    // The short-lived redirect state (incl. the PKCE verifier) must survive the trip to Google and back,
    // so it goes in sessionStorage: this tab only, removed once the sign-in completes.
    stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
    automaticSilentRenew: true, // refresh the 1-hour access token with the refresh token, while the page is open
    // Remove ?code=...&state=... from the address bar after the sign-in completes.
    onSigninCallback: () => window.history.replaceState({}, document.title, window.location.pathname),
  };
}

/** Cognito's logout endpoint: ends the Cognito session, then comes back here. Built by hand, not with
 *  oidc-client-ts's signoutRedirect: Cognito wants `client_id` + `logout_uri`, and after a refused
 *  sign-in there is no user (no ID token) for signoutRedirect to work with. */
export function cognitoLogoutUrl(settings: CognitoSettings, origin: string): string {
  const params = new URLSearchParams({ client_id: settings.clientId, logout_uri: `${origin}/` });
  return `${settings.domain}/logout?${params.toString()}`;
}
