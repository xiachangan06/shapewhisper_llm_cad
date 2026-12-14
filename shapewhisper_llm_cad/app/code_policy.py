"""Conservative local prototype policy, not an OS security sandbox."""

import ast
import math

ATTRIBUTES = set('''Workplane Vector Plane Location Solid Compound
box circle rect ellipse polygon polyline line lineTo moveTo move close spline
threePointArc radiusArc sagittaArc tangentArcPoint hLine vLine hLineTo vLineTo
extrude revolve loft sweep twistExtrude hole cboreHole cskHole cutBlind cutThruAll
union cut intersect combine clean add newObject val vals solids faces edges vertices
workplane transformed translate rotate mirror mirrorX mirrorY fillet chamfer shell
pushPoints rarray polarArray center tag workplaneFromTagged toPending eachpoint
makeBox makeCylinder makeSphere makeCone makeCompound makeTorus cylinder sphere cone
makeLoft wire wires
pi tau e sin cos tan asin acos atan atan2 sqrt hypot radians degrees ceil floor
exp log log10 pow fabs isclose isfinite
'''.split())
BUILTINS = {name: value for name, value in {
    "min": min, "max": max, "abs": abs, "len": len, "sum": sum, "round": round,
    "float": float, "int": int, "enumerate": enumerate, "zip": zip,
    "list": list, "tuple": tuple, "dict": dict, "bool": bool,
    "ValueError": ValueError, "AssertionError": AssertionError,
}.items()}
FORBIDDEN = {"eval", "exec", "compile", "open", "globals", "locals", "getattr",
             "setattr", "delattr", "vars", "dir", "type", "object", "input", "breakpoint", "help"}


class CodeRejected(ValueError):
    pass


def validate_code(code: str):
    if not code.strip() or len(code) > 30000:
        raise CodeRejected("代码为空或超过长度限制。")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise CodeRejected(f"Python 语法错误，第 {exc.lineno} 行。") from None
    if sum(1 for _ in ast.walk(tree)) > 3000:
        raise CodeRejected("建模代码过于复杂。")
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if len(functions) != 1 or functions[0].name != "build":
        raise CodeRejected("顶层只允许一个 build(params) 入口，请将辅助计算移入 build 内。")
    func = functions[0]
    if (len(func.args.args) != 1 or func.args.args[0].arg != "params" or func.args.defaults
            or func.args.vararg or func.args.kwarg or func.args.kwonlyargs or func.args.posonlyargs
            or func.decorator_list or func.returns or func.args.args[0].annotation):
        raise CodeRejected("建模入口必须为不带装饰器或注解的 build(params)。")
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.FunctionDef)) and not (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        ):
            raise CodeRejected("建模逻辑必须放在 build(params) 内。")
    # Support local numeric helpers such as smoothstep without accepting
    # arbitrary top-level functions, decorators or default expressions.
    helpers = [n for n in ast.walk(func) if isinstance(n, ast.FunctionDef) and n is not func]
    for helper in helpers:
        args = helper.args
        if (helper not in func.body or helper.name.startswith("_") or helper.name in FORBIDDEN
                or helper.name == "build" or helper.decorator_list or helper.returns
                or args.defaults or args.kwonlyargs or args.posonlyargs or args.vararg or args.kwarg
                or any(a.annotation or a.arg.startswith("_") or a.arg in FORBIDDEN for a in args.args)):
            raise CodeRejected("辅助函数应直接定义在 build 内，只使用普通参数。")
    appends = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append":
            if len(node.args) != 1 or node.keywords or isinstance(node.args[0], ast.Starred):
                raise CodeRejected("列表 append 只能追加单个元素。")
            appends.add(node.func)
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.ClassDef, ast.AsyncFunctionDef, ast.Lambda,
                             ast.While, ast.With, ast.Try, ast.Global, ast.Nonlocal,
                             ast.Delete, ast.Yield, ast.YieldFrom, ast.Await)):
            raise CodeRejected(f"不支持的代码结构：{type(node).__name__}。")
        if isinstance(node, ast.Import):
            if node not in tree.body or any((alias.name, alias.asname) not in {
                ("cadquery", "cq"), ("math", None), ("math", "math")
            } for alias in node.names):
                raise CodeRejected("只允许 import cadquery as cq 和 import math。")
        if isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in FORBIDDEN):
            raise CodeRejected("代码包含不支持的名称或动态操作。")
        if isinstance(node, ast.Attribute) and node.attr not in ATTRIBUTES and node not in appends:
            raise CodeRejected(f"当前建模范围不支持属性或方法：{node.attr}。")
    # Route only validated direct calls to list.append, never dispatch on CAD objects.
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.func in appends:
            node.args.insert(0, node.func.value)
            node.func = ast.copy_location(ast.Name(id="_list_append", ctx=ast.Load()), node.func)
    return tree


def build_model(code: str, parameters: dict):
    import cadquery as cq
    tree = validate_code(code)
    def limited_range(*args):
        result = range(*args)
        if len(result) > 500:
            raise ValueError("Array exceeds 500 items")
        return result
    def restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "cadquery" and not level:
            return cq
        if name == "math" and not level:
            return math
        raise ImportError("Unsupported import")
    namespace = {"__builtins__": {**BUILTINS, "range": limited_range, "__import__": restricted_import},
                 "_list_append": list.append}
    exec(compile(tree, "<cad-model>", "exec"), namespace)
    return namespace["build"](parameters)
