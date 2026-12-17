// One-click sample parts, shipped with the client (public/samples/, copies of api/samples/).
// A sample is fetched and turned into a File, the same thing the file picker gives, so whoever
// receives it treats it like any picked file: the signed-out preview only shows it in 3D, the
// plugin panel uploads it for DFM and a quote.

import { useState } from 'react';

const SAMPLES = [
  { file: 'cube_10mm.stl', label: 'Cube 10 mm' },
  { file: 'open_box_10mm.stl', label: 'Open box 10 mm' },
  { file: 'bar_400x20x20mm.stl', label: 'Bar 400 × 20 × 20 mm' },
  { file: 'l_bracket_thin_wall.stl', label: 'Thin-wall bracket' },
  { file: 'l_bracket_thick_wall.stl', label: 'Thick-wall bracket' },
] as const;

async function fetchSample(name: string): Promise<File> {
  const response = await fetch(`/samples/${name}`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return new File([await response.blob()], name, { type: 'model/stl' });
}

export function SampleButtons({ onFile }: { onFile: (file: File) => void }) {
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
    <>
      <div className="sample-buttons" role="group" aria-label="Sample parts">
        {SAMPLES.map((s) => (
          <button key={s.file} type="button" onClick={() => void openSample(s.file)}>
            {s.label}
          </button>
        ))}
      </div>
      {error && (
        <p className="signin-error small" role="alert">
          {error}
        </p>
      )}
    </>
  );
}
