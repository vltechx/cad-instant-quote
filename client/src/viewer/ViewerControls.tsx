// The floating controls of the CAD viewport: navigation on the left, views / display / section at the
// top right, and the part's dimensions along the bottom. Presentational only: PartViewer owns the state.

import type { Size3 } from './geometry';
import { HomeIcon, MinusIcon, PlusIcon, SectionIcon } from './icons';
import type { Axis, DisplayMode, PartInfo, Section, ViewName } from './PartScene';

const VIEWS: { value: ViewName; label: string }[] = [
  { value: 'iso', label: 'Iso' },
  { value: 'front', label: 'Front' },
  { value: 'top', label: 'Top' },
  { value: 'right', label: 'Right' },
];
const DISPLAYS: { value: DisplayMode; label: string }[] = [
  { value: 'edges', label: 'Shaded + edges' },
  { value: 'shaded', label: 'Shaded' },
  { value: 'wireframe', label: 'Wireframe' },
  { value: 'xray', label: 'X-ray' },
];
const AXES: Axis[] = ['x', 'y', 'z'];
const MM_PER_INCH = 25.4;

const fixed = (n: number, digits: number) =>
  n.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });

export function NavToolbar({ onHome, onZoom }: { onHome: () => void; onZoom: (factor: number) => void }) {
  return (
    <div className="vtool vtool-nav" role="toolbar" aria-label="Navigate">
      <button type="button" onClick={onHome} title="Home: fit the part, iso view" aria-label="Home">
        <HomeIcon />
      </button>
      <button type="button" onClick={() => onZoom(0.7)} title="Zoom in" aria-label="Zoom in">
        <PlusIcon />
      </button>
      <button type="button" onClick={() => onZoom(1 / 0.7)} title="Zoom out" aria-label="Zoom out">
        <MinusIcon />
      </button>
    </div>
  );
}

interface ViewBarProps {
  view: ViewName;
  onView: (view: ViewName) => void;
  display: DisplayMode;
  onDisplay: (mode: DisplayMode) => void;
  sectionOpen: boolean;
  sectionOn: boolean;
  onToggleSection: () => void;
}

export function ViewBar({ view, onView, display, onDisplay, sectionOpen, sectionOn, onToggleSection }: ViewBarProps) {
  return (
    <div className="vtool vtool-views" role="toolbar" aria-label="View">
      {VIEWS.map((v) => (
        <button key={v.value} type="button" aria-pressed={view === v.value} onClick={() => onView(v.value)}>
          {v.label}
        </button>
      ))}
      <span className="vtool-sep" aria-hidden="true" />
      <select aria-label="Display mode" value={display} onChange={(e) => onDisplay(e.target.value as DisplayMode)}>
        {DISPLAYS.map((d) => (
          <option key={d.value} value={d.value}>
            {d.label}
          </option>
        ))}
      </select>
      <span className="vtool-sep" aria-hidden="true" />
      <button
        type="button"
        className={sectionOn ? 'is-on' : undefined}
        aria-expanded={sectionOpen}
        aria-label="Section"
        title="Section: cut the part to see inside"
        onClick={onToggleSection}
      >
        <SectionIcon /> <span>Section</span>
      </button>
    </div>
  );
}

/** Where the cut is, in the part's own coordinates (centred on X/Y, standing on Z = 0). */
function cutCoordinate(section: Section, size: Size3): number {
  const i = AXES.indexOf(section.axis);
  const length = size[i]!;
  return section.axis === 'z' ? section.position * length : (section.position - 0.5) * length;
}

export function SectionPanel({ section, size, onChange }: { section: Section | null; size: Size3; onChange: (s: Section | null) => void }) {
  return (
    <div className="vtool-pop" role="group" aria-label="Section plane">
      <div className="vtool-pop-row">
        <span className="vtool-pop-label">Cut across</span>
        <div className="segmented">
          <button type="button" aria-pressed={!section} onClick={() => onChange(null)}>
            Off
          </button>
          {AXES.map((axis) => (
            <button
              key={axis}
              type="button"
              aria-pressed={section?.axis === axis}
              onClick={() => onChange({ axis, position: section?.position ?? 0.5, flipped: section?.flipped ?? false })}
            >
              {axis.toUpperCase()}
            </button>
          ))}
        </div>
      </div>
      <label className="vtool-pop-row">
        <span className="vtool-pop-label">Position</span>
        <input
          type="range"
          min={0}
          max={1}
          step={0.005}
          disabled={!section}
          value={section?.position ?? 0.5}
          onChange={(e) => section && onChange({ ...section, position: Number(e.target.value) })}
        />
      </label>
      <div className="vtool-pop-row">
        <span className="muted small">{section ? `${section.axis} = ${fixed(cutCoordinate(section, size), 2)} mm` : 'Pick an axis to cut.'}</span>
        <button
          type="button"
          className="chip-button"
          disabled={!section}
          aria-pressed={section?.flipped ?? false}
          onClick={() => section && onChange({ ...section, flipped: !section.flipped })}
        >
          Flip side
        </button>
      </div>
    </div>
  );
}

function Dimension({ label, mm, marked }: { label: string; mm: number; marked: boolean }) {
  return (
    <div className={marked ? 'dim is-marked' : 'dim'}>
      <dt>
        {label}
        {marked && <span className="dim-flag"> · thinnest</span>}
      </dt>
      <dd>
        {fixed(mm, 2)} mm <span className="muted">({fixed(mm / MM_PER_INCH, 3)} in)</span>
      </dd>
    </div>
  );
}

/** Size and volume, measured in the browser from the triangles. `markThinnest` flags the smallest side. */
export function DimensionsBar({ info, markThinnest }: { info: PartInfo; markThinnest: boolean }) {
  const [x, y, z] = info.size;
  const thinnest = info.size.indexOf(Math.min(x, y, z));
  return (
    <dl className="dims" aria-label="Dimensions">
      <Dimension label="Length (X)" mm={x} marked={markThinnest && thinnest === 0} />
      <Dimension label="Width (Y)" mm={y} marked={markThinnest && thinnest === 1} />
      <Dimension label="Height (Z)" mm={z} marked={markThinnest && thinnest === 2} />
      <div className="dim">
        <dt>Volume</dt>
        {info.openEdges > 0 ? (
          <dd className="dim-warn" title="The mesh has holes, so it does not enclose a volume.">
            Open mesh: not a closed volume
          </dd>
        ) : !info.consistentWinding ? (
          <dd className="dim-warn" title="Flipped triangles subtract volume instead of adding it.">
            Flipped faces: volume unreliable
          </dd>
        ) : (
          <dd>
            {fixed(info.volumeMm3, 2)} mm³ <span className="muted">({fixed(info.volumeMm3 / MM_PER_INCH ** 3, 3)} in³)</span>
          </dd>
        )}
      </div>
    </dl>
  );
}
