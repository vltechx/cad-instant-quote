"""STEP (.step/.stp) analysis for the DFM worker. Needs build123d (`make install-step`).

STEP holds an exact B-Rep (faces on real surfaces), not triangles, so:
- volume and area come from the exact geometry (step_analyzer.py, copied from test-gen-agent);
- holes are found from cylindrical faces (STL can't tell you that);
- the size checks (build volume, one body, wall thickness) reuse analysis.py on a tessellated copy
  (no thickness map is kept: the browser has no STEP preview to paint it on);
- no watertight or normals check: a B-Rep *solid* is closed and oriented by definition. A file with
  no solid is rejected.

Imported lazily by the DFM worker, so STL-only installs never load Open CASCADE.
"""

import tempfile
from pathlib import Path

from build123d import export_stl

from app.analysis import BUILD_VOLUME, SINGLE_BODY, WALL_THICKNESS, InvalidMeshError, Part, load_mesh, run_checks
from app.models import Analysis, BoundingBox
from app.step_analyzer import StepFileError, analyze_shape, load_step

TESSELLATION_TOLERANCE_MM = 0.05  # max distance between the triangles and the true surface
STEP_CHECKS = (BUILD_VOLUME, SINGLE_BODY, WALL_THICKNESS)


def _rounded(values: list[float]) -> list[float]:
    return [round(float(v), 3) for v in values]


def analyze_step_bytes(data: bytes) -> Analysis:
    """Measure a STEP file. Raises InvalidMeshError (the worker's "can't read this file") on bad input."""
    with tempfile.TemporaryDirectory() as folder:  # Open CASCADE reads and writes files, not bytes
        step_path = Path(folder) / "part.step"
        step_path.write_bytes(data)
        try:
            shape = load_step(step_path)
        except StepFileError as exc:
            raise InvalidMeshError("Could not read the file as a STEP solid.") from exc
        report = analyze_shape(shape)
        stl_path = Path(folder) / "part.stl"
        export_stl(shape, str(stl_path), tolerance=TESSELLATION_TOLERANCE_MM)
        mesh = load_mesh(stl_path.read_bytes())

    low, high = mesh.bounds
    part = Part(mesh)
    checks, warnings = run_checks(part, STEP_CHECKS)
    return Analysis(
        volume_mm3=round(report.volume_mm3, 3),
        surface_area_mm2=round(report.area_mm2, 3),
        bounding_box=BoundingBox(min=_rounded(list(low)), max=_rounded(list(high)), size=_rounded(list(report.bbox_mm))),
        watertight=True,
        triangle_count=int(len(mesh.faces)),
        warnings=warnings,
        checks=checks,
        wall_thickness=part.wall_thickness.model_copy(update={"values": None}),
        source_format="step",
        hole_count=report.hole_count,
    )
