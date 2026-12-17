// 3D preview of the picked STL in the CAD viewport, with CAD-style tools. The file never leaves the
// browser for this: we read the same File the panel uploads. Loaded lazily (see App.tsx), so the
// ~150 KB of three.js downloads only when a part is opened.
//
// Mouse: drag to rotate, scroll to zoom, right-drag to pan. The scene itself lives in viewer/PartScene.ts;
// this component keeps the tool state (view, display, section) and draws the floating controls.

import { useEffect, useRef, useState } from 'react';
import type { Highlight } from '../viewer/highlights';
import { PartScene, type DisplayMode, type PartInfo, type Section, type ViewName } from '../viewer/PartScene';
import { DimensionsBar, NavToolbar, SectionPanel, ViewBar } from '../viewer/ViewerControls';

type ViewerState = 'loading' | 'ready' | 'error';

interface PartViewerProps {
  file: File;
  /** A failed DFM check to show in 3D, chosen in the plugin panel. */
  highlight?: Highlight | null;
}

export default function PartViewer({ file, highlight = null }: PartViewerProps) {
  const container = useRef<HTMLDivElement>(null);
  const scene = useRef<PartScene | null>(null);
  const [state, setState] = useState<ViewerState>('loading');
  const [info, setInfo] = useState<PartInfo | null>(null);
  const [view, setView] = useState<ViewName>('iso');
  const [display, setDisplay] = useState<DisplayMode>('edges');
  const [section, setSection] = useState<Section | null>(null);
  const [sectionOpen, setSectionOpen] = useState(false);

  // One scene per file. A new file starts from the iso view with no cut; the display mode is kept.
  useEffect(() => {
    const host = container.current;
    if (!host) return;
    let cancelled = false;
    const created = new PartScene(host);
    scene.current = created;
    setState('loading');
    setInfo(null);
    setView('iso');
    setSection(null);

    file
      .arrayBuffer()
      .then((buffer) => {
        if (cancelled) return;
        setInfo(created.load(buffer));
        setState('ready');
      })
      .catch(() => {
        if (!cancelled) setState('error');
      });

    return () => {
      cancelled = true;
      scene.current = null;
      created.dispose();
    };
  }, [file]);

  // Tool state → scene. Each also runs once the part has loaded (info changes), for the new scene.
  useEffect(() => scene.current?.setDisplay(display), [display, info]);
  useEffect(() => scene.current?.setSection(section), [section, info]);
  const [thinTriangles, setThinTriangles] = useState(0);
  useEffect(() => {
    scene.current?.setHighlight(highlight);
    setThinTriangles(scene.current?.thinTriangles ?? 0);
  }, [highlight, info]);

  function changeView(next: ViewName) {
    setView(next);
    scene.current?.setView(next);
  }

  return (
    <div className="part-viewer">
      {/* The canvas goes in here. The controls are siblings: an image's children count as decoration. */}
      <div
        ref={container}
        className="part-canvas"
        role="img"
        aria-label={`3D preview of ${file.name}`}
        data-state={state}
        data-triangles={info?.triangles ?? 0}
        data-view={view}
        data-display={display}
        data-section={section?.axis ?? 'off'}
        data-highlight={highlight?.code ?? 'none'}
        data-thin-triangles={thinTriangles}
        data-open-edges={info?.openEdges ?? 0}
        data-bodies={info?.bodies ?? 0}
      />
      {state === 'error' && <p className="viewer-note">Couldn't read this file for the preview.</p>}
      {info && (
        <>
          <NavToolbar onHome={() => changeView('iso')} onZoom={(factor) => scene.current?.zoom(factor)} />
          <ViewBar
            view={view}
            onView={changeView}
            display={display}
            onDisplay={setDisplay}
            sectionOpen={sectionOpen}
            sectionOn={section !== null}
            onToggleSection={() => setSectionOpen((open) => !open)}
          />
          {sectionOpen && <SectionPanel section={section} size={info.size} onChange={setSection} />}
          <DimensionsBar info={info} markThinnest={highlight?.code === 'TOO_THIN'} />
        </>
      )}
    </div>
  );
}
