"""Create independent, offline examples for the graphics workbench."""
import time
from pathlib import Path

from app.code_policy import build_model
from app.storage import Storage
from app.validation import export_model


def example(name, module, params, steps, bounds):
    code = (Path(__file__).parent / "examples" / (module + ".py")).read_text(encoding="utf-8")
    store = Storage()
    session = store.create_session(name)
    print(session.id)
    for i, (changes, request, summary) in enumerate(steps):
        params.update(changes)
        t = time.monotonic()
        part = build_model(code, params)
        shape = part.val()
        box = shape.BoundingBox()
        assert shape.isValid() and len(shape.Solids()) == 1
        assert all(abs(a - b) < 0.01 for a, b in zip((box.xlen, box.ylen, box.zlen), bounds))
        job = store.start_job(session.id, request=request, provider="local", model="example-" + module,
                              prompt_version="graphics-offline", change_mode="parameters" if i else "create")
        attempt = store.begin_attempt(session.id, job.id, code=code, parameters=params)
        export_model(part, store.attempt_directory(session.id, job.id, attempt.number))
        version = store.commit_version(session.id, job.id, change_summary=summary, feature_summary=name,
                                       parameter_sources={k:"user" for k in params},
                                       elapsed_seconds=time.monotonic()-t)
        print(version.id, version.geometry.bounds_mm, version.geometry.volume_mm3)


def santa_hat():
    example("圣诞帽 · 完整球顶（本地示例）", "santa_hat",
            dict(brim_diameter=170, brim_height=20, cone_height=172, base_diameter=150, ball_radius=18), [
        ({}, "创建实心圣诞帽。帽檐直径 170、高 20。帽身从 Z=18 渐缩到 Z=190，直径从 150 变到 12。球心 (0, 0, 190)，半径 18。单位 mm。",
         "用完整球体和圆台、帽檐做布尔并集，保留 2 mm 重叠。"),
    ], (170, 170, 208))


if __name__ == "__main__":
    santa_hat()
    example("中心通孔板 · 网格与测量", "plate", dict(length=120,width=80,thickness=10), [
        ({"hole_diameter":12}, "制作 120 × 80 × 10 mm 的矩形板，中心开直径 12 mm 的通孔。", "中心通孔直径 12 mm，孔轴沿 Z 方向。"),
        ({"hole_diameter":20}, "只把孔径扩大到 20 mm，保留其他尺寸。", "孔径从 12 增至 20 mm，板厚与外尺寸保持不变。"),
    ], (120,80,10))
    example("圆台收纳桶 · 剖切与对比", "bin_profile",
            dict(height=300,bottom_diameter=200,top_diameter=260,bottom_thickness=5,
                 rim_height=10,rim_diameter=270), [
        ({"wall_thickness":3}, "建一个敞口圆台桶，高 300 mm，底径 200 mm，顶径 260 mm，壁厚 3 mm，底厚 5 mm。桶口加一圈高 10 mm、外径 270 mm 的加强环。", "沿 Z 轴旋转闭合截面，得到带加强环的薄壁桶身。"),
        ({"wall_thickness":5}, "保持外轮廓不变，把侧壁向内加厚到 5 mm。", "侧壁径向厚度由 3 增至 5 mm，底厚保持 5 mm。"),
    ], (270,270,300))
