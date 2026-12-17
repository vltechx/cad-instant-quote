"""Make the two L-bracket samples for the wall-thickness check: `python scripts/make_bracket_samples.py`.

Both are a 30 × 20 mm base, 4 mm thick, with a wall 20 mm tall along one edge:
- samples/l_bracket_thin_wall.stl: a 0.6 mm wall (too thin: only the wall turns red);
- samples/l_bracket_thick_wall.stl: a 2 mm wall (passes).

The shape is built from a block of grid cells (like voxels with uneven spacing), and only the faces between
a filled and an empty cell are kept. Neighbouring triangles then always share whole edges, so the mesh is
watertight, and the ~2 mm grid gives the thickness map enough triangles to show where the wall is thin.
"""

from pathlib import Path

import numpy as np
import trimesh

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
BASE_MM = (30.0, 20.0, 4.0)  # x, y, z
WALL_HEIGHT_MM = 20.0
STEP_MM = 2.0


def _breaks(start: float, end: float, *fixed: float) -> np.ndarray:
    """Grid lines every STEP_MM from start to end, plus the fixed ones (0 and the edges between parts)."""
    points = set(fixed) | set(np.arange(start, end, STEP_MM).tolist()) | {end}
    return np.array(sorted(points))


def bracket(wall_mm: float) -> trimesh.Trimesh:
    xs = _breaks(wall_mm, BASE_MM[0], 0.0)
    ys = _breaks(0.0, BASE_MM[1])
    zs = _breaks(0.0, WALL_HEIGHT_MM, BASE_MM[2])
    centres = [(a[:-1] + a[1:]) / 2 for a in (xs, ys, zs)]
    cx, _, cz = np.meshgrid(*centres, indexing="ij")
    filled = (cz < BASE_MM[2]) | (cx < wall_mm)  # base, or wall

    padded = np.pad(filled, 1)  # empty cells all around, so the outside faces are found too
    faces: list[list[np.ndarray]] = []
    for axis in range(3):
        for side in (-1, 1):
            neighbour = np.roll(padded, -side, axis=axis)[1:-1, 1:-1, 1:-1]
            for i, j, k in zip(*np.nonzero(filled & ~neighbour)):
                faces.extend(_quad((xs, ys, zs), (i, j, k), axis, side))
    triangles = np.array(faces)
    mesh = trimesh.Trimesh(triangles.reshape(-1, 3), np.arange(len(triangles) * 3).reshape(-1, 3))
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0, "bad bracket"
    return mesh


def _quad(grid: tuple[np.ndarray, ...], cell: tuple[int, ...], axis: int, side: int) -> list[list[np.ndarray]]:
    """Two triangles for one face of a cell, wound so the normal points along `side` on `axis`."""
    u, v = [a for a in range(3) if a != axis]
    low = [grid[a][cell[a]] for a in range(3)]
    high = [grid[a][cell[a] + 1] for a in range(3)]

    def corner(du: int, dv: int) -> np.ndarray:
        point = np.array(low, dtype=float)
        point[axis] = high[axis] if side > 0 else low[axis]
        point[u] = high[u] if du else low[u]
        point[v] = high[v] if dv else low[v]
        return point

    a, b, c, d = corner(0, 0), corner(1, 0), corner(1, 1), corner(0, 1)
    # (u, v, axis) is right-handed when axis follows u and v cyclically; otherwise flip the order.
    if ((axis - u) % 3 == 2) == (side > 0):
        return [[a, b, c], [a, c, d]]
    return [[a, c, b], [a, d, c]]


def main() -> None:
    for name, wall in (("l_bracket_thin_wall.stl", 0.6), ("l_bracket_thick_wall.stl", 2.0)):
        mesh = bracket(wall)
        data = mesh.export(file_type="stl")
        assert isinstance(data, bytes)
        (SAMPLES / name).write_bytes(data)
        print(f"{name}: {len(mesh.faces)} triangles, {mesh.volume:.1f} mm³")


if __name__ == "__main__":
    main()
