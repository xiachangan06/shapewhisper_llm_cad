from pathlib import Path
import math

import cadquery as cq
import trimesh

out_dir = Path(__file__).resolve().parent / "output" / "smoke"
out_dir.mkdir(parents=True, exist_ok=True)

# 120 x 80 x 10 mm 的板，中心开直径 12 mm 的通孔。
part = (
    cq.Workplane("XY")
    .box(120, 80, 10)
    .faces(">Z")
    .workplane()
    .hole(12)
)
shape = part.val()
assert shape.isValid(), "Invalid CAD shape"
assert shape.Volume() > 0, "Empty CAD shape"

bounds = shape.BoundingBox()
for actual, expected in zip(
    (bounds.xlen, bounds.ylen, bounds.zlen), (120, 80, 10)
):
    assert math.isclose(actual, expected, abs_tol=0.01)

step_path = out_dir / "plate.step"
stl_path = out_dir / "plate.stl"
obj_path = out_dir / "plate.obj"
cq.exporters.export(part, str(step_path))
cq.exporters.export(part, str(stl_path))

restored = cq.importers.importStep(str(step_path)).val()
assert restored.isValid(), "STEP round-trip failed"
assert math.isclose(restored.Volume(), shape.Volume(), rel_tol=1e-5)

mesh = trimesh.load_mesh(str(stl_path))
assert len(mesh.vertices) > 0 and len(mesh.faces) > 0
mesh.export(str(obj_path))
for path in (step_path, stl_path, obj_path):
    assert path.is_file() and path.stat().st_size > 0
    print(path)
print("CAD_SMOKE_OK")
