"""Phase 9: STEP support. Skipped unless build123d is installed (`make install-step`)."""

import math

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("build123d")

from app.analysis import InvalidMeshError  # noqa: E402  (after the skip check on purpose)
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.step_analysis import analyze_step_bytes  # noqa: E402
from conftest import ALICE, Api, read_sample  # noqa: E402

PLATE_VOLUME = 80 * 50 * 5 - 2 * (math.pi * 4**2 * 5)  # 80 × 50 × 5 plate minus two Ø8 holes


@pytest.mark.unit  # pure function, no app
def test_plate_measurements_and_holes() -> None:
    analysis = analyze_step_bytes(read_sample("plate_two_holes.step"))

    assert analysis.source_format == "step"
    assert analysis.volume_mm3 == pytest.approx(PLATE_VOLUME, rel=1e-6)  # exact, from the B-Rep
    assert analysis.bounding_box.size == [80.0, 50.0, 5.0]
    assert analysis.hole_count == 2
    assert analysis.watertight is True
    assert analysis.warnings == []
    # Only the checks that mean something on an exact solid; all pass.
    assert [(c.code, c.status) for c in analysis.checks] == [
        ("EXCEEDS_BUILD_VOLUME", "passed"),
        ("FLOATING_PARTS", "passed"),
        ("THIN_WALLS", "passed"),
    ]


@pytest.mark.unit  # pure function, no app
def test_bracket_has_three_holes() -> None:
    assert analyze_step_bytes(read_sample("bracket.step")).hole_count == 3


@pytest.mark.unit  # pure function, no app
def test_unreadable_step_raises() -> None:
    with pytest.raises(InvalidMeshError):
        analyze_step_bytes(b"ISO-10303-21; this is not a real STEP file")


@pytest.fixture
def step_api() -> Api:
    app = create_app(Settings(app_mode="local", public_base_url="http://testserver", step_enabled=True))
    return Api(TestClient(app), app.state.services)


def test_step_file_is_analyzed_and_quoted(step_api: Api) -> None:
    file_id = step_api.upload_sample("plate_two_holes.step", ALICE)
    step_api.process()

    body = step_api.get_file(file_id).json()
    assert body["status"] == "analyzed"
    assert body["analysis"]["hole_count"] == 2

    quote_id = step_api.create_quote([file_id]).json()["quote_id"]
    step_api.process()

    quote = step_api.get_quote(quote_id).json()
    assert quote["status"] == "ready"
    assert quote["total_usd"] == pytest.approx(25.0 + PLATE_VOLUME / 1000 * 0.30, abs=0.01)
