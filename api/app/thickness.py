"""Wall thickness per triangle, by casting a ray inward from each one. numpy only (no SciPy, rtree or embree:
the Lambda package has none of them).

For each triangle: start at its centre, shoot a ray into the part (against its normal) and find the nearest
other triangle it hits. That distance is the wall thickness there. A 0.6 mm wall gives 0.6 on both of its
faces; a 10 mm cube gives 10 everywhere.

Speed: testing every ray against every triangle is N², far too slow for big meshes. Three tricks keep it local:
- Rays only go `MAX_MEASURED_MM` far. Anything thicker counts as "thick"; we only care about thin walls.
- A uniform grid buckets the triangles by location. Each ray is cut into short pieces, and each piece only
  tests the triangles in the grid cells it passes through.
- CAD exports mix tiny triangles (fillets) with huge ones (flat faces). A huge triangle would fill thousands
  of cells, so it goes on a short "big" list instead, tested only by rays near its bounding box.
"""

from collections.abc import Iterator
from dataclasses import dataclass
import base64

import numpy as np
import trimesh

MIN_WALL_MM = 1.0  # thinner is hard to print reliably (SLS/SLA walls ~0.8 mm); one value for every material
MAX_MEASURED_MM = 10.0  # rays stop here: thicker walls, and rays that find no wall, count as "thick"
STEP_MM = 0.05  # resolution of the stored map: one byte per triangle, value × 0.05 mm
THICK = 254  # stored value: MAX_MEASURED_MM or more, or no wall found (an open mesh)
NOT_MEASURED = 255  # stored value: a zero-area triangle (no normal, so no ray)
MAP_MAX_TRIANGLES = 250_000  # 1 byte each, base64 → ~333 KB, under DynamoDB's 400 KB item limit
MAX_RAYS = 250_000  # bigger meshes: measure a fixed sample of triangles, so the worker stays within its timeout
DEGENERATE_AREA = 1e-12  # × (longest side)²: smaller triangles are "zero-area"
RAYS_PER_CHUNK = 2048  # rays looked up in the grid together
PAIRS_PER_BATCH = 200_000  # ray-triangle tests at once: bounds memory (~70 MB of temporaries)
BIG_CELLS = 64  # a triangle covering more grid cells than this goes on the "big" list, not into the grid


@dataclass(frozen=True)
class Measurement:
    """Thickness per triangle in file order: a distance in mm, inf for "thick", nan for "not measured"."""

    thickness: np.ndarray
    reliable: bool  # False when some faces point inward: their rays go the wrong way
    sampled: bool  # True when only a sample of the triangles was measured (huge meshes)
    skipped: int  # zero-area triangles
    measured: int  # triangles a ray was cast from


def measure(mesh: trimesh.Trimesh, max_rays: int | None = None) -> Measurement:
    """Measure the wall thickness at every triangle (or a fixed sample of them, for huge meshes).

    Memory matters: a 1M-triangle file has to fit in the DFM worker's 1024 MB next to the mesh itself. So
    corners are float32 (an STL holds float32 anyway; the hit maths runs in float64 batches), and
    `mesh.triangles` is not used: trimesh would cache a float64 copy of every corner on the mesh.
    """
    triangles = np.asarray(mesh.vertices, dtype=np.float32)[np.asarray(mesh.faces)]
    count = len(triangles)
    scale = float(max(mesh.extents)) or 1.0
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    double_area = np.linalg.norm(cross, axis=1)
    usable = double_area > 2 * DEGENERATE_AREA * scale**2
    normals = np.zeros_like(cross)
    normals[usable] = cross[usable] / double_area[usable, None]
    del cross, double_area

    # Consistent winding but negative volume: the whole mesh is inside-out, so "inward" is along +normal.
    # Winding is only checked first in that (rare) case: it fills trimesh's edge caches, which we'd rather
    # build after the rays, when their temporaries are gone.
    inside_out = _signed_volume(triangles) < 0 and bool(mesh.is_winding_consistent)
    if not inside_out:
        normals *= -1

    thickness = np.full(count, np.nan)
    rays = np.flatnonzero(usable)
    limit = MAX_RAYS if max_rays is None else max_rays  # read when called, so tests can lower it
    sampled = len(rays) > limit
    if sampled:
        rays = np.sort(np.random.default_rng(0).choice(rays, size=limit, replace=False))
    thickness[rays] = cast(triangles, usable, triangles[rays].mean(axis=1), normals[rays], rays)
    reliable = bool(mesh.is_winding_consistent)
    skipped = int((~usable).sum())
    return Measurement(thickness=thickness, reliable=reliable, sampled=sampled, skipped=skipped, measured=len(rays))


