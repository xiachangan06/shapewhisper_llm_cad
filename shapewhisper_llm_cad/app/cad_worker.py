"""One model per child process. Never loads .env or the LLM client."""

from pathlib import Path
import json
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.code_policy import CodeRejected, build_model
from app.schemas import Parameters
from app.validation import export_model


def run(directory: Path):
    operation = "build"
    try:
        code = (directory / "model.py").read_text(encoding="utf-8")
        parameters = Parameters(values=json.loads((directory / "parameters.json").read_text(encoding="utf-8"))).values
        part = build_model(code, parameters)
        operation = "export"
        export_model(part, directory)
        result = {"ok": True}
    except Exception as exc:
        category = "code" if isinstance(exc, (CodeRejected, SyntaxError, NameError, AttributeError)) else "resource_limit" if isinstance(exc, MemoryError) else "geometry" if operation == "build" else "export"
        result = {"ok": False, "error": {
            "category": category, "operation": operation,
            "message": f"{type(exc).__name__}: {str(exc)[:1200]}",
        }}
    (directory / "worker_result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1]).resolve()))
