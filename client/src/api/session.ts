// Who the simulator is signed in as, and where the API lives.
// By default: the API's fake local tokens (see api/app/config.py), which only work in local mode.
// For a deployed API, set VITE_DEV_TOKENS in .env.local (never committed) to your own tokens.
// Switching user in the debug drawer shows tenant isolation: globex gets 404 for acme's file.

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

export const DEV_USERS: DevUser[] = parseUsers(import.meta.env.VITE_DEV_TOKENS);

let currentToken = DEV_USERS[0]!.token;

export function getToken(): string {
  return currentToken;
}

export function setToken(token: string): void {
  currentToken = token;
}

export function apiBaseUrl(): string {
  const base = import.meta.env.VITE_API_URL || 'http://localhost:8000';
  return base.replace(/\/+$/, ''); // SAM's ApiUrl output ends with "/"
}
