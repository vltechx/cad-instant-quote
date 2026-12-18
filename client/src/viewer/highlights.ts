// What "Show in 3D" draws for each failed DFM check, and which one is shown without a click. No three.js here, so the plugin panel (main chunk)
// can read it without pulling in the lazily loaded viewer.

import type { Analysis, WallThickness, WarningCode } from '../api/types';

/** A failed check to show in the viewport, with the data its picture needs. */
export interface Highlight {
  code: WarningCode;
  /** THIN_WALLS: the thickness map from the analysis. */
  wallThickness?: WallThickness | null;
}

export const HIGHLIGHT_HINT: Record<WarningCode, string> = {
  EXCEEDS_BUILD_VOLUME: 'The build volume shows as an amber box.',
  NOT_WATERTIGHT: 'The open edges show in red.',
  FLOATING_PARTS: 'The loose pieces show in amber.',
  INCONSISTENT_NORMALS: 'Flipped faces show in orange, like the inside.',
  THIN_WALLS: 'Walls under 1 mm show in red.',
  TOO_THIN: 'The thin side is marked under the viewport.',
};

/** The hint, plus what the viewer can't show or can't vouch for. */
export function highlightHint(code: WarningCode, walls?: WallThickness | null): string {
  const hint = HIGHLIGHT_HINT[code];
  if (code !== 'THIN_WALLS' || !walls) return hint;
  const notes = [`Walls under ${walls.threshold_mm} mm show in red.`];
  if (!walls.values) notes.push('The map was not kept: the mesh has too many triangles.');
  if (!walls.reliable) notes.push('Some faces point inward, so this map is unreliable.');
  if (walls.sampled) notes.push('Only a sample of the triangles was measured.');
  return notes.join(' ');
}

/**
 * The failed check to show in 3D as soon as the analysis arrives, without a click: the most serious one
 * (errors before warnings, then in checklist order). Only one at a time: open edges and thin walls are
 * both red, so showing several would be confusing. Null if every check passed.
 * A thickness map that is unreliable (some faces point inward) or wasn't kept stays on demand: we don't
 * paint red on our own that we can't vouch for.
 */
export function autoHighlight(analysis: Analysis): Highlight | null {
  const walls = analysis.wall_thickness;
  const failed = analysis.checks?.length
    ? analysis.checks.filter((c) => c.status !== 'passed').map((c) => ({ code: c.code, error: c.status === 'error' }))
    : analysis.warnings.map((w) => ({ code: w.code, error: w.severity === 'error' })); // dfm-v1: no checks list
  const showable = failed.filter((f) => f.code !== 'THIN_WALLS' || (walls?.reliable && walls.values));
  const pick = showable.find((f) => f.error) ?? showable[0];
  return pick ? { code: pick.code, wallThickness: walls } : null;
}

/** Decode a thickness map: one byte per triangle (see WallThickness.values). */
export function decodeThickness(values: string): Uint8Array {
  return Uint8Array.from(atob(values), (c) => c.charCodeAt(0));
}
