// Before sign-in (cognito mode): open a sample part, or your own STL, in the 3D viewport. Viewing only:
// nothing goes to the API. Your own file is read in the browser, the same way the viewer reads a file
// after sign-in.

import { SampleButtons } from './SampleButtons';

export function PreviewCard({ onFile }: { onFile: (file: File | null) => void }) {
  return (
    <section className="card preview" aria-label="Try the 3D viewer">
      <p className="card-title">Try the 3D viewer (no sign-in)</p>
      <p className="muted small">Viewing only. Sign in for DFM checks and a quote.</p>
      <SampleButtons onFile={onFile} />
      <label className="field">
        Open your own STL (stays in your browser)
        <input type="file" accept=".stl" onChange={(e) => onFile(e.target.files?.[0] ?? null)} />
      </label>
    </section>
  );
}
