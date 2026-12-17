// Measurements, DFM checklist and quote panels, adapted from the console's PartAnalyzerPage.tsx.

import { useState, type ReactNode } from 'react';
import type { Analysis, CheckStatus, DfmCheck, DfmWarning, QuoteResponse, Severity, WarningCode } from '../api/types';
import { highlightHint } from '../viewer/highlights';

type Tone = 'neutral' | 'ok' | 'warn' | 'bad';
const SEVERITY_TONE = { error: 'bad', warning: 'warn' } as const satisfies Record<Severity, Tone>;

const number = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: 2 });
export const usd = (n: number) => n.toLocaleString(undefined, { style: 'currency', currency: 'USD' });
const days = (n: number) => `${n} ${n === 1 ? 'day' : 'days'}`;

export function Chip({ children, tone = 'neutral' }: { children: ReactNode; tone?: Tone }) {
  return <span className={`chip chip-${tone}`}>{children}</span>;
}

export function MeasurementsPanel({ analysis }: { analysis: Analysis }) {
  const [x, y, z] = analysis.bounding_box.size;
  return (
    <section className="card">
      <h3 className="card-title">Measurements</h3>
      <dl className="rows">
        <dt>Size</dt>
        <dd>
          {number(x)} × {number(y)} × {number(z)} mm
        </dd>
        <dt>Volume</dt>
        <dd>
          {number(analysis.volume_mm3)} mm³ <span className="muted">({number(analysis.volume_mm3 / 1000)} cm³)</span>
        </dd>
        <dt>Surface area</dt>
        <dd>{number(analysis.surface_area_mm2)} mm²</dd>
        <dt>Watertight</dt>
        <dd>
          <Chip tone={analysis.watertight ? 'ok' : 'warn'}>{analysis.watertight ? 'Yes' : 'No'}</Chip>
        </dd>
        {analysis.hole_count != null && (
          <>
            <dt>Holes</dt>
            <dd>{analysis.hole_count}</dd>
          </>
        )}
        <dt>Triangles</dt>
        <dd>{number(analysis.triangle_count)}</dd>
      </dl>
    </section>
  );
}

const STATUS_ICON = { passed: '✓', warning: '!', error: '✕' } as const satisfies Record<CheckStatus, string>;
const STATUS_LABEL = { passed: 'Passed', warning: 'Warning', error: 'Error' } as const satisfies Record<CheckStatus, string>;

function StatusIcon({ status }: { status: CheckStatus }) {
  return (
    <span className={`status-icon status-${status}`} role="img" aria-label={STATUS_LABEL[status]}>
      {STATUS_ICON[status]}
    </span>
  );
}

const worst = (checks: DfmCheck[]): CheckStatus =>
  checks.some((c) => c.status === 'error') ? 'error' : checks.some((c) => c.status === 'warning') ? 'warning' : 'passed';

interface CheckRowProps {
  check: DfmCheck;
  message: string | undefined;
  hint: string;
  shown: boolean;
  onShow: (code: WarningCode | null) => void;
}

function CheckRow({ check, message, hint, shown, onShow }: CheckRowProps) {
  const failed = check.status !== 'passed';
  return (
    <li className={`check check-${check.status}`}>
      <div className="check-line">
        <StatusIcon status={check.status} />
        <span className="check-title">{check.title}</span>
      </div>
      {!failed && check.note && <p className="check-note muted small">{check.note}</p>}
      {failed && (
        <div className="check-detail">
          {message && <p>{message}</p>}
          <button type="button" className="chip-button" aria-pressed={shown} onClick={() => onShow(shown ? null : check.code)}>
            {shown ? 'Hide in 3D' : 'Show in 3D'}
          </button>
          {shown && <p className="muted small">{hint}</p>}
        </div>
      )}
    </li>
  );
}

interface DfmChecksProps {
  analysis: Analysis;
  /** The failed check shown in the 3D viewport, if any. */
  highlight: WarningCode | null;
  onHighlight: (code: WarningCode | null) => void;
}

