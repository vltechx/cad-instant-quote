// What "Show in 3D" draws for each failed DFM check. No three.js here, so the plugin panel (main chunk)
// can read it without pulling in the lazily loaded viewer.

import type { WarningCode } from '../api/types';

export const HIGHLIGHT_HINT: Record<WarningCode, string> = {
  EXCEEDS_BUILD_VOLUME: 'The build volume shows as an amber box.',
  NOT_WATERTIGHT: 'The open edges show in red.',
  FLOATING_PARTS: 'The loose pieces show in amber.',
  INCONSISTENT_NORMALS: 'Flipped faces show in orange, like the inside.',
  TOO_THIN: 'The thin side is marked under the viewport.',
};
