// A pretend CAD window: toolbar, an empty 3D viewport, and our plugin docked on the right.

import { useState } from 'react';
import { useQuoteNotifications } from './api/notifications';
import { DEV_USERS, setToken } from './api/session';
import { PluginPanel } from './components/PluginPanel';

export function App() {
  const [token, setTokenState] = useState(DEV_USERS[0]!.token);
  const [fileName, setFileName] = useState<string | null>(null);
  const notifications = useQuoteNotifications(token);

  function changeToken(next: string) {
    setToken(next); // used by api/http.ts for the Authorization header
    setTokenState(next); // part of the query keys, so queries refetch as the new user
  }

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
      <PluginPanel token={token} onTokenChange={changeToken} notifications={notifications} onFileChosen={setFileName} />
    </div>
  );
}
