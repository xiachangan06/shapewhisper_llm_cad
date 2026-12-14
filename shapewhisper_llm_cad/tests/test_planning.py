"""Exercise actual HTTP orchestration with deterministic provider responses."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.code_policy import build_model, CodeRejected, validate_code
from app.main import create_app
from app.settings import Settings
from app.planning import complexity, token_budget
from test_web import local_worker, wait_job


LOFT = """import cadquery as cq

def build(params):
    def smoothstep(t):
        return t*t*(3-2*t)
    wires = []
    for i in range(7):
        t = i / 6
        x = params['tip_x'] * smoothstep(t)
        wires.append(cq.Workplane("XY", origin=(x,0,t*60)).circle(20-12*t).val())
    return cq.Workplane("XY").add(cq.Solid.makeLoft(wires, ruled=False))
"""
DESIGN = dict(change_mode="create", parameters={"tip_x":20},
              summary="弯曲圆台", feature_summary="截面放样",
              steps=[dict(title="截面",detail="按高度缩小半径"),dict(title="放样",detail="平滑连接截面")],
              sections=[[0,0,0,20],[10,0,30,14],[20,0,60,8]])


def response(payload, reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=reason,
                                 message=SimpleNamespace(content=json.dumps(payload)))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=200, total_tokens=300))


def run_job(tmp_path, responses, text="圆截面平滑放样", **options):
    config = Settings(api_key="mock", runs_dir=tmp_path / "runs", **options)
    with patch("app.llm_client.OpenAI") as sdk, TestClient(create_app(config, worker=local_worker)) as client:
        completions = sdk.return_value.__enter__.return_value.chat.completions.create
        completions.side_effect = responses
        sid = client.post("/api/sessions",json={}).json()["id"]
        jid = client.post(f"/api/sessions/{sid}/messages",json={"content": text}).json()["job_id"]
        job = wait_job(client, jid)
        assert client.get(f"/api/sessions/{sid}").json()["jobs"][jid]["geometry_plan"] == job["geometry_plan"]
        return job, [c.kwargs for c in completions.call_args_list]


def test_plan_then_code_with_real_loft_and_same_parameters(tmp_path):
    job, calls = run_job(tmp_path, [response(DESIGN),response({"code":LOFT})], max_repairs=0)
    assert job["status"] == "completed", job
    assert [c["max_tokens"] for c in calls] == [4096,32768]
    assert [c["stage"] for c in job["calls"]] == ["plan","code"]
    assert job["geometry_plan"]["sections"] == DESIGN["sections"]
    context = json.loads(calls[1]["messages"][1]["content"])["context"]
    assert context["geometry_plan"] == job["geometry_plan"]
    assert len(job["attempts"]) == 1


def test_truncation_expands_budget_only_once(tmp_path):
    job, calls = run_job(tmp_path,[response({}, "length")]*3,text="薄壁圆桶")
    assert [c["max_tokens"] for c in calls] == [16384,32768]
    assert "截断" in calls[1]["messages"][1]["content"]
    assert job["error"]["operation"] == "output_limit" and not job["attempts"]


def test_invalid_plan_never_reaches_code_and_repeated_protocol_stops(tmp_path):
    job, calls = run_job(tmp_path,[response({**DESIGN,"sections":[[0,0,0,-1]]})]*4)
    assert len(calls) == 2 and job["error"]["operation"] == "schema"
    assert not job["attempts"] and not job["geometry_plan"]


def test_repeat_code_error_stops_without_rerunning_plan(tmp_path):
    job, calls = run_job(tmp_path,[response(DESIGN)]+[response({"code":"def bad(): pass"})]*3)
    assert job["retry_guidance"] == "stop_repeated_code"
    assert [c["stage"] for c in job["calls"]] == ["plan","code","code"]
    assert "build(params)" in calls[2]["messages"][1]["content"]
    assert job["geometry_plan"] and job["version_id"] is None


def test_clarification_stops_at_planning(tmp_path):
    job, calls = run_job(tmp_path,[response(dict(action="clarify",change_mode="create",clarification="是否接受简化轮廓？"))],text="生成一双鞋")
    assert job["error"]["category"] == "clarification"
    assert len(calls) == 1 and not job["attempts"]


def test_inherited_labels_do_not_reject_valid_model_parameters():
    from app.llm_client import _parse_plan
    current = {"parameters":{"r":18}, "parameter_sources":{"r":"user"}}
    data = {**DESIGN,"parameters":{"r":18,"x":60,"z":170},
            "parameter_sources":{"r":"inherited","x":"user","z":"calculated"}}
    plan = _parse_plan(json.dumps(data),current)
    assert plan.parameter_sources == {"r":"user","x":"user"}
    assert plan.parameters["z"] == 170


def test_append_only_on_lists_and_helpers_limited_to_build():
    with pytest.raises(TypeError):
        build_model("def build(params):\n    params.append(1)",{})
    with pytest.raises(CodeRejected):
        validate_code("def build(params):\n    def helper(x):\n        return open(x)\n    return helper(1)")
    with pytest.raises(CodeRejected):
        validate_code("def helper(x): return x\ndef build(params): return helper(1)")


def test_routing_respects_user_mode_and_provider_ceiling():
    assert complexity("将弯曲帽尖的 X 改为 50", "parameters") == "parameters"
    assert complexity("仅将孔径改为 12，其他尺寸不变", "auto") == "parameters"
    assert complexity("沿 Z 轴平滑放样", "structure") == "complex"
    assert complexity("创建一个直径 20 mm 的球", "create") == "simple"
    assert token_budget("parameters","direct",32768) == 2048
    assert token_budget("simple","direct",32768) == 8192
    assert token_budget("complex","code",16000) == 16000


def test_spherical_poles_do_not_leave_degenerate_faces_in_export(tmp_path):
    import trimesh
    from app.validation import export_model
    code = 'import cadquery as cq\ndef build(params):\n    return cq.Workplane("XY").sphere(params["r"])'
    (tmp_path / "model.py").write_text(code, encoding="utf-8")
    (tmp_path / "parameters.json").write_text('{"r": 18}', encoding="utf-8")
    export_model(build_model(code, {"r": 18}), tmp_path)
    for kind in ("stl","obj"):
        mesh = trimesh.load_mesh(str(tmp_path / ("model." + kind)))
        assert mesh.is_volume and mesh.nondegenerate_faces().all()
