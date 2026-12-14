import json
from pathlib import Path
import threading
import time
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from openai import APIConnectionError

from app.code_policy import CodeRejected, build_model, validate_code
from app.jobs import run_worker
from app.llm_client import Generation, GenerationError
from app.main import create_app
from app.schemas import Failure, Usage
from app.settings import Settings
from app.validation import export_model

ROOT = Path(__file__).resolve().parents[1]
CODE = (ROOT / "examples" / "plate.py").read_text(encoding="utf-8")
PARAMS = {"length":120,"width":80,"thickness":10,"hole_diameter":12}


class FakeGenerator:
    def __init__(self):
        self.contexts = []

    def generate(self, context, repair):
        self.contexts.append(context)
        base = context["current"]
        return Generation(change_mode="parameters" if base else "create",
            code="ignored in parameter mode" if base else CODE,
            parameters={**PARAMS, "hole_diameter":20 if base else 12},
            summary="只把孔径改为 20 mm" if base else "创建中心通孔板",
            feature_summary="中心圆孔矩形板", constraints=["外尺寸不变"],
            parameter_sources={key:"user" for key in PARAMS}), Usage(total_tokens=30)


def local_worker(directory, timeout, stop):
    code = (directory / "model.py").read_text(encoding="utf-8")
    params = json.loads((directory / "parameters.json").read_text(encoding="utf-8"))
    export_model(build_model(code, params), directory)
    return None


def settings(tmp_path, **kwargs):
    return Settings(api_key="test-key-never-expose", model="mock-model", runs_dir=tmp_path / "runs", **kwargs)


def wait_job(client, job_id):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        data = response.json()
        if data["status"] in {"completed", "failed"}:
            return data
        time.sleep(0.04)
    pytest.fail("Job did not finish")


def submit(client, sid, **extra):
    response = client.post(f"/api/sessions/{sid}/messages", json={"content":"生成带孔板", **extra})
    assert response.status_code == 202, response.text
    return wait_job(client, response.json()["job_id"])


def test_model_check_distinguishes_missing_config_and_unreachable_service(tmp_path):
    with patch("app.llm_client.OpenAI") as sdk:
        with TestClient(create_app(Settings(runs_dir=tmp_path / "empty"))) as client:
            assert client.post("/api/model-check").json() == {"status": "unconfigured"}
            sdk.assert_not_called()

        provider = sdk.return_value.__enter__.return_value
        with TestClient(create_app(settings(tmp_path))) as client:
            assert client.get("/api/health").json()["api_configured"] is True
            provider.models.list.side_effect = APIConnectionError(request=Mock(headers={}))
            assert client.post("/api/model-check").json() == {"status": "unreachable"}
            provider.models.list.side_effect = None
            assert client.post("/api/model-check").json() == {"status": "connected"}
            provider.chat.completions.create.assert_not_called()
            assert client.get("/api/sessions").json() == []
            provider.chat.completions.create.side_effect = APIConnectionError(request=Mock(headers={}))
            sid = client.post("/api/sessions", json={}).json()["id"]
            job = submit(client, sid)
            assert job["error"]["category"] == "api_connection"
            assert len(job["calls"]) == 1 and not job["attempts"]


def test_http_create_modify_preview_restore_and_download(tmp_path):
    generator = FakeGenerator()
    app = create_app(settings(tmp_path), generator, local_worker)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.json()["api_configured"] is True
        assert "test-key-never-expose" not in health.text
        assert client.get("/").status_code == 200
        assert client.get("/static/vendor/three.module.js").status_code == 200
        assert client.get("/.env").status_code == 404
        sid = client.post("/api/sessions", json={"title":"集成测试"}).json()["id"]
        first = submit(client, sid)
        assert first["status"] == "completed", first
        second = submit(client, sid, expected_revision=1, reference_version_ids=["v0001"])
        assert second["status"] == "completed", second
        assert second["change_mode"] == "parameters"
        detail = client.get(f"/api/sessions/{sid}/versions/v0002").json()
        assert detail["parameters"]["hole_diameter"] == 20
        assert detail["code"] == CODE
        for kind in ("step","stl","obj","code","parameters"):
            asset = client.get(f"/api/assets/{sid}/v0002/{kind}")
            assert asset.status_code == 200 and asset.content
            assert "attachment" in asset.headers["content-disposition"]
        assert client.get(f"/api/assets/{sid}/v0002/secret").status_code == 400
        restored = client.post(f"/api/sessions/{sid}/restore",json={"version_id":"v0001","expected_revision":2})
        assert restored.status_code == 200
        assert restored.json()["current_version_id"] == "v0001"
        assert len(client.get(f"/api/sessions/{sid}/versions").json()["versions"]) == 2
        assert client.post(f"/api/sessions/{sid}/messages",json={"content":"修改","expected_revision":2}).status_code == 409


