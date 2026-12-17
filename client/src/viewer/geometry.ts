// Geometry helpers for the 3D viewer: pure functions on three.js geometry, no React, no rendering.
// CAD conventions: millimetres, Z up, the part standing on the XY plane.

import * as THREE from 'three';
import { mergeVertices } from 'three/addons/utils/BufferGeometryUtils.js';

export type Size3 = [number, number, number];

/** The fake shop's printer, in mm. Mirrors BUILD_VOLUME_MM in api/app/analysis.py (keep in sync by hand). */
export const BUILD_VOLUME_MM: Size3 = [380, 284, 380];

/** Part centred on X/Y, standing on Z = 0. Returns its size. */
export function placeOnFloor(geometry: THREE.BufferGeometry): Size3 {
  geometry.computeBoundingBox();
  const box = geometry.boundingBox!;
  const center = box.getCenter(new THREE.Vector3());
  geometry.translate(-center.x, -center.y, -box.min.z);
  geometry.computeBoundingBox();
  const size = box.getSize(new THREE.Vector3());
  return [size.x, size.y, size.z];
}

/** Grid that fits the part, with a round cell size (1, 10, 100 mm, ...). */
export function gridFor(span: number): THREE.GridHelper {
  const step = 10 ** Math.floor(Math.log10(Math.max(span / 4, 1)));
  const size = Math.ceil(span / step) * step;
  const grid = new THREE.GridHelper(size, size / step, 0x5b6575, 0x3a414d);
  grid.rotation.x = Math.PI / 2; // GridHelper lies in XZ; CAD's floor is XY
  grid.position.z = -span * 1e-3; // just under the part's bottom face, so a section cut doesn't flicker
  return grid;
}

/** X/Y/Z axes just outside the part's front-left corner: at the origin they'd be hidden inside it. */
export function axesBeside(size: Size3, span: number): THREE.AxesHelper {
  const axes = new THREE.AxesHelper(span * 0.3);
  axes.setColors(new THREE.Color(0xe5534b), new THREE.Color(0x57ab5a), new THREE.Color(0x539bf5)); // X, Y, Z
  const gap = span * 0.1;
  axes.position.set(-size[0] / 2 - gap, -size[1] / 2 - gap, 0);
  return axes;
}

/** What the mesh is made of, beyond its triangles. Computed once per file. */
export interface Topology {
  /** Enclosed volume in mm³. Only meaningful when there are no open edges. */
  volumeMm3: number;
  /** Endpoints of edges used by just one triangle (x, y, z, x, y, z per edge): the rims of holes. */
  openEdges: Float32Array;
  /** False if two neighbouring triangles run along their shared edge the same way: one is flipped. */
  consistentWinding: boolean;
  /** For each triangle, the body (connected piece) it belongs to. */
  bodyOfTriangle: Uint32Array;
  bodyCount: number;
  /** The body with the most triangles: "the part"; any other body is a floating piece. */
  mainBody: number;
}

/** Volume by the divergence theorem: the sum of signed tetrahedra from the origin to each triangle. */
function signedVolume(positions: THREE.BufferAttribute | THREE.InterleavedBufferAttribute): number {
  const a = new THREE.Vector3();
  const b = new THREE.Vector3();
  const c = new THREE.Vector3();
  let sum = 0;
  for (let i = 0; i < positions.count; i += 3) {
    a.fromBufferAttribute(positions, i);
    b.fromBufferAttribute(positions, i + 1);
    c.fromBufferAttribute(positions, i + 2);
    sum += a.dot(b.cross(c)) / 6;
  }
  return Math.abs(sum);
}

/** Vertex indices with corners shared between triangles (STL repeats every corner per triangle). */
function sharedCorners(geometry: THREE.BufferGeometry): ArrayLike<number> {
  const positionsOnly = new THREE.BufferGeometry();
  positionsOnly.setAttribute('position', geometry.getAttribute('position'));
  const merged = mergeVertices(positionsOnly, 1e-4); // normals differ per face, so merge positions alone
  return merged.getIndex()!.array;
}

