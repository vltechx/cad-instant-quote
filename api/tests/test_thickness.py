"""Unit tests for the wall-thickness check (app/thickness.py and THIN_WALLS in app/analysis.py)."""

import base64
from collections.abc import Callable

import numpy as np
import pytest
import trimesh

from app import thickness
from app.analysis import InvalidMeshError, analyze_stl, load_mesh
from app.models import Analysis, BoundingBox, WallThickness

SampleBytes = Callable[[str], bytes]
STL_RECORD = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attributes", "<u2")])


def binary_stl(triangles: np.ndarray) -> bytes:
    """Write triangles (n × 3 × 3) as a binary STL, in exactly this order."""
    records = np.zeros(len(triangles), dtype=STL_RECORD)
    records["corners"] = triangles
    return bytes(80) + np.uint32(len(triangles)).tobytes() + records.tobytes()


def read_binary_stl(data: bytes) -> np.ndarray:
    """The triangles of a binary STL, in file order, without trimesh."""
    count = int(np.frombuffer(data, dtype="<u4", count=1, offset=80)[0])
    corners: np.ndarray = np.frombuffer(data, dtype=STL_RECORD, count=count, offset=84)["corners"]
    return corners.astype(np.float64)


def box(x: float, y: float, z: float) -> trimesh.Trimesh:
    mesh: trimesh.Trimesh = trimesh.creation.box(extents=[x, y, z])
    return mesh


def stl(mesh: trimesh.Trimesh) -> bytes:
    data = mesh.export(file_type="stl")
    assert isinstance(data, bytes)
    return data


def walls(data: bytes) -> tuple[Analysis, WallThickness, np.ndarray]:
    """Analyze STL bytes; return the analysis, its wall summary and the decoded map in mm."""
    analysis = analyze_stl(data)
    assert analysis.wall_thickness is not None and analysis.wall_thickness.values is not None
    return analysis, analysis.wall_thickness, thickness.decode(analysis.wall_thickness.values)


def status(analysis: Analysis) -> str:
    return next(c.status for c in analysis.checks if c.code == "THIN_WALLS")


def test_a_box_measures_its_own_size() -> None:
    _, summary, values = walls(stl(box(4, 6, 8)))

    # Each face's ray crosses the box to the opposite face: 4, 6 or 8 mm, two faces (4 triangles) each.
    assert sorted(np.round(values, 2).tolist()) == [4.0] * 4 + [6.0] * 4 + [8.0] * 4
    assert summary.min_mm == pytest.approx(4.0)
    assert summary.thin_triangles == 0
    assert summary.reliable is True


def test_the_10mm_cube_is_thick_everywhere(sample_bytes: SampleBytes) -> None:
    analysis, summary, values = walls(sample_bytes("cube_10mm.stl"))

    assert np.isinf(values).all()  # 10 mm is the furthest a ray goes: "10 mm or more"
    assert summary.min_mm is None
    assert status(analysis) == "passed"


def test_thin_bracket_flags_only_the_wall(sample_bytes: SampleBytes) -> None:
    data = sample_bytes("l_bracket_thin_wall.stl")
    analysis, summary, values = walls(data)

    assert status(analysis) == "warning"
    assert summary.min_mm == pytest.approx(0.6, abs=1e-3)
    warning = next(w for w in analysis.warnings if w.code == "THIN_WALLS")
    assert warning.message == "Some walls are thinner than 1 mm (thinnest 0.6 mm). They may break or not form."
    centres = load_mesh(data).triangles_center
    thin = values < 1.0
    assert thin.sum() == summary.thin_triangles > 0
    assert (centres[thin, 0] <= 0.6 + 1e-6).all()  # all on the wall (x from 0 to 0.6)...
    assert (centres[thin, 2] > 4.0).all()  # ...above the 4 mm base, none on the base itself


def test_thick_bracket_passes(sample_bytes: SampleBytes) -> None:
    analysis, summary, _ = walls(sample_bytes("l_bracket_thick_wall.stl"))

    assert status(analysis) == "passed"
    assert summary.min_mm == pytest.approx(2.0, abs=1e-3)


@pytest.mark.parametrize(("plate_mm", "expected"), [(0.5, "warning"), (1.0, "passed")])
def test_a_thin_plate_is_still_caught(plate_mm: float, expected: str) -> None:
    """What dfm-v2's bounding-box check (TOO_THIN) found, the wall check finds too."""
    analysis, _, _ = walls(stl(box(10, 10, plate_mm)))

    assert status(analysis) == expected


def test_grid_finds_the_same_walls_as_brute_force() -> None:
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=3).apply_translation((20, 0, 0))
    tiny = box(0.3, 2, 2).apply_translation((0, 8, 0))
    combined = trimesh.util.concatenate([load_mesh(stl(box(30, 20, 4))), sphere, tiny])
    assert isinstance(combined, trimesh.Trimesh)
    mesh = load_mesh(stl(combined))
    triangles = np.asarray(mesh.triangles)
    origins = triangles.mean(axis=1)
    directions = -np.asarray(mesh.face_normals)
    sources = np.arange(len(triangles))

    grid = thickness.cast(triangles, np.ones(len(triangles), dtype=bool), origins, directions, sources)
    brute = thickness.brute_force(triangles, origins, directions, sources)

    np.testing.assert_allclose(grid, brute)
    assert np.isfinite(grid).sum() > len(grid) / 2  # most rays hit something: the test means something


