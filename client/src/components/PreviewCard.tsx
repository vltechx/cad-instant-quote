// Before sign-in (cognito mode): open a sample part, or your own STL, in the 3D viewport. Viewing only:
// nothing goes to the API. The samples ship with the client (public/samples/, copies of api/samples/),
// and your own file is read in the browser, the same way the viewer reads a file after sign-in.

import { useState } from 'react';

const SAMPLES = [
  { file: 'cube_10mm.stl', label: 'Cube 10 mm' },
  { file: 'open_box_10mm.stl', label: 'Open box 10 mm' },
  { file: 'bar_400x20x20mm.stl', label: 'Bar 400 × 20 × 20 mm' },
] as const;

async function fetchSample(name: string): Promise<File> {
  const response = await fetch(`/samples/${name}`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return new File([await response.blob()], name, { type: 'model/stl' });
}

export function PreviewCard({ onFile }: { onFile: (file: File | null) => void }) {
  const [error, setError] = useState<string | null>(null);

  async function openSample(name: string) {
    setError(null);
    try {
      onFile(await fetchSample(name));
    } catch {
      setError(`Couldn't load the sample ${name}.`);
    }
  }

  return (
    <section className="card preview" aria-label="Try the 3D viewer">
      <p className="card-title">Try the 3D viewer (no sign-in)</p>
      <p className="muted small">Viewing only. Sign in for DFM checks and a quote.</p>
      <div className="sample-buttons">
        {SAMPLES.map((s) => (
          <button key={s.file} type="button" onClick={() => void openSample(s.file)}>
            {s.label}
          </button>
        ))}
      </div>
      <label className="field">
        Open your own STL (stays in your browser)
        <input type="file" accept=".stl" onChange={(e) => onFile(e.target.files?.[0] ?? null)} />
      </label>
      {error && (
        <p className="signin-error small" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
