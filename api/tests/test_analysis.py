"""Unit tests for app/analysis.py: geometry facts and DFM checks, no web layer."""

from collections.abc import Callable

import numpy as np
import pytest
import trimesh

from app.analysis import (
    BUILD_VOLUME,
    DFM_CHECKS,
    WALL_THICKNESS,
    InvalidMeshError,
    analyze_mesh,
    analyze_stl,
    body_count,
    check_build_volume,
    has_errors,
    load_mesh,
    run_checks,
)
from app.models import Analysis

SampleBytes = Callable[[str], bytes]


def make_box(x: float, y: float, z: float, tilt_deg: float = 0.0) -> trimesh.Trimesh:
    """A closed box of the given size, optionally rotated about the Z axis."""
    box = trimesh.creation.box(extents=[x, y, z])
    if tilt_deg:
        box.apply_transform(trimesh.transformations.rotation_matrix(np.radians(tilt_deg), [0, 0, 1]))
    return box


def test_cube_geometry(sample_bytes: SampleBytes) -> None:
    result = analyze_stl(sample_bytes("cube_10mm.stl"))

    assert result.volume_mm3 == pytest.approx(1000.0)
    assert result.surface_area_mm2 == pytest.approx(600.0)
    assert result.bounding_box.min == [0.0, 0.0, 0.0]
    assert result.bounding_box.max == [10.0, 10.0, 10.0]
    assert result.bounding_box.size == [10.0, 10.0, 10.0]
    assert result.watertight is True
    assert result.triangle_count == 12
    assert result.warnings == []


def test_open_box_is_not_watertight(sample_bytes: SampleBytes) -> None:
    result = analyze_stl(sample_bytes("open_box_10mm.stl"))

    assert result.watertight is False
    assert result.surface_area_mm2 == pytest.approx(500.0)  # one 10 x 10 side is missing
    assert [(w.code, w.severity) for w in result.warnings] == [("NOT_WATERTIGHT", "warning")]
    assert has_errors(result.warnings) is False


def test_bar_exceeds_build_volume(sample_bytes: SampleBytes) -> None:
    result = analyze_stl(sample_bytes("bar_400x20x20mm.stl"))

    assert result.watertight is True
    assert [(w.code, w.severity) for w in result.warnings] == [("EXCEEDS_BUILD_VOLUME", "error")]
    assert "400 × 20 × 20 mm" in result.warnings[0].message
    assert has_errors(result.warnings) is True


@pytest.mark.parametrize(
    ("size", "tilt_deg"),
    [
        ((380, 284, 380), 0),  # exactly the build volume
        ((300, 300, 200), 0),  # 300 deep is too much for the 284 axis, fits after a 90° turn
        ((370, 280, 280), 30),  # X/Y/Z box is 460 x 427, fits once straightened
    ],
    ids=["exact-fit", "needs-90-turn", "tilted-30"],
)
def test_parts_that_fit_after_rotation(size: tuple[float, float, float], tilt_deg: float) -> None:
    assert check_build_volume(make_box(*size, tilt_deg=tilt_deg)) is None


@pytest.mark.parametrize(
    ("size", "tilt_deg"),
    [
        ((381, 10, 10), 0),  # 1 mm longer than the longest axis
        ((300, 300, 300), 0),  # every side is wider than the 284 axis
        ((390, 290, 290), 30),  # too big even when straightened
    ],
    ids=["1mm-too-long", "too-wide-every-way", "tilted-30-too-big"],
)
def test_parts_that_do_not_fit(size: tuple[float, float, float], tilt_deg: float) -> None:
    warning = check_build_volume(make_box(*size, tilt_deg=tilt_deg))

    assert warning is not None
    assert warning.code == "EXCEEDS_BUILD_VOLUME"
    assert warning.severity == "error"


def test_binary_stl_gives_same_result_as_ascii(sample_bytes: SampleBytes) -> None:
    ascii_mesh = load_mesh(sample_bytes("cube_10mm.stl"))
    binary_bytes = ascii_mesh.export(file_type="stl")  # trimesh's default STL export is binary

    assert analyze_stl(binary_bytes) == analyze_mesh(ascii_mesh)


@pytest.mark.parametrize(
    "data",
    [b"", b"not an stl", b"solid empty\nendsolid empty\n"],
    ids=["empty-bytes", "random-text", "stl-with-no-triangles"],
)
def test_unreadable_or_empty_files_raise(data: bytes) -> None:
    with pytest.raises(InvalidMeshError):
        load_mesh(data)


# --- dfm-v2 on: every check is listed with its outcome (dfm-v3 swapped TOO_THIN for THIN_WALLS) ---


