// The 3D scene behind the CAD viewport: renderer, camera, mouse controls, the part, and the tools
// (views, display modes, a section plane, DFM highlights). Plain TypeScript, no React: PartViewer.tsx
// creates one per file and calls its methods. Angular analogy: a service owning a canvas.
//
// It draws only when something changes (mouse, a tool, a camera move), never in a busy loop.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import type { WallThickness } from '../api/types';
import { axesBeside, buildVolumeFor, gridFor, placeOnFloor, topology, type Size3, type Topology } from './geometry';
import { decodeThickness, type Highlight } from './highlights';

export type ViewName = 'iso' | 'front' | 'top' | 'right';
export type DisplayMode = 'edges' | 'shaded' | 'wireframe' | 'xray';
export type Axis = 'x' | 'y' | 'z';
/** A cut through the part: across `axis`, at `position` (0 = one end of the part, 1 = the other). */
export interface Section {
  axis: Axis;
  position: number;
  flipped: boolean;
}

export interface PartInfo {
  size: Size3;
  triangles: number;
  volumeMm3: number;
  openEdges: number;
  bodies: number;
  /** False if some triangles are flipped; the volume is then not reliable either. */
  consistentWinding: boolean;
}

// Where the camera looks from. CAD's front view looks along +Y; top looks down -Z (a hair of -Y keeps
// "up" defined, since the camera's up is +Z).
const VIEW_FROM: Record<ViewName, THREE.Vector3> = {
  iso: new THREE.Vector3(1, -1.4, 0.9).normalize(),
  front: new THREE.Vector3(0, -1, 0),
  top: new THREE.Vector3(0, -1e-4, 1).normalize(),
  right: new THREE.Vector3(1, 0, 0),
};
const AXIS: Record<Axis, number> = { x: 0, y: 1, z: 2 };
const COLOR = {
  part: 0x9fb6d4,
  inside: 0xd9894a, // inside faces: seen through holes, through a section cut, or where a face is flipped
  edges: 0x1b2027,
  openEdge: 0xff5c5c,
  loose: 0xe0a43a,
  thinWall: 0xff3b3b,
  buildVolume: 0xe0a43a,
  section: 0x3d8bfd,
};
const CAMERA_MOVE_MS = 300;

/** Free an object's GPU memory (geometry and material). Safe to call twice on shared ones. */
function disposeObject(object: THREE.Object3D): void {
  if ('geometry' in object && object.geometry instanceof THREE.BufferGeometry) object.geometry.dispose();
  if ('material' in object && object.material instanceof THREE.Material) object.material.dispose();
}

interface LoadedPart {
  geometry: THREE.BufferGeometry;
  edges: THREE.LineSegments;
  box: THREE.Box3;
  topology: Topology;
}

