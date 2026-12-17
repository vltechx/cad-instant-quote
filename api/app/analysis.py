"""Geometry analysis for STL files. No web code here, so it is easy to test on its own."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO

import numpy as np
import trimesh

from app.models import Analysis, BoundingBox, DfmCheck, DfmWarning, WarningCode

# STL files have no units. We assume millimetres, the usual convention for 3D printing.

BUILD_VOLUME_MM: tuple[float, float, float] = (380.0, 284.0, 380.0)
FIT_TOLERANCE_MM = 1e-6  # ignore floating-point noise when a part exactly touches the limit
MIN_SIZE_MM = 1.0  # thinner than this in every direction is hard to print reliably (SLS/SLA walls ~0.8 mm)


class InvalidMeshError(ValueError):
    """The uploaded bytes are not a usable STL mesh."""


def load_mesh(data: bytes) -> trimesh.Trimesh:
    """Parse STL bytes (ASCII or binary) into a mesh, or raise InvalidMeshError."""
    try:
        mesh = trimesh.load(BytesIO(data), file_type="stl", force="mesh")
    except Exception as exc:  # trimesh raises many different error types for bad input
        raise InvalidMeshError("Could not read the file as STL.") from exc
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise InvalidMeshError("The STL file contains no triangles.")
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


def check_min_size(mesh: trimesh.Trimesh) -> DfmWarning | None:
    thinnest = float(min(mesh.extents))
    if thinnest >= MIN_SIZE_MM - FIT_TOLERANCE_MM:
        return None
    return DfmWarning(
        code="TOO_THIN",
        severity="warning",
        message=f"The part is only {thinnest:g} mm thick at most. Under {MIN_SIZE_MM:g} mm it may break or not form.",
    )


@dataclass(frozen=True)
class CheckSpec:
    """One DFM check: the warning it raises, its title when shown in a checklist, and the test itself."""

    code: WarningCode
    title: str
    run: Callable[[trimesh.Trimesh], DfmWarning | None]


# Every check of the current DFM version, in display order. Changing this list means a new DFM_VERSION.
BUILD_VOLUME = CheckSpec("EXCEEDS_BUILD_VOLUME", "Fits the build volume", check_build_volume)
WATERTIGHT = CheckSpec("NOT_WATERTIGHT", "Closed solid (watertight)", check_watertight)
SINGLE_BODY = CheckSpec("FLOATING_PARTS", "One body, no floating parts", check_single_body)
NORMALS = CheckSpec("INCONSISTENT_NORMALS", "Faces point outward", check_normals)
MIN_SIZE = CheckSpec("TOO_THIN", f"At least {MIN_SIZE_MM:g} mm thick", check_min_size)
DFM_CHECKS: tuple[CheckSpec, ...] = (BUILD_VOLUME, WATERTIGHT, SINGLE_BODY, NORMALS, MIN_SIZE)


def run_checks(
    mesh: trimesh.Trimesh, specs: Sequence[CheckSpec] = DFM_CHECKS
) -> tuple[list[DfmCheck], list[DfmWarning]]:
    """Run each check; return every check with its outcome, and the warnings of the ones that failed."""
    checks: list[DfmCheck] = []
    warnings: list[DfmWarning] = []
    for spec in specs:
        warning = spec.run(mesh)
        checks.append(DfmCheck(code=spec.code, title=spec.title, status=warning.severity if warning else "passed"))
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
    checks, warnings = run_checks(mesh)
    return Analysis(
        volume_mm3=round(float(abs(mesh.volume)), 3),
        surface_area_mm2=round(float(mesh.area), 3),
        bounding_box=BoundingBox(min=_rounded(low), max=_rounded(high), size=_rounded(mesh.extents)),
        watertight=bool(mesh.is_watertight),
        triangle_count=int(len(mesh.faces)),
        warnings=warnings,
        checks=checks,
    )


def analyze_stl(data: bytes) -> Analysis:
    return analyze_mesh(load_mesh(data))
