import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import llm_client, settings as settings_module
from app.llm_client import LLMClient, GenerationError
from app.main import create_app
from app.prompts import SYSTEM_PROMPT
from app.settings import Settings
from test_web import wait_job


def valid_plan(**changes):
    plan = dict(
        action="build", change_mode="create", parameters={"size": 20},
        code='import cadquery as cq\ndef build(params):\n    return cq.Workplane("XY").box(params["size"], 20, 20)\n',
        summary="Cube", feature_summary="Solid cube",
        constraints=[], parameter_sources={"size": "user"},
    )
    plan.update(changes)
    return json.dumps(plan)


def install_response(monkeypatch, content, reason="stop", no_choices=False):
    requests = []
    response = SimpleNamespace(
        choices=[] if no_choices else [SimpleNamespace(
            finish_reason=reason, message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=8192 if reason == "length" else 200,
                              total_tokens=8292 if reason == "length" else 300),
    )
    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def create(self, **kwargs):
            requests.append(kwargs)
            return response
    monkeypatch.setattr(llm_client, "OpenAI", FakeClient)
    return requests


def test_deepseek_requests_json_and_reserves_budget_for_final_answer(monkeypatch):
    requests = install_response(monkeypatch, valid_plan())
    plan, usage = LLMClient(Settings(api_key="local-test")).generate({"request": "cube"})
    assert plan.parameters == {"size": 20}
    assert usage.total_tokens == 300
    assert requests[0]["response_format"] == {"type": "json_object"}
    assert requests[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert requests[0]["max_tokens"] == 32768


@pytest.mark.parametrize("base_url,model", [
    ("https://other.example/v1", "deepseek-flash"),
    ("https://api.deepseek.com.other.example", "deepseek-flash"),
    ("https://api.deepseek.com", "custom-model"),
])
def test_provider_specific_options_do_not_leak(monkeypatch, base_url, model):
    requests = install_response(monkeypatch, valid_plan())
    LLMClient(Settings(base_url=base_url, model=model)).generate({})
    assert "extra_body" not in requests[0]
    assert "response_format" not in requests[0]


def test_explicit_thinking_and_output_limit_settings(monkeypatch):
    requests = install_response(monkeypatch, valid_plan())
    LLMClient(Settings(deepseek_thinking="enabled", llm_max_tokens=16384)).generate({})
    assert requests[0]["extra_body"]["thinking"]["type"] == "enabled"
    assert requests[0]["max_tokens"] == 16384


@pytest.mark.parametrize("content", [None, "", '{"code":"unfinished', valid_plan()])
def test_length_finish_reason_is_reported_before_parsing(monkeypatch, content):
    install_response(monkeypatch, content, reason="length")
    with pytest.raises(GenerationError) as caught:
        LLMClient(Settings()).generate({})
    assert caught.value.failure.operation == "output_limit"
    assert "32768" in caught.value.failure.message
    assert caught.value.usage.completion_tokens == 8192


@pytest.mark.parametrize("language", ["json", "JSON", ""])
def test_whole_response_json_fences_are_accepted(monkeypatch, language):
    fence = chr(96) * 3
    install_response(monkeypatch, fence + language + "\n" + valid_plan() + "\n" + fence)
    plan, _ = LLMClient(Settings()).generate({})
    assert plan.parameters["size"] == 20


@pytest.mark.parametrize("content,reason,operation", [
    ("not-json private-value", "stop", "json_syntax"),
    ("", "stop", "empty_response"),
    (" " * 10, "stop", "empty_response"),
    (None, "content_filter", "content_filter"),
    ("x" * 60001, "stop", "response_size"),
    (valid_plan(parameters={"size": "private-value"}), "stop", "schema"),
    (valid_plan(parameters={"size": True}), "stop", "schema"),
    (valid_plan(code=""), "stop", "schema"),
    (valid_plan(summary=""), "stop", "schema"),
    (valid_plan(parameter_sources={"missing": "default"}), "stop", "schema"),
])
def test_diagnostics_distinguish_errors_without_echoing_values(monkeypatch, content, reason, operation):
    install_response(monkeypatch, content, reason)
    with pytest.raises(GenerationError) as caught:
        LLMClient(Settings()).generate({})
    assert caught.value.failure.operation == operation
    assert "private-value" not in caught.value.failure.message


def test_empty_choices(monkeypatch):
    install_response(monkeypatch, None, no_choices=True)
    with pytest.raises(GenerationError) as caught:
        LLMClient(Settings()).generate({})
    assert caught.value.failure.operation == "empty_response"


def test_parameter_only_edit_can_omit_code(monkeypatch):
    install_response(monkeypatch, valid_plan(change_mode="parameters", code=""))
    plan, _ = LLMClient(Settings()).generate({})
    assert plan.change_mode == "parameters"


def test_clarification_can_omit_geometry_fields(monkeypatch):
    install_response(monkeypatch, json.dumps(dict(
        action="clarify", change_mode="create", clarification="Which size?")))
    plan, _ = LLMClient(Settings()).generate({})
    assert plan.action == "clarify"


def test_truncation_does_not_retry_with_the_same_budget_or_start_cad(monkeypatch, tmp_path):
    requests = install_response(monkeypatch, "", reason="length")
    config = Settings(api_key="local-test", runs_dir=tmp_path / "runs", llm_max_tokens=8192)
    def unexpected_worker(*args):
        pytest.fail("Truncated model output must never reach CAD execution")
    with TestClient(create_app(config, worker=unexpected_worker)) as client:
        sid = client.post("/api/sessions", json={}).json()["id"]
        response = client.post(f"/api/sessions/{sid}/messages", json={"content": "bend the hat"})
        job = wait_job(client, response.json()["job_id"])
        assert job["status"] == "failed"
        assert job["error"]["operation"] == "output_limit"
        assert len(requests) == 1 and len(job["calls"]) == 1
        assert job["attempts"] == []
        assert client.get(f"/api/sessions/{sid}/versions").json()["versions"] == []


@pytest.mark.parametrize("value", ["0", "65537", "bad"])
def test_invalid_token_config_is_rejected(monkeypatch, value):
    monkeypatch.setattr(settings_module, "dotenv_values", lambda *a, **k: {})
    monkeypatch.setenv("LLM_MAX_TOKENS", value)
    with pytest.raises(ValueError):
        Settings.load()


def test_thinking_config_is_validated(monkeypatch):
    monkeypatch.setattr(settings_module, "dotenv_values", lambda *a, **k: {})
    monkeypatch.setenv("LLM_MAX_TOKENS", "16384")
    monkeypatch.setenv("DEEPSEEK_THINKING", "enabled")
    config = Settings.load()
    assert config.llm_max_tokens == 16384 and config.deepseek_thinking == "enabled"
    monkeypatch.setenv("DEEPSEEK_THINKING", "maybe")
    with pytest.raises(ValueError, match="DEEPSEEK_THINKING"):
        Settings.load()


def test_prompt_contains_a_parseable_complete_json_example(monkeypatch):
    install_response(monkeypatch, SYSTEM_PROMPT.rsplit("\n", 1)[1])
    plan, _ = LLMClient(Settings()).generate({})
    assert plan.action == "build" and "def build(params)" in plan.code
