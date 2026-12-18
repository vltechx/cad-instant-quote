// The "Get quote" side panel, as it would sit inside a CAD tool.
//
// Flow: pick file → register + upload (live steps) → wait for analysis → choose material,
// quantity → "Get quote" → 202 → wait for quote.ready (WebSocket) or poll → show price and DFM.
//
// Angular analogy: this is a smart component; the hooks from api/ are its injected services, and
// TanStack Query's useQuery is roughly an observable of the server state with caching and polling built in.

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useFileStatus, useUploadFile, type UploadStage } from '../api/files';
import { ApiError } from '../api/http';
import { useCreateQuote, useQuote } from '../api/quotes';
import { MATERIALS, MAX_QUANTITY, MIN_QUANTITY, tooLargeMessage, type Material } from '../api/types';
import { autoHighlight, type Highlight } from '../viewer/highlights';
import { DebugDrawer } from './DebugDrawer';
import { SampleButtons } from './SampleButtons';
import { DfmChecks, ErrorMessage, MeasurementsPanel, QuoteResult } from './ResultPanels';
import { StatusSteps, type Progress } from './StatusSteps';

interface PluginPanelProps {
  /** Part of the query keys, so queries refetch when the user changes. */
  token: string;
  /** Shown in the debug drawer: the dev user switcher, or the signed-in account. */
  identity: ReactNode;
  /** cognito mode: "Signed in as … / Sign out", at the top of the panel. */
  account?: ReactNode;
  notifications: string;
  /** The picked file itself, so the CAD window can show it in 3D. */
  onFileChosen: (file: File | null) => void;
  /** The failed DFM check shown in the 3D viewport (the worst one on its own, or "Show in 3D"), owned by the CAD window. */
  highlight: Highlight | null;
  onHighlight: (highlight: Highlight | null) => void;
}