def _signed_volume(triangles: np.ndarray) -> float:
    """Positive for a closed mesh whose faces point outward. Summed in float64, a slice at a time."""
    total = 0.0
    for start in range(0, len(triangles), 200_000):
        t = triangles[start : start + 200_000].astype(np.float64)
        total += float(np.einsum("ij,ij->", t[:, 0], np.cross(t[:, 1], t[:, 2])))
    return total / 6


def cast(
    triangles: np.ndarray, targets: np.ndarray, origins: np.ndarray, directions: np.ndarray, sources: np.ndarray
) -> np.ndarray:
    """Nearest hit within MAX_MEASURED_MM for each ray (inf if none). A ray never hits its own triangle."""
    grid = Grid(triangles, targets)
    result = np.full(len(origins), np.inf)
    order = np.argsort(grid.key_of(origins), kind="stable")  # neighbouring rays together: compact chunks
    for start in range(0, len(order), RAYS_PER_CHUNK):
        rays = order[start : start + RAYS_PER_CHUNK]
        chunk_origins, chunk_directions = origins[rays], directions[rays]
        ray, tri = grid.candidates(chunk_origins, chunk_directions)
        keep = tri != sources[rays][ray]
        ray, tri = ray[keep], tri[keep]
        nearest = np.full(len(rays), np.inf)
        for batch in range(0, len(ray), PAIRS_PER_BATCH):
            r, t = ray[batch : batch + PAIRS_PER_BATCH], tri[batch : batch + PAIRS_PER_BATCH]
            distance = _intersect(
                chunk_origins[r].astype(np.float64), chunk_directions[r].astype(np.float64), triangles[t].astype(np.float64)
            )
            hit = distance < MAX_MEASURED_MM
            np.minimum.at(nearest, r[hit], distance[hit])
        result[rays] = nearest
    return result


def brute_force(triangles: np.ndarray, origins: np.ndarray, directions: np.ndarray, sources: np.ndarray) -> np.ndarray:
    """Every ray against every triangle. Only for tests: it checks the grid gives the same answer."""
    ray, tri = np.divmod(np.arange(len(origins) * len(triangles)), len(triangles))
    keep = tri != sources[ray]
    ray, tri = ray[keep], tri[keep]
    t = _intersect(origins[ray], directions[ray], triangles[tri])
    result = np.full(len(origins), np.inf)
    hit = t < MAX_MEASURED_MM
    np.minimum.at(result, ray[hit], t[hit])
    return result


def _intersect(origins: np.ndarray, directions: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """Möller–Trumbore, one ray per triangle: distance along the ray, or inf for a miss."""
    v0 = triangles[:, 0]
    edge1 = triangles[:, 1] - v0
    edge2 = triangles[:, 2] - v0
    p = np.cross(directions, edge2)
    det = np.einsum("ij,ij->i", edge1, p)
    parallel = np.abs(det) < 1e-12
    inv = 1.0 / np.where(parallel, 1.0, det)
    s = origins - v0
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, edge1)
    v = np.einsum("ij,ij->i", directions, q) * inv
    t = np.einsum("ij,ij->i", edge2, q) * inv
    eps = 1e-9
    hit = ~parallel & (u >= -eps) & (v >= -eps) & (u + v <= 1 + eps) & (t > 1e-6)
    return np.where(hit, t, np.inf)