export class PartScene {
  private readonly host: HTMLElement;
  private readonly renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); // transparent: the viewport's colour shows
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(40, 1, 0.1, 1000);
  private readonly controls: OrbitControls;
  private readonly observer: ResizeObserver;
  private readonly cut = new THREE.Plane();
  private readonly outside = new THREE.MeshStandardMaterial({ color: COLOR.part, metalness: 0.1, roughness: 0.55 });
  private readonly inside = new THREE.MeshStandardMaterial({ color: COLOR.inside, roughness: 0.8, side: THREE.BackSide });
  private readonly edgeLines = new THREE.LineBasicMaterial({ color: COLOR.edges });
  private readonly fatLines: LineMaterial[] = []; // need the canvas size to draw lines thicker than 1 px
  private part: LoadedPart | null = null;
  private highlight: THREE.Object3D | null = null;
  private sectionOutline: THREE.LineLoop | null = null;
  private frame = 0;

  constructor(host: HTMLElement) {
    this.host = host;
    this.renderer.setPixelRatio(window.devicePixelRatio);
    this.renderer.localClippingEnabled = true; // section planes clip per material
    host.appendChild(this.renderer.domElement);

    this.camera.up.set(0, 0, 1); // Z up, like CAD
    this.scene.add(new THREE.AmbientLight(0xffffff, 1.2));
    const light = new THREE.DirectionalLight(0xffffff, 2.2);
    light.position.set(1, -1, 2);
    this.camera.add(light); // the light follows the camera, so the side you look at is lit
    this.scene.add(this.camera);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.addEventListener('change', this.render);
    this.controls.addEventListener('start', this.stopCameraMove); // grabbing the part stops a view change
    this.observer = new ResizeObserver(this.resize);
    this.observer.observe(host);
  }

  /** Parse an STL and show it from the iso view. */
  load(buffer: ArrayBuffer): PartInfo {
    const geometry = new STLLoader().parse(buffer);
    const size = placeOnFloor(geometry);
    const span = Math.max(...size, 1);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 30), this.edgeLines); // where faces meet at > 30°
    this.scene.add(new THREE.Mesh(geometry, this.outside), new THREE.Mesh(geometry, this.inside), edges);
    this.scene.add(gridFor(Math.max(size[0], size[1], span / 2) * 2), axesBeside(size, span));
    this.part = { geometry, edges, box: geometry.boundingBox!.clone(), topology: topology(geometry) };
    this.setView('iso', false);
    this.resize();
    const { topology: t } = this.part;
    return { size, triangles: geometry.getAttribute('position').count / 3, volumeMm3: t.volumeMm3, openEdges: t.openEdges.length / 6, bodies: t.bodyCount, consistentWinding: t.consistentWinding };
  }

  /** Look at the whole part (and the build volume, when it is shown) from one of the standard views. */
  setView(view: ViewName, animate = true): void {
    const box = this.visibleBox();
    const target = box.getCenter(new THREE.Vector3());
    const radius = box.getSize(new THREE.Vector3()).length() / 2;
    const distance = (radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2))) * 1.4; // room for the toolbars
    this.camera.near = distance / 1000;
    this.camera.far = distance * 100;
    this.camera.updateProjectionMatrix();
    this.moveCamera(target.clone().addScaledVector(VIEW_FROM[view], distance), target, animate);
  }

  /** factor < 1 moves closer, > 1 moves away, towards the point the camera orbits. */
  zoom(factor: number): void {
    const { target } = this.controls;
    const position = target.clone().add(this.camera.position.clone().sub(target).multiplyScalar(factor));
    this.moveCamera(position, target.clone(), true);
  }

  setDisplay(mode: DisplayMode): void {
    const xray = mode === 'xray';
    this.outside.wireframe = mode === 'wireframe';
    this.outside.transparent = xray;
    this.outside.opacity = xray ? 0.28 : 1;
    this.outside.depthWrite = !xray;
    this.outside.needsUpdate = true;
    this.inside.visible = mode === 'edges' || mode === 'shaded';
    if (this.part) this.part.edges.visible = mode === 'edges' || xray;
    this.render();
  }

  setSection(section: Section | null): void {
    const clipping = section ? [this.cut] : [];
    for (const material of [this.outside, this.inside, this.edgeLines]) material.clippingPlanes = clipping;
    this.removeSectionOutline();
    if (section && this.part) {
      const { box } = this.part;
      const i = AXIS[section.axis];
      const at = THREE.MathUtils.lerp(box.min.getComponent(i), box.max.getComponent(i), section.position);
      // A plane keeps the side its normal points to: by default the part below the cut stays.
      const normal = new THREE.Vector3().setComponent(i, section.flipped ? 1 : -1);
      this.cut.set(normal, section.flipped ? -at : at);
      this.sectionOutline = this.outlineAt(i, at);
      this.scene.add(this.sectionOutline);
    }
    this.render();
  }

  /** Triangles painted red by the last THIN_WALLS highlight (0 otherwise). */
  thinTriangles = 0;

  /** Show where a DFM check failed. Returns false if this check has nothing to show in 3D. */
  setHighlight(highlight: Highlight | null): boolean {
    this.clearHighlight();
    const part = this.part;
    const code = highlight?.code;
    if (!part || !code) return this.done(false);
    if (code === 'NOT_WATERTIGHT' && part.topology.openEdges.length > 0) {
      this.highlight = this.fatSegments(part.topology.openEdges, COLOR.openEdge, 4);
    } else if (code === 'EXCEEDS_BUILD_VOLUME') {
      this.highlight = this.buildVolumeBox(part.box);
    } else if (code === 'FLOATING_PARTS' && part.topology.bodyCount > 1) {
      this.tintLooseBodies(part);
    } else if (code === 'THIN_WALLS') {
      return this.done(this.tintThinWalls(part, highlight.wallThickness));
    } else if (code === 'INCONSISTENT_NORMALS' || code === 'TOO_THIN') {
      // Flipped faces already show in the inside colour (orange); the thin side is marked under the viewport.
      return this.done(true);
    } else {
      return this.done(false);
    }
    if (this.highlight) this.scene.add(this.highlight);
    if (code === 'EXCEEDS_BUILD_VOLUME') this.setView('iso'); // step back so the whole box shows
    return this.done(true);
  }

  dispose(): void {
    this.stopCameraMove();
    this.observer.disconnect();
    this.controls.dispose();
    this.clearHighlight(false);
    this.removeSectionOutline();
    this.scene.traverse(disposeObject); // the part, its edges, the grid and the axes
    this.outside.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  // --- drawing ---------------------------------------------------------------------------------

  private readonly render = (): void => this.renderer.render(this.scene, this.camera);

  private readonly resize = (): void => {
    const { clientWidth: w, clientHeight: h } = this.host;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    for (const material of this.fatLines) material.resolution.set(w, h);
    this.render();
  };

  private done(result: boolean): boolean {
    this.render();
    return result;
  }

  /** The part's box, grown to include the build volume while that is shown. */
  private visibleBox(): THREE.Box3 {
    const box = this.part ? this.part.box.clone() : new THREE.Box3(new THREE.Vector3(-5, -5, 0), new THREE.Vector3(5, 5, 10));
    if (this.highlight) box.union(new THREE.Box3().setFromObject(this.highlight));
    return box;
  }

  private moveCamera(position: THREE.Vector3, target: THREE.Vector3, animate: boolean): void {
    this.stopCameraMove();
    const fromPosition = this.camera.position.clone();
    const fromTarget = this.controls.target.clone();
    const start = performance.now();
    const step = (now: number) => {
      const t = animate ? Math.min((now - start) / CAMERA_MOVE_MS, 1) : 1;
      const eased = t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2; // ease in and out
      this.camera.position.lerpVectors(fromPosition, position, eased);
      this.controls.target.lerpVectors(fromTarget, target, eased);
      this.controls.update(); // fires 'change', which renders
      this.frame = t < 1 ? requestAnimationFrame(step) : 0;
    };
    step(start);
  }

  private readonly stopCameraMove = (): void => {
    cancelAnimationFrame(this.frame);
    this.frame = 0;
  };

  /** A rectangle where the section plane cuts, a little larger than the part. */
  private outlineAt(axis: number, at: number): THREE.LineLoop {
    const { box } = this.part!;
    const [u, v] = [0, 1, 2].filter((i) => i !== axis) as [number, number];
    const margin = box.getSize(new THREE.Vector3()).length() * 0.06;
    const corners = [
      [box.min.getComponent(u) - margin, box.min.getComponent(v) - margin],
      [box.max.getComponent(u) + margin, box.min.getComponent(v) - margin],
      [box.max.getComponent(u) + margin, box.max.getComponent(v) + margin],
      [box.min.getComponent(u) - margin, box.max.getComponent(v) + margin],
    ].map(([a, b]) => new THREE.Vector3().setComponent(axis, at).setComponent(u, a!).setComponent(v, b!));
    const outline = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(corners), new THREE.LineBasicMaterial({ color: COLOR.section }));
    return outline;
  }

  private removeSectionOutline(): void {
    if (!this.sectionOutline) return;
    this.scene.remove(this.sectionOutline);
    this.sectionOutline.geometry.dispose();
    (this.sectionOutline.material as THREE.Material).dispose();
    this.sectionOutline = null;
  }

  /** Lines a few pixels wide (WebGL draws plain lines 1 px wide whatever you ask). */
  private fatSegments(points: Float32Array, color: number, pixels: number): LineSegments2 {
    const material = new LineMaterial({ color, linewidth: pixels });
    material.resolution.set(this.host.clientWidth, this.host.clientHeight);
    this.fatLines.push(material);
    const geometry = new LineSegmentsGeometry().setPositions(points);
    return new LineSegments2(geometry, material);
  }

  /** The printer's build volume, turned the way the API judged it, standing on the floor around the part. */
  private buildVolumeBox(partBox: THREE.Box3): THREE.Object3D {
    const [x, y, z] = buildVolumeFor(partBox.getSize(new THREE.Vector3()).toArray() as Size3);
    const box = new THREE.BoxGeometry(x, y, z).translate(0, 0, z / 2);
    const group = new THREE.Group();
    group.add(new THREE.LineSegments(new THREE.EdgesGeometry(box), new THREE.LineBasicMaterial({ color: COLOR.buildVolume })));
    group.add(new THREE.Mesh(box, new THREE.MeshBasicMaterial({ color: COLOR.buildVolume, transparent: true, opacity: 0.06, depthWrite: false })));
    return group;
  }

  /** Colour every triangle of the smaller bodies amber; the main body keeps its colour. */
  private tintLooseBodies(part: LoadedPart): void {
    const { bodyOfTriangle, mainBody } = part.topology;
    this.tintTriangles(part, (t) => bodyOfTriangle[t] === mainBody, COLOR.loose);
  }

  /**
   * Colour the triangles thinner than the threshold red, from the API's map: one byte per triangle, in
   * the file's order, which is also the order STLLoader reads them in. A map for another file (wrong
   * length) or no map at all paints nothing.
   */
  private tintThinWalls(part: LoadedPart, walls: WallThickness | null | undefined): boolean {
    if (!walls?.values) return false;
    const values = decodeThickness(walls.values);
    if (values.length !== part.topology.bodyOfTriangle.length) return false;
    const limit = walls.threshold_mm / walls.step_mm; // 254 (thick) and 255 (not measured) are above it
    this.thinTriangles = values.reduce((n, v) => n + (v < limit ? 1 : 0), 0);
    this.tintTriangles(part, (t) => (values[t] ?? 255) >= limit, COLOR.thinWall);
    return true;
  }

  /** Per-triangle colours: `plain(t)` keeps the part colour, every other triangle gets `marked`. */
  private tintTriangles(part: LoadedPart, plain: (triangle: number) => boolean, marked: number): void {
    const count = part.topology.bodyOfTriangle.length;
    const colors = new Float32Array(count * 9);
    const normal = new THREE.Color(COLOR.part);
    const highlight = new THREE.Color(marked);
    for (let t = 0; t < count; t++) {
      const color = plain(t) ? normal : highlight;
      for (let corner = 0; corner < 3; corner++) color.toArray(colors, t * 9 + corner * 3);
    }
    part.geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    this.outside.color.set(0xffffff); // vertex colours multiply the material colour
    this.outside.vertexColors = true;
    this.outside.needsUpdate = true;
  }

  private clearHighlight(refit = true): void {
    this.thinTriangles = 0;
    if (this.outside.vertexColors) {
      this.outside.vertexColors = false;
      this.outside.color.set(COLOR.part);
      this.outside.needsUpdate = true;
      this.part?.geometry.deleteAttribute('color');
    }
    if (!this.highlight) return;
    const wasBuildVolume = this.highlight instanceof THREE.Group;
    this.scene.remove(this.highlight);
    this.highlight.traverse(disposeObject);
    this.fatLines.length = 0;
    this.highlight = null;
    if (wasBuildVolume && refit) this.setView('iso'); // the box is gone: frame the part again
  }
}