/** Every DFM check that ran, passed or not (dfm-v2 on). Falls back to the warnings list for dfm-v1 results. */
export function DfmChecks({ analysis, highlight, onHighlight }: DfmChecksProps) {
  const [open, setOpen] = useState(true);
  const checks = analysis.checks ?? [];
  if (checks.length === 0) return <DfmChecklist warnings={analysis.warnings} />;

  const passed = checks.filter((c) => c.status === 'passed').length;
  const messages = new Map(analysis.warnings.map((w) => [w.code, w.message]));
  return (
    <section className="card dfm" aria-label="DFM checks">
      <button type="button" className="dfm-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <StatusIcon status={worst(checks)} />
        <span className="card-title">DFM checks</span>
        <span className="dfm-count">
          {passed}/{checks.length} passed
        </span>
        <span className="dfm-chevron" aria-hidden="true">
          {open ? '▴' : '▾'}
        </span>
      </button>
      {open && (
        <ul className="checks">
          {checks.map((c) => (
            <CheckRow
              key={c.code}
              check={c}
              message={messages.get(c.code)}
              hint={highlightHint(c.code, analysis.wall_thickness)}
              shown={highlight === c.code}
              onShow={onHighlight}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

export function DfmChecklist({ warnings }: { warnings: DfmWarning[] }) {
  return (
    <section className="card">
      <h3 className="card-title">DFM checklist</h3>
      {warnings.length === 0 ? (
        <p className="ok">
          <span aria-hidden="true">✓</span> No problems found. The part fits the build volume and is watertight.
        </p>
      ) : (
        <ul className="warnings">
          {warnings.map((w) => (
            <li key={w.code}>
              <Chip tone={SEVERITY_TONE[w.severity]}>{w.severity === 'error' ? 'Error' : 'Warning'}</Chip>
              <p>{w.message}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function QuoteResult({ quote }: { quote: QuoteResponse }) {
  if (quote.status === 'processing') {
    return (
      <section className="card">
        <h3 className="card-title">Quote</h3>
        <p className="muted">
          <span className="spinner" aria-hidden="true" /> Pricing…
        </p>
      </section>
    );
  }
  if (quote.status === 'failed' || quote.total_usd === null) {
    return (
      <section className="card">
        <h3 className="card-title">Quote</h3>
        <p className="total">No quote</p>
        <p className="muted">{quote.error ?? 'Fix the errors in the DFM checklist to get a quote.'}</p>
      </section>
    );
  }
  const line = quote.lines[0];
  return (
    <section className="card">
      <div className="quote-header">
        <h3 className="card-title">Quote</h3>
        <span className="chips">
          {quote.status === 'expired' && <Chip tone="bad">Expired</Chip>}
          <Chip tone="warn">Fake quote</Chip>
        </span>
      </div>
      <p className="total">{usd(quote.total_usd)}</p>
      <p className="muted">
        {quote.quantity} × {line?.quote.material_name ?? quote.material}
      </p>
      <dl className="rows">
        <dt>Unit price</dt>
        <dd>{usd(quote.unit_price_usd ?? 0)}</dd>
        <dt>Setup fee</dt>
        <dd>{usd(quote.lines.reduce((sum, l) => sum + l.quote.setup_fee_usd, 0))}</dd>
        <dt>Lead time</dt>
        <dd>{quote.lead_time_days !== null && days(quote.lead_time_days)}</dd>
        <dt>Valid until</dt>
        <dd>{quote.valid_until && new Date(quote.valid_until).toLocaleDateString()}</dd>
        <dt>DFM version</dt>
        <dd>
          <code>{quote.dfm_version}</code>
        </dd>
      </dl>
      {quote.warnings.length > 0 && (
        <p className="muted small">
          Quoted with {quote.warnings.length} DFM {quote.warnings.length === 1 ? 'warning' : 'warnings'}.
        </p>
      )}
      <p className="disclaimer">{quote.disclaimer}</p>
    </section>
  );
}

export function ErrorMessage({ title, messages }: { title: string; messages: string[] }) {
  return (
    <div className="error" role="alert">
      <strong>{title}</strong>
      {messages.length === 1 ? (
        <p>{messages[0]}</p>
      ) : (
        <ul>
          {messages.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
