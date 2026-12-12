// A pretend CAD window: toolbar, an empty 3D viewport, and our plugin docked on the right.
// Two ways to be signed in (see auth/config.ts): dev tokens for the local API, or Google via Cognito.

import { useState, type ReactNode } from 'react';
import { useAuth } from 'react-oidc-context';
import { useQuoteNotifications } from './api/notifications';
import { DEV_USERS, setToken } from './api/session';
import { cognitoLogoutUrl, type CognitoSettings } from './auth/config';
import { AccountBar, SignInCard } from './auth/SignIn';
import { PluginPanel } from './components/PluginPanel';

function CadWindow({ fileName, children }: { fileName: string | null; children: ReactNode }) {
  return (
    <div className="cad">
      <header className="toolbar">
        <strong>CAD workspace</strong>
        <span className="muted">File · Edit · View · Insert · Tools · Apps</span>
      </header>
      <main className="viewport" aria-label="3D viewport (simulated)">
        <div className="viewport-label">{fileName ?? 'Open a part from the Instant Quote panel →'}</div>
        <div className="axes" aria-hidden="true">
          <span className="axis-x">X</span>
          <span className="axis-y">Y</span>
          <span className="axis-z">Z</span>
        </div>
      </main>
      {children}
    </div>
  );
}

/** Local API: fake dev tokens, switchable in the debug drawer to show tenant isolation. */
export function DevApp() {
  const [token, setTokenState] = useState(DEV_USERS[0]!.token);
  const [fileName, setFileName] = useState<string | null>(null);
  const notifications = useQuoteNotifications(token);

  function changeToken(next: string) {
    setToken(next); // used by api/http.ts for the Authorization header
    setTokenState(next); // part of the query keys, so queries refetch as the new user
  }

  const identity = (
    <>
      <label className="field">
        Signed in as (dev token)
        <select value={token} onChange={(e) => changeToken(e.target.value)}>
          {DEV_USERS.map((u) => (
            <option key={u.token} value={u.token}>
              {u.label}
            </option>
          ))}
        </select>
      </label>
      <p className="muted small">Switch to bob @ globex: acme's file and quote answer 404, not 403.</p>
    </>
  );

  return (
    <CadWindow fileName={fileName}>
      <PluginPanel token={token} identity={identity} notifications={notifications} onFileChosen={setFileName} />
    </CadWindow>
  );
}

/** Deployed API: Google sign-in through Cognito. The access token stays in memory. */
export function CognitoApp({ settings }: { settings: CognitoSettings }) {
  const auth = useAuth();
  const [fileName, setFileName] = useState<string | null>(null);
  const token = auth.isAuthenticated ? (auth.user?.access_token ?? null) : null;
  // Set during render, not in an effect: the panel's queries start in its own effects, which run
  // before this component's, and they must already send the new token. Idempotent, so safe to repeat.
  setToken(token);
  const notifications = useQuoteNotifications(token ?? '', false); // no WebSocket on AWS: poll

  async function signOut() {
    await auth.removeUser(); // forget the tokens in memory
    window.location.assign(cognitoLogoutUrl(settings, window.location.origin)); // end the Cognito session too
  }

  if (!token) {
    return (
      <CadWindow fileName={null}>
        <aside className="panel">
          <header className="panel-header">
            <h1>Instant Quote</h1>
            <p className="muted small">CAD plugin simulator (a real plugin would be C#/C++ with an embedded web panel)</p>
          </header>
          <SignInCard
            loading={auth.isLoading || auth.activeNavigator !== undefined}
            error={auth.error?.message}
            onSignIn={() => void auth.signinRedirect()}
            onTryAnotherAccount={() => void signOut()}
          />
        </aside>
      </CadWindow>
    );
  }

  const email = String(auth.user?.profile.email ?? auth.user?.profile.sub ?? 'unknown');
  const identity = <p className="small">Signed in with Google as {email}. Your files and quotes belong to your own tenant.</p>;
  return (
    <CadWindow fileName={fileName}>
      <PluginPanel
        token={token}
        identity={identity}
        account={<AccountBar email={email} onSignOut={() => void signOut()} />}
        notifications={notifications}
        onFileChosen={setFileName}
      />
    </CadWindow>
  );
}
