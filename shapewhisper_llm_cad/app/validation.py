"""Export trusted, already-built models and verify complete candidate bundles.

This module never executes generated Python. The separate worker builds the
model from the attempt's exact code and parameters before calling export_model.
"""

import hashlib
import json
import math
from pathlib import Path

from .schemas import CandidateReport, FileRecord, Geometry, Parameters

SNAPSHOT_FILES = ("model.py", "parameters.json", "model.step", "model.stl", "model.obj")


class InvalidCandidate(ValueError):
    pass


def describe_file(path: Path) -> FileRecord:
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        raise InvalidCandidate(f"Missing, empty, or linked artifact: {path.name}")
    return FileRecord(size_bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def geometry_of(shape) -> Geometry:
    if not shape.isValid():
        raise InvalidCandidate("CAD shape is invalid")
    bounds = shape.BoundingBox()
    return Geometry(
        bounds_mm=(bounds.xlen, bounds.ylen, bounds.zlen),
        volume_mm3=shape.Volume(), solid_count=len(shape.Solids()),
    )


def _same_geometry(actual: Geometry, expected: Geometry) -> None:
    if actual.solid_count != expected.solid_count:
        raise InvalidCandidate("STEP solid count differs from the built model")
    if not math.isclose(actual.volume_mm3, expected.volume_mm3, rel_tol=1e-5):
        raise InvalidCandidate("STEP volume differs from the built model")
    if any(not math.isclose(a, b, rel_tol=1e-6, abs_tol=0.01)
           for a, b in zip(actual.bounds_mm, expected.bounds_mm)):
        raise InvalidCandidate("STEP bounds differ from the built model")


def _validate_exports(directory: Path, expected: Geometry) -> None:
    import cadquery as cq
    import trimesh

    _same_geometry(geometry_of(cq.importers.importStep(str(directory / "model.step")).val()), expected)
    for name in ("model.stl", "model.obj"):
        mesh = trimesh.load_mesh(str(directory / name))
        if not isinstance(mesh, trimesh.Trimesh) or len(mesh.vertices) == 0 or len(mesh.faces) == 0:
            raise InvalidCandidate(f"Empty mesh: {name}")
        if not all(math.isfinite(float(v)) for v in mesh.vertices.flat):
            raise InvalidCandidate(f"Non-finite mesh coordinates: {name}")
        if any(not math.isclose(float(a), b, rel_tol=1e-3, abs_tol=0.1)
               for a, b in zip(mesh.extents, expected.bounds_mm)):
            raise InvalidCandidate(f"Mesh bounds differ from CAD: {name}")


def export_model(part, directory: Path) -> CandidateReport:
    """Use a newly-created attempt directory with immutable source input files."""
    import cadquery as cq
    import trimesh

    directory = Path(directory)
    for name in ("model.py", "parameters.json"):
        describe_file(directory / name)
    Parameters(values=json.loads((directory / "parameters.json").read_text(encoding="utf-8")))
    if any((directory / name).exists() for name in (*SNAPSHOT_FILES[2:], "validation.json")):
        raise InvalidCandidate("Exports already exist; use a new attempt")
    if not isinstance(part, cq.Workplane):
        raise InvalidCandidate("build(params) must return cadquery.Workplane")
    geometry = geometry_of(part.val())
    cq.exporters.export(part, str(directory / "model.step"))
    cq.exporters.export(part, str(directory / "model.stl"))
    mesh = trimesh.load_mesh(str(directory / "model.stl"))
    # OCCT can emit zero-area triangles at sphere poles. Only replace the
    # original tessellation if removing those faces yields a closed volume.
    if not mesh.is_watertight:
        keep = mesh.nondegenerate_faces()
        if not keep.all():
            cleaned = mesh.copy()
            cleaned.update_faces(keep)
            cleaned.remove_unreferenced_vertices()
            if cleaned.is_volume:
                mesh = cleaned
                mesh.export(str(directory / "model.stl"))
    mesh.export(str(directory / "model.obj"))
    _validate_exports(directory, geometry)
    report = CandidateReport(
        geometry=geometry, files={name: describe_file(directory / name) for name in SNAPSHOT_FILES},
    )
    # A report is only created after all exports and read-back checks pass.
    (directory / "validation.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return report


def verify_candidate(directory: Path) -> CandidateReport:
    directory = Path(directory)
    describe_file(directory / "validation.json")
    report = CandidateReport.model_validate_json((directory / "validation.json").read_text(encoding="utf-8"))
    if set(report.files) != set(SNAPSHOT_FILES):
        raise InvalidCandidate("Candidate must contain all five snapshot artifacts")
    for name, expected in report.files.items():
        if describe_file(directory / name) != expected:
            raise InvalidCandidate(f"Artifact changed after validation: {name}")
    _validate_exports(directory, report.geometry)
    return report