class Grid:
    """Triangles bucketed into cubic cells, for looking up the ones near a short piece of a ray."""

    def __init__(self, triangles: np.ndarray, targets: np.ndarray) -> None:
        ids = np.flatnonzero(targets).astype(np.int32)  # zero-area triangles are never hit
        low = triangles[ids].min(axis=1)
        high = triangles[ids].max(axis=1)
        self.origin = triangles.reshape(-1, 3).min(axis=0) - 1e-6
        # Cells about the size of a typical triangle (so each holds a few), but not so small that a ray
        # crosses more than 32 of them.
        typical = float(np.median((high - low).max(axis=1))) if len(ids) else MAX_MEASURED_MM
        self.size = min(max(typical, MAX_MEASURED_MM / 32), MAX_MEASURED_MM)
        top = np.floor((triangles.reshape(-1, 3).max(axis=0) - self.origin) / self.size).astype(np.int64) + 1
        self.dims = top + 1
        self.small_keys = int(self.dims.prod()) < 2**31  # then cell keys fit in int32: half the memory

        first = self._cell(low)
        span = self._cell(high) - first + 1
        counts = span.prod(axis=1)
        big = counts > BIG_CELLS
        self.big, self.big_low, self.big_high = ids[big], low[big], high[big]

        # Every (cell, triangle) pair of the other triangles, sorted by cell. Built a slice of triangles at a
        # time, so the temporaries stay small even for a million triangles.
        ids, first, span = ids[~big], first[~big].astype(np.int32), span[~big].astype(np.int32)
        keys, owners = [], []
        for start in range(0, len(ids), 100_000):
            part = slice(start, start + 100_000)
            key, owner = self._pairs(first[part], span[part])
            keys.append(key)
            owners.append(ids[part][owner])
        all_keys = np.concatenate(keys) if keys else np.zeros(0, dtype=np.int64)
        order = np.argsort(all_keys, kind="stable")
        self.keys = all_keys[order]
        del all_keys
        self.triangles = (np.concatenate(owners) if owners else np.zeros(0, dtype=np.int32))[order]

    def _pairs(self, first: np.ndarray, span: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(cell key, triangle position) for every cell each triangle's box covers."""
        counts = span.prod(axis=1)
        owner = np.repeat(np.arange(len(first), dtype=np.int32), counts)
        local = np.arange(int(counts.sum()), dtype=np.int32) - (np.cumsum(counts) - counts).astype(np.int32)[owner]
        sx, sy = span[owner, 0], span[owner, 1]
        x = (first[owner, 0] + local % sx).astype(np.int64)
        y = first[owner, 1] + (local // sx) % sy
        z = first[owner, 2] + local // (sx * sy)
        keys = (x * self.dims[1] + y) * self.dims[2] + z
        return (keys.astype(np.int32) if self.small_keys else keys), owner

    def _cell(self, points: np.ndarray) -> np.ndarray:
        cells = np.floor((points - self.origin) / self.size).astype(np.int64)
        return np.clip(cells, 0, self.dims - 1)

    def key_of(self, points: np.ndarray) -> np.ndarray:
        """The cell each point is in, as one number."""
        return self._key(self._cell(points))

    def _key(self, cells: np.ndarray) -> np.ndarray:
        keys: np.ndarray = (cells[:, 0] * self.dims[1] + cells[:, 1]) * self.dims[2] + cells[:, 2]
        return keys

    def candidates(self, origins: np.ndarray, directions: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(ray index, triangle index) pairs: every triangle in a cell that some piece of the ray touches,
        plus the big triangles whose box overlaps the box around all these rays."""
        keys = np.unique(np.concatenate(list(self._ray_cells(origins, directions))))
        ray, cell = np.divmod(keys, int(self.dims.prod()))
        start = np.searchsorted(self.keys, cell, side="left")
        counts = np.searchsorted(self.keys, cell, side="right") - start
        pair_ray = np.repeat(ray, counts)
        offsets = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
        pair_tri = self.triangles[np.repeat(start, counts) + offsets]

        ends = origins + directions * MAX_MEASURED_MM
        low, high = np.minimum(origins, ends).min(axis=0), np.maximum(origins, ends).max(axis=0)
        near = self.big[(self.big_low <= high).all(axis=1) & (self.big_high >= low).all(axis=1)]
        big_ray = np.repeat(np.arange(len(origins)), len(near))
        return np.concatenate([pair_ray, big_ray]), np.concatenate([pair_tri, np.tile(near, len(origins))])

    def _ray_cells(self, origins: np.ndarray, directions: np.ndarray) -> Iterator[np.ndarray]:
        """Keys ray × cell count + cell for the cells around each piece (one cell long) of each ray."""
        pieces = int(np.ceil(MAX_MEASURED_MM / self.size))
        ray = np.arange(len(origins), dtype=np.int64) * int(self.dims.prod())
        for k in range(pieces):
            a = origins + directions * (k * self.size)
            b = origins + directions * min((k + 1) * self.size, MAX_MEASURED_MM)
            low = self._cell(np.minimum(a, b))
            high = self._cell(np.maximum(a, b))
            for corner in range(8):  # a piece is at most one cell long, so it touches at most 2 cells per axis
                pick = np.array([(corner >> axis) & 1 for axis in range(3)], dtype=bool)
                yield ray + self._key(np.where(pick, high, low))


def encode(thickness: np.ndarray) -> str:
    """One byte per triangle (see STEP_MM, THICK, NOT_MEASURED), base64 for JSON."""
    values = np.full(len(thickness), THICK, dtype=np.uint8)
    measured = np.isfinite(thickness)
    values[measured] = np.clip(np.round(thickness[measured] / STEP_MM), 0, THICK - 1)
    values[np.isnan(thickness)] = NOT_MEASURED
    return base64.b64encode(values.tobytes()).decode("ascii")


def decode(values: str) -> np.ndarray:
    """The inverse of encode, in mm: inf for THICK, nan for NOT_MEASURED."""
    raw = np.frombuffer(base64.b64decode(values), dtype=np.uint8)
    thickness = raw * STEP_MM
    thickness[raw == THICK] = np.inf
    thickness[raw == NOT_MEASURED] = np.nan
    return thickness
