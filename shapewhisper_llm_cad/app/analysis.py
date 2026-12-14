"""Read-only analysis of published STEP shapes, cached independently of snapshots."""
from base64 import b64encode
from functools import lru_cache
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from fastapi import APIRouter, HTTPException, Response

from .storage import Storage

# 网格滑块的六档角度容差，单位为弧度。数值越小，曲面通常需要越多三角形来近似。
# STEP 保存实体的边界几何，STL 供浏览器绘制。调整网格精度时只重新生成 STL，设计尺寸不变。
ANGLES = (0.8, 0.4, 0.2, 0.1, 0.05, 0.025)
_lock = Lock()


def _read(path):
    import cadquery as cq
    part = cq.importers.importStep(str(path))
    shapes = part.vals()
    shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    if not shape.isValid() or not shape.Solids():
        raise ValueError("Invalid solid")
    return shape


def _stl(shape, angle):
    # 保持 tolerance 参数不变，只调 angularTolerance，让演示时可以单独观察角度容差的影响。
    # 直径 20 mm 的通孔板，0.1 → 0.05 rad 时，三角形从 520 增至 1024。
    # 体积差由前端 geometry.js 算得，约从 +1.30 降至 +0.33 mm³。这是该模型的实测结果。
    with TemporaryDirectory() as directory:
        target = Path(directory) / "view.stl"
        if not shape.exportStl(str(target), tolerance=0.1, angularTolerance=angle):
            raise ValueError("Cannot triangulate")
        return target.read_bytes()


# 按文件路径、内容摘要和角度缓存结果。未命中时重新读取 STEP，避免沿用上一次更细的剖分。
@lru_cache(maxsize=10)
def _remesh(step, digest, angle):
    return _stl(_read(step), angle)


# 版本对比直接在 CAD 实体上做集合运算。两个版本要在同一个坐标系里比较。
# 旧版 A 减新版 B 得到被移除的材料（红），B 减 A 得到新增材料（绿），交集是共有材料（灰）。
# 如果孔径相同、孔心平移且孔仍在板内，总体积不变，但红绿两块能显示孔的位置变化。
@lru_cache(maxsize=4)
def _difference(base, target, base_hash, target_hash):
    a, b = _read(base), _read(target)
    # 厚 10 mm 的板，孔径 12 → 20 mm。旧版多出来的是一圈材料，外半径 10，内半径 6。
    # 预测移除量 π×(10²−6²)×10 = 640π ≈ 2010.62 mm³，新增量为 0。对照「仅显示变化区域」。
    regions = {"removed": a.cut(b), "added": b.cut(a), "common": a.intersect(b)}
    result = {}
    for name, shape in regions.items():
        if not shape.Solids():
            result[name] = {"volume": 0, "stl": None}
            continue
        # 先用几何内核计算这块材料的体积，再转为 STL 交给 viewer.js 着色。显示精度不参与差集计算。
        volume = shape.Volume()
        if not shape.isValid() or not math.isfinite(volume) or volume <= 0:
            raise ValueError("Invalid difference")
        result[name] = {"volume": volume, "stl": b64encode(_stl(shape, 0.1)).decode("ascii")}
    # 用体积守恒检查布尔结果。旧体积≈移除量+共有量，新体积≈新增量+共有量。
    # 浮点运算有舍入误差，所以用 isclose 留出容差。两项都成立才返回结果供前端展示。
    for shape, name in ((a, "removed"), (b, "added")):
        total = result[name]["volume"] + result["common"]["volume"]
        if not math.isclose(shape.Volume(), total, rel_tol=1e-5, abs_tol=1e-6):
            raise ValueError("Inconsistent volume")
    return result


def analysis_router(store: Storage):
    router = APIRouter(prefix="/api/sessions/{sid}/versions/{vid}")

    def step(sid, vid):
        path = store.get_asset_path(sid, vid, "step")
        return path, store.get_version(sid, vid).files["model.step"].sha256

    @router.get("/mesh")
    def mesh(sid: str, vid: str, angle: float):
        if angle not in ANGLES:
            raise HTTPException(422, "请选择列表中的角度容差。")
        path, digest = step(sid, vid)
        try:
            with _lock:
                data = _remesh(path, digest, angle)
        except Exception as exc:
            raise HTTPException(422, "重新剖分失败，请检查实体或切换精度。") from exc
        return Response(data, media_type="model/stl", headers={
            "Content-Disposition": f'attachment; filename="{vid}-{angle}.stl"',
            "Cache-Control": "private, max-age=3600",
        })

    @router.get("/difference/{base}")
    def difference(sid: str, vid: str, base: str):
        if vid == base:
            raise HTTPException(422, "请选择不同的版本。")
        old, old_hash = step(sid, base)
        new, new_hash = step(sid, vid)
        try:
            with _lock:
                regions = _difference(old, new, old_hash, new_hash)
        except Exception as exc:
            raise HTTPException(422, "这两个实体无法可靠地进行布尔对比，请检查实体是否有重叠零件。") from exc
        return {"base": base, "target": vid, "regions": regions}

    return router
