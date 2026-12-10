"""Analyze a STEP file: size, volume, face types and holes.

Usage:
    .venv/bin/python analyze_step.py samples/plate_two_holes.step
"""

import argparse
import math
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from build123d import Face, GeomType, Shape, Vector, import_step
from OCP.BRepTools import BRepTools

# Always printed, even when the count is 0. Other types (torus, extrusion, ...) are added when present.
MAIN_FACE_TYPES = ("plane", "cylinder", "cone", "sphere", "bspline")
FULL_TURN_DEG = 359.0  # a hole's faces must cover (almost) 360° around their axis


@dataclass(frozen=True)
class CylinderFace:
    """One cylindrical face, and whether it belongs to a hole."""

    radius_mm: float
    span_deg: float  # how far the face wraps around its axis: 360 = full tube, 90 = quarter fillet
    inner: bool  # True when the surface faces its own axis (concave, like the inside of a pipe)
    is_hole: bool


@dataclass(frozen=True)
class StepReport:
    volume_mm3: float
    area_mm2: float
    bbox_mm: tuple[float, float, float]
    solid_count: int
    face_counts: dict[str, int]
    cylinders: list[CylinderFace]
    hole_count: int


class StepFileError(Exception):
    """The file can't be read or has no solid in it."""


def load_step(path: Path) -> Shape:
    """Read a STEP file. Open CASCADE converts its units to millimetres."""
    if not path.is_file():
        raise StepFileError(f"{path}: file not found")
    try:
        shape = import_step(str(path))
    except Exception as exc:  # some broken files raise; others only print an OCC parse error
        raise StepFileError(f"{path}: not a readable STEP file ({exc})") from exc
    if not shape.solids():
        raise StepFileError(f"{path}: no solids found (not a valid STEP file, or a surface-only model)")
    return shape


def count_face_types(shape: Shape) -> dict[str, int]:
    counts = Counter(face.geom_type.name.lower() for face in shape.faces())
    return {name: counts.get(name, 0) for name in MAIN_FACE_TYPES} | dict(counts)


def span_deg(face: Face) -> float:
    """Angle covered by a cylindrical face. On a cylinder the U parameter is the angle in radians."""
    u_min, u_max, _, _ = BRepTools.UVBounds_s(face.wrapped)
    return math.degrees(u_max - u_min)


def faces_axis(face: Face) -> bool:
    """True when the face's outward normal points toward the cylinder's axis.

    The outward normal points out of the material. On the inside of a hole that is
    toward the axis; on the outside of a pin or boss it is away from the axis.
    """
    axis = face.axis_of_rotation
    point = face.position_at(0.5, 0.5)
    normal = face.normal_at(point)
    to_point = point - axis.position
    radial = to_point - axis.direction * to_point.dot(axis.direction)  # from the axis out to the surface
    return normal.dot(radial) < 0


def axis_key(face: Face) -> tuple[float, ...]:
    """Identify a hole: radius plus the line its axis lies on, rounded so tiny float noise matches.

    A hole can be stored as several faces (for example two half cylinders); they share this key.
    """
    axis = face.axis_of_rotation
    direction = axis.direction.normalized()
    if next(c for c in xyz(direction) if abs(c) > 1e-9) < 0:
        direction = -direction  # +Z and -Z are the same line
    position = axis.position - direction * axis.position.dot(direction)  # point on the line closest to the origin
    return tuple(round(v, 3) for v in (face.radius, *xyz(direction), *xyz(position)))


def xyz(v: Vector) -> tuple[float, float, float]:
    return (v.X, v.Y, v.Z)


def find_holes(cylinders: list[Face]) -> set[tuple[float, ...]]:
    """Keys of inner cylinders whose faces together wrap all the way around.

    That excludes inner fillets: they face their axis, but only cover 90°.
    """
    total_span: defaultdict[tuple[float, ...], float] = defaultdict(float)
    for face in cylinders:
        if faces_axis(face):
            total_span[axis_key(face)] += span_deg(face)
    return {key for key, span in total_span.items() if span >= FULL_TURN_DEG}


def analyze_cylinders(shape: Shape) -> tuple[list[CylinderFace], int]:
    cylinders = list(shape.faces().filter_by(GeomType.CYLINDER))
    holes = find_holes(cylinders)
    report = [
        CylinderFace(
            radius_mm=face.radius,
            span_deg=span_deg(face),
            inner=faces_axis(face),
            is_hole=faces_axis(face) and axis_key(face) in holes,
        )
        for face in cylinders
    ]
    return report, len(holes)


def analyze_shape(shape: Shape) -> StepReport:
    size = shape.bounding_box().size
    cylinders, hole_count = analyze_cylinders(shape)
    return StepReport(
        volume_mm3=shape.volume,
        area_mm2=shape.area,
        bbox_mm=(size.X, size.Y, size.Z),
        solid_count=len(shape.solids()),
        face_counts=count_face_types(shape),
        cylinders=cylinders,
        hole_count=hole_count,
    )


def analyze_step(path: Path) -> StepReport:
    return analyze_shape(load_step(path))


def format_report(path: Path, report: StepReport) -> str:
    x, y, z = report.bbox_mm
    lines = [
        f"File:          {path}",
        f"Volume:        {report.volume_mm3:,.2f} mm³",
        f"Surface area:  {report.area_mm2:,.2f} mm²",
        f"Bounding box:  {x:.2f} x {y:.2f} x {z:.2f} mm",
        f"Solids:        {report.solid_count}",
        f"Faces:         {sum(report.face_counts.values())}",
        *(f"  {name:<10} {count}" for name, count in report.face_counts.items()),
        f"Cylindrical faces: {len(report.cylinders)}",
    ]
    if report.cylinders:
        lines.append("  radius mm   span   inner  hole")
        lines += [
            f"  {c.radius_mm:9.2f}  {c.span_deg:4.0f}°   {'yes' if c.inner else 'no ':<5}  {'yes' if c.is_hole else 'no'}"
            for c in report.cylinders
        ]
    lines.append(f"Holes:         {report.hole_count}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print geometry facts and holes for a STEP file.")
    parser.add_argument("step_file", type=Path, help="path to a .step / .stp file")
    args = parser.parse_args(argv)
    try:
        report = analyze_step(args.step_file)
    except StepFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(format_report(args.step_file, report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