/** The panel's title, signed in or out. Says up front that every price here is fake. */
export function PanelHeader() {
  return (
    <header className="panel-header">
      <div className="panel-title">
        <h1>Instant Quote</h1>
        <span className="chip chip-warn" title="Invented rates for a learning project. Not a real price or offer.">
          Demo · fake prices
        </span>
      </div>
      <p className="muted small">CAD plugin simulator (a real plugin would be C#/C++ with an embedded web panel)</p>
    </header>
  );
}

const messagesOf = (error: Error) => (error instanceof ApiError ? error.messages : [error.message]);

export function PluginPanel({ token, identity, account, notifications, onFileChosen, highlight, onHighlight }: PluginPanelProps) {
  const [stage, setStage] = useState<{ stage: UploadStage; percent?: number }>({ stage: 'registering' });
  const [fileId, setFileId] = useState<string | null>(null);
  const [material, setMaterial] = useState<Material>('PA12');
  const [quantity, setQuantity] = useState('1');
  const [quoteId, setQuoteId] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState<string | null>(null);
  const [tooLarge, setTooLarge] = useState<string | null>(null);

  const fileInput = useRef<HTMLInputElement>(null);
  /** The file whose worst DFM problem was already shown on its own: once per file, so "Hide in 3D" sticks. */
  const autoShownFor = useRef<string | null>(null);

  const upload = useUploadFile();
  const file = useFileStatus(fileId, token);
  const createQuote = useCreateQuote();
  const quote = useQuote(quoteId, token);

  const analysis = file.data?.status === 'analyzed' ? file.data.analysis : null;
  const blocked = analysis?.warnings.some((w) => w.severity === 'error') ?? false;
  const qty = Number(quantity);
  const qtyValid = Number.isInteger(qty) && qty >= MIN_QUANTITY && qty <= MAX_QUANTITY;
  const process = MATERIALS.find((m) => m.value === material)!.process;

  // When the analysis arrives, show its worst failed check on the part without waiting for a click.
  // Only the colours change, not the view, so the camera doesn't jump while someone turns the part. The
  // exception is the build volume: the viewer steps back to the iso view so the whole box fits.
  useEffect(() => {
    if (!analysis || !fileId || autoShownFor.current === fileId) return;
    autoShownFor.current = fileId;
    onHighlight(autoHighlight(analysis));
  }, [analysis, fileId, onHighlight]);

  function pickFile(picked: File | null) {
    setFileId(null);
    setQuoteId(null);
    upload.reset();
    createQuote.reset();
    onHighlight(null);
    onFileChosen(picked); // the 3D preview opens even a big file: it stays in the browser
    const sizeProblem = picked && tooLargeMessage(picked.size);
    setTooLarge(sizeProblem || null);
    if (!picked || sizeProblem) return;
    upload.mutate(
      { file: picked, onStage: (s, percent) => setStage({ stage: s, percent }) },
      { onSuccess: (id) => setFileId(id) },
    );
  }

  /** A sample goes through the same upload → DFM → quote flow as a picked file. */
  function pickSample(sample: File) {
    if (fileInput.current) fileInput.current.value = ''; // the picker no longer names the part in use
    pickFile(sample);
  }

  function getQuote() {
    if (!fileId) return;
    const key = crypto.randomUUID(); // one per click; retries of this click reuse it
    setIdempotencyKey(key);
    createQuote.mutate(
      { request: { file_ids: [fileId], material, process, quantity: qty }, idempotencyKey: key },
      { onSuccess: (created) => setQuoteId(created.quote_id) },
    );
  }

  const progress: Progress | null = upload.isPending
    ? { kind: 'upload', ...stage }
    : upload.isError
      ? { kind: 'error', stage: stage.stage }
      : file.data
        ? { kind: 'file', status: file.data.status }
        : null;

  return (
    <aside className="panel">
      <PanelHeader />
      {account}

      <label className="field">
        Part file (.stl, or .step/.stp with STEP support)
        <input ref={fileInput} type="file" accept=".stl,.step,.stp" onChange={(e) => pickFile(e.target.files?.[0] ?? null)} />
      </label>
      <div className="samples">
        <span className="muted small">Or try a sample part:</span>
        <SampleButtons onFile={pickSample} />
      </div>

      {progress && <StatusSteps progress={progress} />}
      {tooLarge && <ErrorMessage title="File too large to upload." messages={[tooLarge]} />}
      {upload.error && <ErrorMessage title="Could not upload the file." messages={messagesOf(upload.error)} />}
      {file.error && <ErrorMessage title="Could not read the file status." messages={messagesOf(file.error)} />}
      {file.data?.status === 'failed' && <ErrorMessage title="The file could not be analyzed." messages={[file.data.error ?? '']} />}

      {analysis && (
        <>
          <DfmChecks
            analysis={analysis}
            highlight={highlight?.code ?? null}
            onHighlight={(code) => onHighlight(code && { code, wallThickness: analysis.wall_thickness })}
          />
          <MeasurementsPanel analysis={analysis} />

          <div className="quote-form">
            <label className="field">
              Material
              <select value={material} onChange={(e) => setMaterial(e.target.value as Material)}>
                {MATERIALS.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label} ({m.process})
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              Quantity
              <input
                type="number"
                min={MIN_QUANTITY}
                max={MAX_QUANTITY}
                step={1}
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
              />
            </label>
          </div>
          <button type="button" className="primary" disabled={blocked || !qtyValid || createQuote.isPending} onClick={getQuote}>
            {createQuote.isPending ? 'Requesting…' : 'Get quote'}
          </button>
          {blocked ? (
            <p className="muted small">The part has DFM errors, so it can't be quoted.</p>
          ) : (
            <p className="muted small">Quotes here are fake: invented rates for a demo, not a real price or offer.</p>
          )}
        </>
      )}

      {createQuote.error && <ErrorMessage title="Could not request a quote." messages={messagesOf(createQuote.error)} />}
      {quote.error && <ErrorMessage title="Could not read the quote." messages={messagesOf(quote.error)} />}
      {quote.data && <QuoteResult quote={quote.data} />}

      <DebugDrawer
        identity={identity}
        notifications={notifications}
        ids={[
          { label: 'File ID', value: fileId },
          { label: 'Quote ID', value: quoteId },
          { label: 'Idempotency-Key', value: idempotencyKey },
          { label: 'SHA-256', value: file.data?.sha256?.slice(0, 16) ?? null },
        ]}
      />
    </aside>
  );
}