def test_request_returns_202_while_generation_is_running(tmp_path):
    gate = threading.Event()
    class WaitingGenerator(FakeGenerator):
        def generate(self, context, repair):
            gate.wait(10)
            return super().generate(context, repair)
    with TestClient(create_app(settings(tmp_path), WaitingGenerator(), local_worker)) as client:
        sid = client.post("/api/sessions",json={}).json()["id"]
        response = client.post(f"/api/sessions/{sid}/messages",json={"content":"生成"})
        try:
            assert response.status_code == 202
            assert client.get("/api/health").status_code == 200
            assert client.post(f"/api/sessions/{sid}/messages",json={"content":"重复"}).status_code == 409
        finally:
            gate.set()
        result = wait_job(client, response.json()["job_id"])
        assert result["status"] == "completed", result


def test_clarification_and_api_failure_do_not_publish_versions(tmp_path):
    class Clarify:
        def generate(self, context, repair):
            return Generation(action="clarify",change_mode="create",clarification="厚度必须为正，请确认尺寸。"), Usage(total_tokens=5)
    app = create_app(settings(tmp_path), Clarify(), local_worker)
    with TestClient(app) as client:
        sid = client.post("/api/sessions",json={}).json()["id"]
        job = submit(client, sid)
        assert job["error"]["category"] == "clarification"
        assert job["calls"][0]["usage"]["total_tokens"] == 5
        assert client.get(f"/api/sessions/{sid}/versions").json()["versions"] == []


def test_retry_pipeline_stops_after_identical_geometry_errors(tmp_path):
    generator = FakeGenerator()
    failure = Failure(category="geometry",operation="union",message="Boolean failed")
    with TestClient(create_app(settings(tmp_path), generator, lambda *args: failure)) as client:
        sid = client.post("/api/sessions",json={}).json()["id"]
        job = submit(client, sid)
        assert job["status"] == "failed"
        assert job["retry_guidance"] == "stop_repeated_geometry"
        assert len(job["calls"]) == 2 and len(job["attempts"]) == 2


def test_network_error_is_not_retried_as_geometry(tmp_path):
    class NetworkError:
        def generate(self, context, repair):
            raise GenerationError(Failure(category="api_timeout",operation="generate",message="Timed out"))
    with TestClient(create_app(settings(tmp_path), NetworkError(), local_worker)) as client:
        sid = client.post("/api/sessions",json={}).json()["id"]
        job = submit(client, sid)
        assert job["error"]["category"] == "api_timeout" and len(job["calls"]) == 1
        assert not job["attempts"]


def test_cross_origin_writes_and_blank_requests_are_rejected(tmp_path):
    with TestClient(create_app(settings(tmp_path), FakeGenerator(), local_worker)) as client:
        assert client.post("/api/sessions",json={},headers={"Origin":"https://unrelated.invalid"}).status_code == 403
        sid = client.post("/api/sessions",json={}).json()["id"]
        assert client.post(f"/api/sessions/{sid}/messages",json={"content":"   "}).status_code == 422


@pytest.mark.parametrize("code",[
    "import os\ndef build(params):\n    return os.getcwd()",
    "import cadquery as cq\ndef build(params):\n    return cq.importers.importStep('private.step')",
    "import cadquery as cq\ndef build(params):\n    return params.__class__",
    "def build(params):\n    return open('secret')",
    "def build(params):\n    while True:\n        pass",
])
def test_generated_code_policy_rejects_file_and_reflection_access(code):
    with pytest.raises(CodeRejected):
        validate_code(code)


def test_real_child_process_build_and_timeout(tmp_path):
    directory = tmp_path / "attempt"
    directory.mkdir()
    (directory / "model.py").write_text(CODE,encoding="utf-8")
    (directory / "parameters.json").write_text(json.dumps(PARAMS),encoding="utf-8")
    assert run_worker(directory,30,threading.Event()) is None
    assert (directory / "validation.json").is_file()
    second = tmp_path / "slow"
    second.mkdir()
    (second / "model.py").write_text(CODE,encoding="utf-8")
    (second / "parameters.json").write_text(json.dumps(PARAMS),encoding="utf-8")
    failure = run_worker(second,0,threading.Event())
    assert failure.category == "resource_timeout"
