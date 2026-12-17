// The bearer token the API calls send, and where the API lives.
// - dev mode: the API's fake local tokens (see api/app/config.py), which only work in local mode.
//   Switching user in the debug drawer shows tenant isolation: globex gets 404 for acme's file.
// - cognito mode: the signed-in user's Cognito access token, set by the app after Google sign-in.
//   VITE_DEV_TOKENS is not read at all.


export interface DevUser {
  token: string;
  label: string;
}

const LOCAL_USERS: DevUser[] = [
  { token: 'dev-acme-alice', label: 'alice @ acme' },
  { token: 'dev-acme-carol', label: 'carol @ acme' },
  { token: 'dev-globex-bob', label: 'bob @ globex' },
];

/** "token1=alice @ acme,token2=bob @ globex" → users. */
function parseUsers(value: string | undefined): DevUser[] {
  const users = (value ?? '')
    .split(',')
    .map((entry) => entry.split('='))
    .filter((parts): parts is [string, string] => parts.length === 2 && parts[0]!.trim() !== '')
    .map(([token, label]) => ({ token: token.trim(), label: label.trim() }));
  return users.length > 0 ? users : LOCAL_USERS;
}

// Compared on import.meta.env directly (not via AUTH_MODE) so that Vite inlines both values and the
// minifier drops this branch from a cognito build: VITE_DEV_TOKENS can't end up in that bundle.
export const DEV_USERS: DevUser[] =
  import.meta.env.VITE_AUTH_MODE === 'cognito' ? [] : parseUsers(import.meta.env.VITE_DEV_TOKENS);

// The token for the current request, in memory (cognito mode: oidc-client-ts keeps it in sessionStorage).
let currentToken: string | null = DEV_USERS[0]?.token ?? null;

export function getToken(): string | null {
  return currentToken;
}

export function setToken(token: string | null): void {
  currentToken = token;
}

export function apiBaseUrl(): string {
  const base = import.meta.env.VITE_API_URL || 'http://localhost:8000';
  return base.replace(/\/+$/, ''); // SAM's ApiUrl output ends with "/"
}
