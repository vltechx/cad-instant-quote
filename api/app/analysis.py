"""Geometry analysis for STL files. No web code here, so it is easy to test on its own."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property
from io import BytesIO

import numpy as np
import trimesh

from app import thickness
from app.models import Analysis, BoundingBox, DfmCheck, DfmWarning, WallThickness, WarningCode

# STL files have no units. We assume millimetres, the usual convention for 3D printing.

BUILD_VOLUME_MM: tuple[float, float, float] = (380.0, 284.0, 380.0)
FIT_TOLERANCE_MM = 1e-6  # ignore floating-point noise when a part exactly touches the limit


class InvalidMeshError(ValueError):
    """The uploaded bytes are not a usable STL mesh."""


def load_mesh(data: bytes) -> trimesh.Trimesh:
    """Parse STL bytes (ASCII or binary) into a mesh, or raise InvalidMeshError.

    Face i stays triangle i of the file: the wall-thickness map is one value per triangle, and the
    browser's viewer reads the same file in the same order. trimesh's default processing could drop
    faces, so we skip it and only merge duplicate vertices (that renumbers vertices, not faces), which
    the watertight, winding and body checks need.
    """
    try:
        mesh = trimesh.load(BytesIO(data), file_type="stl", force="mesh", process=False)
    except Exception as exc:  # trimesh raises many different error types for bad input
        raise InvalidMeshError("Could not read the file as STL.") from exc
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise InvalidMeshError("The STL file contains no triangles.")
    if not np.isfinite(mesh.vertices).all():
        raise InvalidMeshError("The STL file has invalid (NaN or infinite) coordinates.")
    mesh.merge_vertices()
    return mesh


def _rounded(values: list[float]) -> list[float]:
    return [round(float(v), 3) for v in values]


def _fits(size: np.ndarray, volume: tuple[float, float, float]) -> bool:
    """True if a box of `size` fits in `volume` when turned in 90-degree steps.

    Sorting both lists pairs the part's shortest side with the machine's shortest side,
    and so on, which is the best of the 6 possible axis swaps.
    """
    return all(p <= v + FIT_TOLERANCE_MM for p, v in zip(sorted(size), sorted(volume)))


def _principal_axes_size(mesh: trimesh.Trimesh) -> np.ndarray:
    """Size of a box aligned to the part's own main directions (PCA), not to X/Y/Z.

    This catches parts modelled at an angle, like a long bar drawn diagonally. It is a
    good approximation of the smallest box, not a guaranteed minimum.
    """
    centered = mesh.vertices - mesh.vertices.mean(axis=0)
    _, axes = np.linalg.eigh(np.cov(centered.T))  # columns are the part's main directions
    projected = centered @ axes
    return projected.max(axis=0) - projected.min(axis=0)


def _format_size(size: np.ndarray | tuple[float, ...]) -> str:
    return " × ".join(f"{v:g}" for v in np.round(size, 1))


def check_build_volume(mesh: trimesh.Trimesh) -> DfmWarning | None:
    candidates = [np.asarray(mesh.extents), _principal_axes_size(mesh)]
    if any(_fits(size, BUILD_VOLUME_MM) for size in candidates):
        return None
    smallest = min(candidates, key=lambda s: float(np.prod(s)))
    return DfmWarning(
        code="EXCEEDS_BUILD_VOLUME",
        severity="error",
        message=(
            f"Part is about {_format_size(smallest)} mm and does not fit the "
            f"{_format_size(BUILD_VOLUME_MM)} mm build volume in any orientation checked."
        ),
    )


def check_watertight(mesh: trimesh.Trimesh) -> DfmWarning | None:
    if mesh.is_watertight:
        return None
    return DfmWarning(
        code="NOT_WATERTIGHT",
        severity="warning",
        message=(
            "Mesh has holes or gaps, so it is not a closed solid. "
            "It may not print correctly, and the reported volume is unreliable."
        ),
    )


def body_count(mesh: trimesh.Trimesh) -> int:
    """Number of separate pieces (connected sets of triangles), with numpy only.

    trimesh's own `mesh.body_count` needs SciPy, which the Lambda package leaves out (about 100 MB).
    Each vertex starts with its own label; every round, the corners of each triangle take the lowest
    label among them, then labels follow their own label's label (pointer jumping) until nothing changes.
    """
    faces = np.asarray(mesh.faces)
    labels = np.arange(len(mesh.vertices))
    while True:
        updated = labels.copy()
        np.minimum.at(updated, faces, labels[faces].min(axis=1, keepdims=True))
        while not np.array_equal(jumped := updated[updated], updated):
            updated = jumped
        if np.array_equal(updated, labels):
            return len(np.unique(labels[faces]))
        labels = updated


def check_single_body(mesh: trimesh.Trimesh) -> DfmWarning | None:
    bodies = body_count(mesh)
    if bodies <= 1:
        return None
    return DfmWarning(
        code="FLOATING_PARTS",
        severity="warning",
        message=f"The file holds {bodies} separate bodies. They print as loose pieces, not one part.",
    )


def check_normals(mesh: trimesh.Trimesh) -> DfmWarning | None:
    if mesh.is_winding_consistent:
        return None
    return DfmWarning(
        code="INCONSISTENT_NORMALS",
        severity="warning",
        message="Some triangles face inward while their neighbours face outward. Slicers may fill or skip those areas.",
    )


def wall_thickness(mesh: trimesh.Trimesh) -> WallThickness:
    """Cast a ray inward from every triangle (app/thickness.py) and summarise the result."""
    measured = thickness.measure(mesh)
    values = measured.thickness
    found = values[np.isfinite(values)]
    return WallThickness(
        min_mm=round(float(found.min()), 3) if len(found) else None,
        threshold_mm=thickness.MIN_WALL_MM,
        max_measured_mm=thickness.MAX_MEASURED_MM,
        step_mm=thickness.STEP_MM,
        thin_triangles=int((found < thickness.MIN_WALL_MM - FIT_TOLERANCE_MM).sum()),
        skipped_triangles=measured.skipped,
        reliable=measured.reliable,
        sampled=measured.sampled,
        measured_triangles=measured.measured,
        values=thickness.encode(values) if len(values) <= thickness.MAP_MAX_TRIANGLES else None,
    )


class Part:
    """A mesh plus results more than one check (or the analysis) needs, each computed once on first use."""

    def __init__(self, mesh: trimesh.Trimesh) -> None:
        self.mesh = mesh

    @cached_property
    def wall_thickness(self) -> WallThickness:
        return wall_thickness(self.mesh)


def check_wall_thickness(part: Part) -> DfmWarning | None:
    walls = part.wall_thickness
    limit = f"{walls.threshold_mm:g} mm"
    thinnest = f" (thinnest {walls.min_mm:g} mm)" if walls.thin_triangles and walls.min_mm is not None else ""
    sample = f" Measured on {_sample_of(part)}." if walls.sampled else ""
    if not walls.reliable:
        found = f" It found walls under {limit}{thinnest}." if walls.thin_triangles else ""
        message = (
            "Wall thickness can't be measured reliably because some faces point inward; fix the normals first."
            + found
        )
    elif walls.thin_triangles:
        message = f"Some walls are thinner than {limit}{thinnest}. They may break or not form."
    else:
        return None
    return DfmWarning(code="THIN_WALLS", severity="warning", message=message + sample)


def _sample_of(part: Part) -> str:
    return f"a sample of {part.wall_thickness.measured_triangles:,} of {len(part.mesh.faces):,} triangles"


def note_wall_thickness(part: Part) -> str | None:
    """A pass on a sample is a weaker claim: a thin spot could be in a triangle that wasn't measured."""
    return f"Passed on {_sample_of(part)}." if part.wall_thickness.sampled else None


