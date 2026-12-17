// A pretend CAD window: toolbar, a 3D viewport showing the picked part, and our plugin docked on the right.
// Two ways to be signed in (see auth/config.ts): dev tokens for the local API, or Google via Cognito.

import { lazy, Suspense, useState, type ReactNode } from 'react';
import { useAuth } from 'react-oidc-context';
import { useQuoteNotifications } from './api/notifications';
import type { WarningCode } from './api/types';
import { DEV_USERS, setToken } from './api/session';
import { cognitoLogoutUrl, type CognitoSettings } from './auth/config';
import { AccountBar, SignInCard } from './auth/SignIn';
import { useResumeSession } from './auth/useResumeSession';
import { PluginPanel } from './components/PluginPanel';
import { PreviewCard } from './components/PreviewCard';

// three.js is ~150 KB gzipped: load the viewer only when a part is opened, not for the sign-in screen.
const PartViewer = lazy(() => import('./components/PartViewer'));

const isStl = (file: File) => file.name.toLowerCase().endsWith('.stl');

interface ViewportProps {
  file: File | null;
  /** A failed DFM check to show in 3D (from the plugin panel's "Show in 3D"). */
  highlight?: WarningCode | null;
}

function Viewport({ file, highlight = null }: ViewportProps) {
  if (!file) return <div className="viewport-label">Open a part for DFM checks and an instant quote from the Instant Quote panel →</div>;
  return (
    <>
      <div className="viewport-label">{file.name}</div>
      {isStl(file) ? (
        <Suspense fallback={<p className="viewer-note">Loading 3D preview…</p>}>
          <PartViewer file={file} highlight={highlight} />
        </Suspense>
      ) : (
        // STEP needs Open CASCADE to turn into triangles: several MB of WebAssembly in the browser.
        <p className="viewer-note">No 3D preview for STEP files yet. The quote still works.</p>
      )}
    </>
  );
}

function CadWindow({ file, highlight, children }: ViewportProps & { children: ReactNode }) {
  return (
    <div className="cad">
      <header className="toolbar">
        <strong>CAD workspace</strong>
        <span className="muted">File · Edit · View · Insert · Tools · Apps</span>
      </header>
      <main className={file ? 'viewport has-part' : 'viewport'} aria-label="3D viewport">
        <Viewport file={file} highlight={highlight} />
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
  const [file, setFile] = useState<File | null>(null);
  const [highlight, setHighlight] = useState<WarningCode | null>(null);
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
    <CadWindow file={file} highlight={highlight}>
      <PluginPanel
        token={token}
        identity={identity}
        notifications={notifications}
        onFileChosen={setFile}
        highlight={highlight}
        onHighlight={setHighlight}
      />
    </CadWindow>
  );
}

/** Deployed API: Google sign-in through Cognito. Tokens live in sessionStorage: a reload stays signed in. */
export function CognitoApp({ settings }: { settings: CognitoSettings }) {
  const auth = useAuth();
  useResumeSession();
  const [file, setFile] = useState<File | null>(null);
  const [previewFile, setPreviewFile] = useState<File | null>(null); // signed out: view only, never uploaded
  const [highlight, setHighlight] = useState<WarningCode | null>(null);
  const token = auth.isAuthenticated ? (auth.user?.access_token ?? null) : null;
  // Set during render, not in an effect: the panel's queries start in its own effects, which run
  // before this component's, and they must already send the new token. Idempotent, so safe to repeat.
  setToken(token);
  const notifications = useQuoteNotifications(token ?? '', false); // no WebSocket on AWS: poll

  async function signOut() {
    await auth.removeUser(); // forget this tab's saved tokens
    window.location.assign(cognitoLogoutUrl(settings, window.location.origin)); // end the Cognito session too
  }

  if (!token) {
    return (
      <CadWindow file={previewFile}>
        <aside className="panel">
          <header className="panel-header">
            <h1>Instant Quote</h1>
            <p className="muted small">CAD plugin simulator (a real plugin would be C#/C++ with an embedded web panel)</p>
          </header>
          <SignInCard
            loading={auth.isLoading || auth.activeNavigator !== undefined}
            // A failed silent renewal just means "sign in again": no error message for it.
            error={auth.error?.source === 'signinSilent' ? undefined : auth.error?.message}
            onSignIn={() => void auth.signinRedirect()}
            onTryAnotherAccount={() => void signOut()}
          />
          <PreviewCard onFile={setPreviewFile} />
        </aside>
      </CadWindow>
    );
  }

  const email = String(auth.user?.profile.email ?? auth.user?.profile.sub ?? 'unknown');
  const identity = <p className="small">Signed in with Google as {email}. Your files and quotes belong to your own tenant.</p>;
  return (
    <CadWindow file={file} highlight={highlight}>
      <PluginPanel
        token={token}
        identity={identity}
        account={<AccountBar email={email} onSignOut={() => void signOut()} />}
        notifications={notifications}
        onFileChosen={setFile}
        highlight={highlight}
        onHighlight={setHighlight}
      />
    </CadWindow>
  );
}
