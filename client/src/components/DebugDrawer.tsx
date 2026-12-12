// Collapsible "debug" drawer: who you are, the IDs in play, and every API call with its correlation ID.
// Paste a correlation ID into the API logs (or CloudWatch Logs Insights) to follow one request
// through the API, the queue and the workers.

import { useState, type ReactNode } from 'react';
import { useDebugLog } from '../api/debugLog';

interface DebugDrawerProps {
  /** Who is calling: the dev user switcher, or the signed-in Google account. */
  identity: ReactNode;
  ids: { label: string; value: string | null }[];
  notifications: string;
}

export function DebugDrawer({ identity, ids, notifications }: DebugDrawerProps) {
  const [open, setOpen] = useState(false);
  const calls = useDebugLog();

  return (
    <section className="debug">
      <button type="button" className="debug-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? '▾' : '▸'} Debug
      </button>
      {open && (
        <div className="debug-body">
          {identity}
          <dl className="rows small">
            {ids.map(({ label, value }) => (
              <div key={label} className="row">
                <dt>{label}</dt>
                <dd>
                  <code>{value ?? '–'}</code>
                </dd>
              </div>
            ))}
            <div className="row">
              <dt>Notifications</dt>
              <dd>{notifications}</dd>
            </div>
          </dl>
          <table className="calls">
            <thead>
              <tr>
                <th>Time</th>
                <th>Call</th>
                <th>Status</th>
                <th>Correlation ID</th>
              </tr>
            </thead>
            <tbody>
              {calls.map((c) => (
                <tr key={c.id}>
                  <td>{c.at}</td>
                  <td>
                    {c.method} {c.path}
                  </td>
                  <td>
                    {c.status} <span className="muted">{c.ms} ms</span>
                  </td>
                  <td>
                    <code>{c.correlationId}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
