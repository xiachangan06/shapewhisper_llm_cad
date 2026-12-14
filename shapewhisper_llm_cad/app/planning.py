"""Local routing and bounded repair policy for CAD generation."""

import re

from .schemas import Failure


BUDGETS = {"parameters": 2048, "simple": 8192, "medium": 16384, "complex": 32768}


def complexity(request: str, mode: str) -> str:
    text = request.lower()
    if mode == "parameters":
        return "parameters"
    if re.search(r"放样|截面.{0,12}偏移|弯曲|扭转|扫掠|自由曲面|样条|螺旋|曲柄|齿轮|叶轮|鞋|人物|loft|spline|sweep|helix|pump\b", text):
        return "complex"
    if mode == "auto" and re.search(r"仅[改将把调整]|只[改将把调整]|其他.*不变|其余.*不变|only change", text):
        return "parameters"
    if mode == "structure" or len(text) > 100 or re.search(
            r"阵列|加强|桶|壁厚|薄壁|支架|多孔|桌|倒角|圆角|布尔|旋转体|组合|fillet|shell|pattern", text):
        return "medium"
    return "simple"


def token_budget(level: str, stage: str, ceiling: int) -> int:
    return min(ceiling, 4096 if stage == "plan" else BUDGETS[level])


def repair_hint(failure: Failure) -> str:
    if failure.operation == "output_limit":
        return "上次输出被截断。保留指定尺寸，压缩步骤，代码控制在 100 行内，省略注释和解释，返回完整 JSON。"
    if failure.category == "protocol":
        return "按字段错误修正 JSON，检查英文键名、数值和转义，仅返回当前阶段需要的字段。"
    if failure.category == "code":
        return "修正报错行。顶层只定义 build(params)，只用允许的方法。放样用 XY 圆形轮廓的 .val() 和 cq.Solid.makeLoft(wires, ruled=False)。"
    if failure.category in {"resource_timeout", "resource_limit"}:
        return "减少不必要的截面和布尔操作，保留指定尺寸、孔数和结构。"
    if failure.category == "export":
        return "检查实体有效性，去掉退化面，返回包含单个有效 Shape 的 Workplane。"
    return "检查截面顺序、相交与布尔合并，优先修正重叠和构造顺序，保留用户指定尺寸。"