MeshCheck = Callable[[trimesh.Trimesh], DfmWarning | None]


def _on_mesh(check: MeshCheck) -> Callable[[Part], DfmWarning | None]:
    """Most checks only need the mesh."""
    return lambda part: check(part.mesh)


@dataclass(frozen=True)
class CheckSpec:
    """One DFM check: the warning it raises, its title when shown in a checklist, and the test itself."""

    code: WarningCode
    title: str
    run: Callable[[Part], DfmWarning | None]
    note: Callable[[Part], str | None] | None = None  # a caveat shown when the check passes


# Every check of the current DFM version, in display order. Changing this list means a new DFM_VERSION.
BUILD_VOLUME = CheckSpec("EXCEEDS_BUILD_VOLUME", "Fits the build volume", _on_mesh(check_build_volume))
WATERTIGHT = CheckSpec("NOT_WATERTIGHT", "Closed solid (watertight)", _on_mesh(check_watertight))
SINGLE_BODY = CheckSpec("FLOATING_PARTS", "One body, no floating parts", _on_mesh(check_single_body))
NORMALS = CheckSpec("INCONSISTENT_NORMALS", "Faces point outward", _on_mesh(check_normals))
WALL_THICKNESS = CheckSpec(
    "THIN_WALLS", f"Walls at least {thickness.MIN_WALL_MM:g} mm thick", check_wall_thickness, note_wall_thickness
)
DFM_CHECKS: tuple[CheckSpec, ...] = (BUILD_VOLUME, WATERTIGHT, SINGLE_BODY, NORMALS, WALL_THICKNESS)