def _statuses(analysis: Analysis) -> dict[str, str]:
    return {c.code: c.status for c in analysis.checks}


def _stl_roundtrip(mesh: trimesh.Trimesh) -> bytes:
    """Export to STL bytes, as a user's file would arrive (load_mesh merges vertices again)."""
    return bytes(mesh.export(file_type="stl"))


def test_cube_passes_every_check_in_display_order(sample_bytes: SampleBytes) -> None:
    result = analyze_stl(sample_bytes("cube_10mm.stl"))

    assert [c.code for c in result.checks] == [spec.code for spec in DFM_CHECKS]
    assert {c.status for c in result.checks} == {"passed"}
    assert result.checks[0].title == "Fits the build volume"


@pytest.mark.parametrize(
    ("sample", "failed"),
    [
        ("open_box_10mm.stl", {"NOT_WATERTIGHT": "warning"}),
        ("bar_400x20x20mm.stl", {"EXCEEDS_BUILD_VOLUME": "error"}),
    ],
)
def test_samples_fail_only_their_own_check(sample_bytes: SampleBytes, sample: str, failed: dict[str, str]) -> None:
    statuses = _statuses(analyze_stl(sample_bytes(sample)))

    assert {code: s for code, s in statuses.items() if s != "passed"} == failed


def test_two_separate_bodies_are_floating_parts() -> None:
    two = trimesh.util.concatenate([make_box(10, 10, 10), make_box(5, 5, 5).apply_translation((20, 0, 0))])
    result = analyze_stl(_stl_roundtrip(two))

    assert _statuses(result)["FLOATING_PARTS"] == "warning"
    assert "2 separate bodies" in next(w.message for w in result.warnings if w.code == "FLOATING_PARTS")


def test_a_flipped_triangle_is_inconsistent_normals() -> None:
    box = make_box(10, 10, 10)
    faces = box.faces.copy()
    faces[0] = faces[0][::-1]  # one triangle turned inside out
    result = analyze_stl(_stl_roundtrip(trimesh.Trimesh(box.vertices, faces, process=False)))

    assert _statuses(result)["INCONSISTENT_NORMALS"] == "warning"


@pytest.mark.parametrize(("thickness", "status"), [(0.5, "warning"), (1.0, "passed")])
def test_thin_parts_get_a_warning(thickness: float, status: str) -> None:
    result = analyze_stl(_stl_roundtrip(make_box(10, 10, thickness)))

    assert _statuses(result)["THIN_WALLS"] == status
    assert has_errors(result.warnings) is False  # thin is a warning: it can still be quoted


def test_check_status_matches_the_warning_severity() -> None:
    checks, warnings = run_checks(make_box(400, 20, 0.5), [BUILD_VOLUME, WALL_THICKNESS])

    assert [(c.code, c.status) for c in checks] == [("EXCEEDS_BUILD_VOLUME", "error"), ("THIN_WALLS", "warning")]
    assert [w.code for w in warnings] == ["EXCEEDS_BUILD_VOLUME", "THIN_WALLS"]


def test_analysis_runs_without_scipy_like_on_lambda(sample_bytes: SampleBytes) -> None:
    """The Lambda package has trimesh + numpy but not SciPy or networkx (they come locally only with the
    STEP extras). trimesh hides missing optional modules until first use, so block them and analyze."""
    import subprocess
    import sys
    from pathlib import Path

    script = """
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("scipy", "networkx"):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Block())
from app.analysis import analyze_stl
for name in ("cube_10mm.stl", "open_box_10mm.stl", "l_bracket_thin_wall.stl"):
    analysis = analyze_stl(open(f"samples/{name}", "rb").read())
    print(name, [c.status for c in analysis.checks])
"""
    api_dir = Path(__file__).resolve().parent.parent
    result = subprocess.run([sys.executable, "-c", script], cwd=api_dir, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    assert "cube_10mm.stl ['passed', 'passed', 'passed', 'passed', 'passed']" in result.stdout
    assert "l_bracket_thin_wall.stl ['passed', 'passed', 'passed', 'passed', 'warning']" in result.stdout  # rays too


@pytest.mark.parametrize("pieces", [1, 2, 3])
def test_body_count_matches_trimesh(pieces: int) -> None:
    parts = [make_box(5, 5, 5).apply_translation((i * 10, 0, 0)) for i in range(pieces)]
    mesh = load_mesh(_stl_roundtrip(trimesh.util.concatenate(parts)))

    assert body_count(mesh) == pieces == mesh.body_count  # mesh.body_count uses SciPy (here, not on Lambda)
