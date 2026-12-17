// What "Show in 3D" draws for each failed DFM check. No three.js here, so the plugin panel (main chunk)
// can read it without pulling in the lazily loaded viewer.

import type { WallThickness, WarningCode } from '../api/types';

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

/** Decode a thickness map: one byte per triangle (see WallThickness.values). */
export function decodeThickness(values: string): Uint8Array {
  return Uint8Array.from(atob(values), (c) => c.charCodeAt(0));
}
