// 3D preview of the picked STL, drawn in the browser with three.js. The file never leaves the
// browser for this: we read the same File the panel uploads. Loaded lazily (see App.tsx), so the
// ~150 KB of three.js downloads only when a part is opened.
//
// CAD conventions: millimetres, Z up, the part standing on the XY plane. Drag to rotate, scroll to
// zoom, right-drag to pan.

import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';

type ViewerState = 'loading' | 'ready' | 'error';

/** Grid that fits the part, with a round cell size (1, 10, 100 mm, ...). */
function gridFor(span: number): THREE.GridHelper {
  const step = 10 ** Math.floor(Math.log10(Math.max(span / 4, 1)));
  const size = Math.ceil(span / step) * step;
  const grid = new THREE.GridHelper(size, size / step, 0x5b6575, 0x3a414d);
  grid.rotation.x = Math.PI / 2; // GridHelper lies in XZ; CAD's floor is XY
  return grid;
}

/** X/Y/Z axes just outside the part's front-left corner: at the origin they'd be hidden inside it. */
function axesBeside(size: THREE.Vector3, span: number): THREE.AxesHelper {
  const axes = new THREE.AxesHelper(span * 0.3);
  axes.setColors(new THREE.Color(0xe5534b), new THREE.Color(0x57ab5a), new THREE.Color(0x539bf5)); // X, Y, Z
  const gap = span * 0.1;
  axes.position.set(-size.x / 2 - gap, -size.y / 2 - gap, 0);
  return axes;
}

/** Part centred on X/Y, standing on Z = 0. Returns its size. */
function placeOnFloor(geometry: THREE.BufferGeometry): THREE.Vector3 {
  geometry.computeBoundingBox();
  const box = geometry.boundingBox!;
  const center = box.getCenter(new THREE.Vector3());
  geometry.translate(-center.x, -center.y, -box.min.z);
  return box.getSize(new THREE.Vector3());
}

export default function PartViewer({ file }: { file: File }) {
  const container = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<ViewerState>('loading');
  const [triangles, setTriangles] = useState(0);

  useEffect(() => {
    const host = container.current;
    if (!host) return;
    let cancelled = false;
    setState('loading');

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); // transparent: the viewport's colour shows
    renderer.setPixelRatio(window.devicePixelRatio);
    host.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 1000);
    camera.up.set(0, 0, 1); // Z up, like CAD
    scene.add(new THREE.AmbientLight(0xffffff, 1.2));
    const light = new THREE.DirectionalLight(0xffffff, 2.2);
    light.position.set(1, -1, 2);
    camera.add(light); // the light follows the camera, so the side you look at is lit
    scene.add(camera);

    const controls = new OrbitControls(camera, renderer.domElement);
    const render = () => renderer.render(scene, camera);
    controls.addEventListener('change', render); // draw only when something moves: no busy loop

    const resize = () => {
      const { clientWidth: w, clientHeight: h } = host;
      if (!w || !h) return;
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      render();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(host);

    const outside = new THREE.MeshStandardMaterial({ color: 0x9fb6d4, metalness: 0.1, roughness: 0.55 });
    // Inside faces are only visible through a hole, so an open (not watertight) part shows orange there.
    const inside = new THREE.MeshStandardMaterial({ color: 0xd9894a, roughness: 0.8, side: THREE.BackSide });
    const edgeLines = new THREE.LineBasicMaterial({ color: 0x1b2027 });
    let geometry: THREE.BufferGeometry | null = null;
    let edges: THREE.EdgesGeometry | null = null;

    file
      .arrayBuffer()
      .then((buffer) => {
        if (cancelled) return;
        geometry = new STLLoader().parse(buffer);
        const size = placeOnFloor(geometry);
        const span = Math.max(size.x, size.y, size.z, 1);

        edges = new THREE.EdgesGeometry(geometry, 30); // outline where faces meet at more than 30°
        scene.add(new THREE.Mesh(geometry, outside), new THREE.Mesh(geometry, inside));
        scene.add(new THREE.LineSegments(edges, edgeLines));
        scene.add(gridFor(Math.max(size.x, size.y, span / 2) * 2), axesBeside(size, span));

        // Fit the camera: look at the part's middle from the front-right, a little above.
        const target = new THREE.Vector3(0, 0, size.z / 2);
        const radius = size.length() / 2;
        const distance = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2)) * 1.15;
        camera.position.copy(target).add(new THREE.Vector3(1, -1.4, 0.9).normalize().multiplyScalar(distance));
        camera.near = distance / 100;
        camera.far = distance * 100;
        camera.updateProjectionMatrix();
        controls.target.copy(target);
        controls.update();

        setTriangles(geometry.getAttribute('position').count / 3);
        setState('ready');
        resize();
      })
      .catch(() => {
        if (!cancelled) setState('error');
      });

    return () => {
      cancelled = true;
      observer.disconnect();
      controls.dispose();
      geometry?.dispose();
      edges?.dispose();
      for (const material of [outside, inside, edgeLines]) material.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [file]);

  return (
    <div
      ref={container}
      className="part-viewer"
      role="img"
      aria-label={`3D preview of ${file.name}`}
      data-state={state}
      data-triangles={triangles}
    >
      {state === 'error' && <p className="viewer-note">Couldn't read this file for the preview.</p>}
    </div>
  );
}