def test_encode_and_decode_round_trip() -> None:
    measured = np.array([0.6, np.inf, np.nan, 9.98, 0.0, 1.0])
    decoded = thickness.decode(thickness.encode(measured))

    np.testing.assert_allclose(decoded, measured, atol=thickness.STEP_MM / 2)


def test_triangles_keep_their_file_order(sample_bytes: SampleBytes) -> None:
    """The viewer paints value i on the file's triangle i, so loading must not drop or reorder faces."""
    data = sample_bytes("l_bracket_thin_wall.stl")

    np.testing.assert_allclose(load_mesh(data).triangles, read_binary_stl(data), atol=1e-6)


def test_a_zero_area_triangle_is_skipped_without_shifting_the_rest() -> None:
    triangles = np.asarray(box(4, 4, 4).triangles)
    flat = np.array([[[1, 1, 2], [1, 1, 2], [3, 3, 2]]], dtype=float)  # two corners the same: no area
    data = binary_stl(np.concatenate([triangles[:6], flat, triangles[6:]]))

    analysis = analyze_stl(data)
    summary = analysis.wall_thickness
    assert summary is not None and summary.values is not None
    raw = np.frombuffer(base64.b64decode(summary.values), dtype=np.uint8)
    assert analysis.triangle_count == len(raw) == 13
    assert raw[6] == thickness.NOT_MEASURED
    np.testing.assert_allclose(np.delete(thickness.decode(summary.values), 6), 4.0)  # every other one, in place
    assert summary.skipped_triangles == 1
    assert status(analysis) == "passed"


def test_an_inside_out_mesh_is_still_measured() -> None:
    inverted = box(4, 4, 4)
    inverted.invert()  # every face points inward, consistently
    _, summary, values = walls(stl(inverted))

    assert summary.reliable is True
    np.testing.assert_allclose(values, 4.0)


def test_faces_pointing_inward_make_the_check_unreliable() -> None:
    mesh = box(4, 4, 4)
    faces = mesh.faces.copy()
    faces[0] = faces[0][::-1]  # one triangle flipped
    analysis, summary, _ = walls(stl(trimesh.Trimesh(mesh.vertices, faces, process=False)))

    assert summary.reliable is False
    assert summary.thin_triangles == 0
    assert status(analysis) == "warning"  # nothing thin, but the result can't be trusted
    warning = next(w for w in analysis.warnings if w.code == "THIN_WALLS")
    assert warning.message.startswith("Wall thickness can't be measured reliably because some faces point inward")


def test_non_finite_coordinates_are_rejected() -> None:
    triangles = np.asarray(box(4, 4, 4).triangles).copy()
    triangles[3, 1, 2] = np.nan

    with pytest.raises(InvalidMeshError, match="NaN or infinite"):
        load_mesh(binary_stl(triangles))


def test_huge_meshes_measure_a_sample() -> None:
    mesh = load_mesh(stl(box(4, 4, 4)))
    measured = thickness.measure(mesh, max_rays=5)

    assert measured.sampled is True
    assert np.count_nonzero(~np.isnan(measured.thickness)) == measured.measured == 5
    assert measured.skipped == 0


def test_a_sampled_warning_says_how_much_was_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thickness, "MAX_RAYS", 5)  # a 12-triangle plate now counts as "huge"
    analysis, summary, _ = walls(stl(box(10, 10, 0.5)))

    assert summary.sampled is True and summary.measured_triangles == 5
    warning = next(w for w in analysis.warnings if w.code == "THIN_WALLS")
    assert warning.message.endswith("They may break or not form. Measured on a sample of 5 of 12 triangles.")


def test_a_sampled_pass_carries_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sample can miss a thin spot, so a pass on a sample says so; a full measurement has no note."""
    monkeypatch.setattr(thickness, "MAX_RAYS", 5)
    analysis, _, _ = walls(stl(box(4, 4, 4)))

    check = next(c for c in analysis.checks if c.code == "THIN_WALLS")
    assert (check.status, check.note) == ("passed", "Passed on a sample of 5 of 12 triangles.")
    assert all(c.note is None for c in analysis.checks if c.code != "THIN_WALLS")
    monkeypatch.undo()
    assert next(c for c in analyze_stl(stl(box(4, 4, 4))).checks if c.code == "THIN_WALLS").note is None


def test_the_largest_stored_map_fits_in_one_dynamodb_item() -> None:
    values = thickness.encode(np.full(thickness.MAP_MAX_TRIANGLES, 0.5))
    summary = WallThickness(
        min_mm=0.5, threshold_mm=1, max_measured_mm=10, step_mm=0.05, thin_triangles=1, skipped_triangles=0,
        reliable=True, values=values,
    )
    box_ = BoundingBox(min=[0, 0, 0], max=[1, 1, 1], size=[1, 1, 1])
    analysis = Analysis(
        volume_mm3=1, surface_area_mm2=1, bounding_box=box_, watertight=True,
        triangle_count=thickness.MAP_MAX_TRIANGLES, warnings=[], wall_thickness=summary,
    )

    assert len(analysis.model_dump_json()) < 350_000  # DynamoDB's limit is 400 KB per item


def test_maps_of_bigger_meshes_are_not_stored(monkeypatch: pytest.MonkeyPatch, sample_bytes: SampleBytes) -> None:
    monkeypatch.setattr(thickness, "MAP_MAX_TRIANGLES", 100)
    analysis = analyze_stl(sample_bytes("l_bracket_thin_wall.stl"))

    assert analysis.wall_thickness is not None
    assert analysis.wall_thickness.values is None
    assert status(analysis) == "warning"  # the check itself still ran
