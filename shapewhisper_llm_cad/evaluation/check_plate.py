"""Offline check for the centered 120 x 80 x 10 mm sample plate."""

import argparse
import json
import math
from pathlib import Path

import cadquery as cq
import trimesh


ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_step(path, diameter):
    """Compare with the stated design, independently of generated parameters."""
    require(0 < diameter < 80, "Expected diameter must be between 0 and 80 mm")
    shape = cq.importers.importStep(str(path)).val()
    require(shape.isValid() and len(shape.Solids()) == 1, "Expected one valid solid")
    b = shape.BoundingBox()
    limits = (b.xmin, b.xmax, b.ymin, b.ymax, b.zmin, b.zmax)
    require(all(abs(a - e) <= 0.1 for a, e in zip(limits, (-60, 60, -40, 40, -5, 5))),
            f"Unexpected plate bounds in mm: {limits}")
    circles = sorted((e for e in shape.Edges() if e.geomType() == "CIRCLE"),
                     key=lambda edge: edge.arcCenter().z)
    require(len(circles) == 2, "Expected two circular rims, one per side")
    for edge, z in zip(circles, (-5, 5)):
        center = edge.arcCenter()
        require(math.hypot(center.x, center.y) <= 0.1 and abs(center.z - z) <= 0.1,
                f"Unexpected rim center: {center.toTuple()}")
        require(abs(2 * edge.radius() - diameter) <= 0.1 and edge.IsClosed(),
                f"Expected a full circle of diameter {diameter}, got {2 * edge.radius()}")
    expected = 120 * 80 * 10 - math.pi * (diameter / 2) ** 2 * 10
    actual = shape.Volume()
    tolerance = max(1, 0.0001 * expected)
    require(abs(actual - expected) <= tolerance, f"Unexpected volume: {actual}")
    # Two offset or blind holes could fool simpler volume checks.
    block = cq.Solid.makeBox(120, 80, 10, (-60, -40, -5))
    bore = cq.Solid.makeCylinder(diameter / 2, 12, (0, 0, -6))
    reference = block.cut(bore)
    difference = shape.cut(reference).Volume() + reference.cut(shape).Volume()
    require(difference <= tolerance, f"Symmetric difference: {difference:.6f} mm^3")
    print(f"PASS  D={2 * circles[0].radius():g} mm  STEP={actual:.3f} mm^3  "
          f"expected={expected:.3f}  symmetric_diff={difference:.6f} mm^3")
    return actual


def check_replay():
    report = json.loads((ROOT / "reports/web_live_smoke.json").read_text(encoding="utf-8"))
    versions = ROOT / "runs" / report["session_id"] / "versions"
    original = (versions / "v0001/model.py").read_bytes()
    for version, diameter in (("v0001", 12), ("v0002", 20), ("v0003", 30)):
        folder = versions / version
        print(version, flush=True)
        require((folder / "model.py").read_bytes() == original, "Model code changed")
        actual = check_step(folder / "model.step", diameter)
        mesh = trimesh.load_mesh(str(folder / "model.stl"))
        require(mesh.is_volume and len(mesh.faces) > 0, "Expected closed oriented STL")
        print(f"      STL={mesh.volume:.3f} mm^3  triangles={len(mesh.faces)}  "
              f"STL-STEP={mesh.volume - actual:+.3f} mm^3")
    print("PASS  All three model.py files are identical.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", type=Path, help="Check one downloaded STEP file")
    parser.add_argument("--diameter", type=float, help="Expected hole diameter in mm")
    args = parser.parse_args()
    if (args.step is None) != (args.diameter is None):
        parser.error("Supply both --step and --diameter, or neither for the saved demo.")
    try:
        if args.step is None:
            check_replay()
        else:
            check_step(args.step, args.diameter)
    except (ValueError, OSError) as error:
        raise SystemExit(f"FAIL  {error}") from error