function findRoot(parent: Uint32Array, i: number): number {
  let root = i;
  while (parent[root] !== root) root = parent[root]!;
  while (parent[i] !== root) [i, parent[i]] = [parent[i]!, root]; // shorten the path for next time
  return root;
}

function bodiesOf(index: ArrayLike<number>, vertexCount: number): Pick<Topology, 'bodyOfTriangle' | 'bodyCount' | 'mainBody'> {
  const parent = Uint32Array.from({ length: vertexCount }, (_, i) => i);
  for (let t = 0; t < index.length; t += 3) {
    const root = findRoot(parent, index[t]!);
    parent[findRoot(parent, index[t + 1]!)] = root;
    parent[findRoot(parent, index[t + 2]!)] = root;
  }
  const bodyOfRoot = new Map<number, number>();
  const triangles: number[] = [];
  const bodyOfTriangle = new Uint32Array(index.length / 3);
  for (let t = 0; t < bodyOfTriangle.length; t++) {
    const root = findRoot(parent, index[t * 3]!);
    if (!bodyOfRoot.has(root)) bodyOfRoot.set(root, bodyOfRoot.size);
    const body = bodyOfRoot.get(root)!;
    bodyOfTriangle[t] = body;
    triangles[body] = (triangles[body] ?? 0) + 1;
  }
  const mainBody = triangles.reduce((best, n, body) => (n > triangles[best]! ? body : best), 0);
  return { bodyOfTriangle, bodyCount: bodyOfRoot.size, mainBody };
}

/** Edges used by one triangle (holes), and whether every shared edge is walked once each way. */
function edgesOf(index: ArrayLike<number>, geometry: THREE.BufferGeometry): Pick<Topology, 'openEdges' | 'consistentWinding'> {
  const uses = new Map<number, number>();
  const directed = new Set<number>(); // a→b; well-oriented neighbours walk a shared edge a→b and b→a
  let consistentWinding = true;
  const corners = new Map<number, number>(); // shared vertex -> one original vertex, to read its position
  const vertexCount = index.length; // an upper bound for the shared vertex numbers
  for (let i = 0; i < index.length; i++) corners.set(index[i]!, i);
  for (let t = 0; t < index.length; t += 3) {
    for (const [p, q] of [[0, 1], [1, 2], [2, 0]] as const) {
      const a = index[t + p]!;
      const b = index[t + q]!;
      const key = Math.min(a, b) * vertexCount + Math.max(a, b);
      uses.set(key, (uses.get(key) ?? 0) + 1);
      const step = a * vertexCount + b;
      if (directed.has(step)) consistentWinding = false;
      directed.add(step);
    }
  }
  const positions = geometry.getAttribute('position');
  const out: number[] = [];
  for (const [key, count] of uses) {
    if (count !== 1) continue;
    for (const shared of [Math.floor(key / vertexCount), key % vertexCount]) {
      const original = corners.get(shared)!;
      out.push(positions.getX(original), positions.getY(original), positions.getZ(original));
    }
  }
  return { openEdges: new Float32Array(out), consistentWinding };
}

export function topology(geometry: THREE.BufferGeometry): Topology {
  const index = sharedCorners(geometry);
  let vertexCount = 0; // a loop, not Math.max(...index): spreading millions of numbers overflows the stack
  for (let i = 0; i < index.length; i++) vertexCount = Math.max(vertexCount, index[i]! + 1);
  return {
    volumeMm3: signedVolume(geometry.getAttribute('position')),
    ...edgesOf(index, geometry),
    ...bodiesOf(index, vertexCount),
  };
}

/** The build volume turned to suit the part: the printer's longest side along the part's longest, and so on.
 *  The API checks every 90° turn the same way (sorting both lists), so this is the turn it judged. */
export function buildVolumeFor(size: Size3): Size3 {
  const machine = [...BUILD_VOLUME_MM].sort((a, b) => a - b);
  const order = [0, 1, 2].sort((a, b) => size[a]! - size[b]!); // part axes, shortest first
  const turned: Size3 = [0, 0, 0];
  order.forEach((axis, rank) => (turned[axis] = machine[rank]!));
  return turned;
}