def run_checks(
    part: Part | trimesh.Trimesh, specs: Sequence[CheckSpec] = DFM_CHECKS
) -> tuple[list[DfmCheck], list[DfmWarning]]:
    """Run each check; return every check with its outcome, and the warnings of the ones that failed."""
    part = part if isinstance(part, Part) else Part(part)
    checks: list[DfmCheck] = []
    warnings: list[DfmWarning] = []
    for spec in specs:
        warning = spec.run(part)
        if warning:
            checks.append(DfmCheck(code=spec.code, title=spec.title, status=warning.severity))
        else:
            note = spec.note(part) if spec.note else None
            checks.append(DfmCheck(code=spec.code, title=spec.title, status="passed", note=note))
        if warning:
            warnings.append(warning)
    return checks, warnings


def check_dfm(mesh: trimesh.Trimesh) -> list[DfmWarning]:
    """Run every design-for-manufacturing check and keep the ones that found a problem."""
    return run_checks(mesh)[1]


def has_errors(warnings: list[DfmWarning]) -> bool:
    """True if any warning means the part cannot be made as-is."""
    return any(w.severity == "error" for w in warnings)


def analyze_mesh(mesh: trimesh.Trimesh) -> Analysis:
    """Measure a mesh. Volume is only meaningful when the mesh is watertight."""
    low, high = mesh.bounds
    part = Part(mesh)
    # Rays first, while only the mesh is in memory: the other checks fill trimesh's caches (edges,
    # adjacency), and a 1M-triangle file has to fit in the DFM worker's 1024 MB.
    part.wall_thickness
    checks, warnings = run_checks(part)
    return Analysis(
        volume_mm3=round(float(abs(mesh.volume)), 3),
        surface_area_mm2=round(float(mesh.area), 3),
        bounding_box=BoundingBox(min=_rounded(low), max=_rounded(high), size=_rounded(mesh.extents)),
        watertight=bool(mesh.is_watertight),
        triangle_count=int(len(mesh.faces)),
        warnings=warnings,
        checks=checks,
        wall_thickness=part.wall_thickness,
    )


def analyze_stl(data: bytes) -> Analysis:
    return analyze_mesh(load_mesh(data))
