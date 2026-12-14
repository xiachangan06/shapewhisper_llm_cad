from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from app.schemas import Failure, Parameters, Usage
from app.storage import Storage, StorageError, SessionBusy, VersionConflict
from app.validation import InvalidCandidate, export_model
from examples.plate import build

ROOT = Path(__file__).resolve().parents[1]
CODE = (ROOT / "examples" / "plate.py").read_text(encoding="utf-8")
PARAMS = {"length": 120, "width": 80, "thickness": 10, "hole_diameter": 12}


@pytest.fixture(scope="module")
def valid_bundle(tmp_path_factory):
    directory = tmp_path_factory.mktemp("plate_bundle")
    (directory / "model.py").write_text(CODE, encoding="utf-8", newline="")
    (directory / "parameters.json").write_text(json.dumps(PARAMS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="")
    export_model(build(PARAMS), directory)
    return directory


@pytest.fixture
def store(tmp_path):
    return Storage(tmp_path / "runs")


def start(store, sid, mode="create", **kwargs):
    return store.start_job(sid, request="生成或修改带孔板", provider="local", model="test",
                           prompt_version="test-v1", change_mode=mode, **kwargs)


def ready(store, sid, job, bundle):
    attempt = store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)
    directory = store.attempt_directory(sid, job.id, attempt.number)
    for name in ("model.step", "model.stl", "model.obj", "validation.json"):
        shutil.copyfile(bundle / name, directory / name)
    return directory


def commit(store, sid, job):
    return store.commit_version(sid, job.id, change_summary="创建或修改中心孔。",
                                feature_summary="中心圆孔的矩形板", elapsed_seconds=0.2,
                                constraints=["孔必须完全位于板内"],
                                parameter_sources={"length": "user"},
                                usage=Usage(prompt_tokens=10, completion_tokens=20, total_tokens=30))


def publish(store, sid, bundle, mode="create"):
    job = start(store, sid, mode)
    ready(store, sid, job, bundle)
    return commit(store, sid, job)


def test_commit_and_restart_preserve_job_and_artifacts(store, valid_bundle):
    session = store.create_session("测试会话")
    version = publish(store, session.id, valid_bundle)
    reopened = Storage(store.root)
    saved = reopened.get_session(session.id)
    assert saved.current_version_id == version.id == "v0001"
    assert saved.active_job_id is None
    job = reopened.get_job(session.id, version.job_id)
    assert job.status == "completed" and job.version_id == version.id
    assert job.attempts[0].usage.total_tokens == 30
    assert job.finished_at and job.attempts[0].finished_at
    assert version.geometry.bounds_mm == (120, 80, 10)
    assert version.geometry.solid_count == 1
    assert len(list(reopened.get_asset_path(session.id, version.id, "step").parent.iterdir())) == 6
    assert reopened.list_sessions()[0].id == session.id


def test_restore_keeps_snapshots_and_branch_has_correct_parent(store, valid_bundle):
    sid = store.create_session("恢复").id
    v1 = publish(store, sid, valid_bundle)
    v2 = publish(store, sid, valid_bundle, "parameters")
    paths = list((store.root / sid / "versions").rglob("*"))
    hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}
    store.restore_version(sid, v1.id)
    assert all(hashlib.sha256(p.read_bytes()).hexdigest() == digest for p, digest in hashes.items())
    v3 = publish(store, sid, valid_bundle, "parameters")
    assert v3.parent_version_id == v1.id and v3.id == "v0003"
    assert [v.id for v in store.list_versions(sid)] == [v1.id, v2.id, v3.id]


@pytest.mark.parametrize("missing", ["model.obj", "validation.json"])
def test_incomplete_export_never_changes_current(store, valid_bundle, missing):
    sid = store.create_session("导出失败").id
    first = publish(store, sid, valid_bundle)
    job = start(store, sid, "parameters")
    directory = ready(store, sid, job, valid_bundle)
    (directory / missing).unlink()
    with pytest.raises(InvalidCandidate):
        commit(store, sid, job)
    assert store.get_session(sid).current_version_id == first.id
    assert len(store.list_versions(sid)) == 1


def test_failed_attempt_and_job_preserve_current(store, valid_bundle):
    sid = store.create_session("失败记录").id
    version = publish(store, sid, valid_bundle)
    job = start(store, sid, "parameters")
    store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)
    error = Failure(category="geometry", operation="fillet", message="Fillet failed")
    failed = store.fail_attempt(sid, job.id, error=error, elapsed_seconds=0.3)
    assert failed.status == "repairing" and failed.attempts[0].error == error
    store.fail_job(sid, job.id, error=error)
    state = Storage(store.root).get_session(sid)
    assert state.current_version_id == version.id and state.active_job_id is None


def test_two_equal_geometry_errors_stop_retries(store):
    sid = store.create_session("重复错误").id
    job = start(store, sid)
    for address in ("0x123abc", "0x456def"):
        store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)
        result = store.fail_attempt(sid, job.id, elapsed_seconds=0.1, error=Failure(
            category="geometry", operation="union", message=f"Boolean failed at {address}",
        ))
    assert result.status == "failed"
    assert result.retry_guidance == "stop_repeated_geometry"
    assert store.get_session(sid).active_job_id is None
    with pytest.raises(StorageError):
        store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)


@pytest.mark.parametrize("category,guidance", [
    ("resource_timeout", "simplify_operations_preserve_user_constraints"),
    ("api_timeout", "check_service_do_not_change_geometry"),
])
def test_timeout_categories_have_different_guidance(store, category, guidance):
    sid = store.create_session("超时").id
    job = start(store, sid)
    store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)
    result = store.fail_attempt(sid, job.id, elapsed_seconds=1, error=Failure(
        category=category, operation="execute", message="Timed out",
    ))
    assert result.retry_guidance == guidance and result.status == "repairing"


def test_attempt_limit_is_enforced(store):
    sid = store.create_session("次数限制").id
    job = start(store, sid, max_attempts=1)
    store.begin_attempt(sid, job.id, code=CODE, parameters=PARAMS)
    result = store.fail_attempt(sid, job.id, elapsed_seconds=0.1, error=Failure(
        category="geometry", operation="hole", message="Failed",
    ))
    assert result.status == "failed" and len(result.attempts) == 1


def test_history_context_contains_current_code_only(store, valid_bundle):
    sid = store.create_session("历史上下文").id
    v1 = publish(store, sid, valid_bundle)
    v2 = publish(store, sid, valid_bundle, "parameters")
    job = start(store, sid, "parameters", reference_version_ids=[v1.id])
    context = store.get_job_context(sid, job.id)
    assert context["current"]["code"] == CODE
    assert context["current"]["version_id"] == v2.id
    assert context["history"][0]["version_id"] == v1.id
    assert "code" not in context["history"][0]
    assert context["history"][0]["parameters"] == PARAMS
    assert context["history"][0]["parameter_sources"] == {"length": "user"}
    assert context["history"][0]["constraints"] == ["孔必须完全位于板内"]


def test_parameter_only_mode_rejects_code_changes(store, valid_bundle):
    sid = store.create_session("参数修改").id
    publish(store, sid, valid_bundle)
    job = start(store, sid, "parameters")
    with pytest.raises(StorageError, match="exact base code"):
        store.begin_attempt(sid, job.id, code=CODE + "\n# changed", parameters=PARAMS)
    assert store.get_job(sid, job.id).attempts == []


def test_restore_during_job_rejects_stale_commit_even_after_aba(store, valid_bundle):
    sid = store.create_session("并发恢复").id
    v1 = publish(store, sid, valid_bundle)
    v2 = publish(store, sid, valid_bundle, "parameters")
    job = start(store, sid, "parameters")
    ready(store, sid, job, valid_bundle)
    store.restore_version(sid, v1.id)
    store.restore_version(sid, v2.id)
    with pytest.raises(VersionConflict):
        commit(store, sid, job)
    assert store.get_session(sid).current_version_id == v2.id
    assert len(store.list_versions(sid)) == 2


def test_manifest_write_failure_does_not_publish_orphan(store, valid_bundle, monkeypatch):
    sid = store.create_session("写入失败").id
    v1 = publish(store, sid, valid_bundle)
    job = start(store, sid, "parameters")
    ready(store, sid, job, valid_bundle)
    original = store._write_session
    def fail_write(session):
        raise OSError("Simulated disk failure before manifest publication")
    monkeypatch.setattr(store, "_write_session", fail_write)
    with pytest.raises(OSError):
        commit(store, sid, job)
    assert store.get_session(sid).current_version_id == v1.id
    assert [v.id for v in store.list_versions(sid)] == [v1.id]
    assert (store.root / sid / "versions" / "v0002").is_dir()
    with pytest.raises(StorageError, match="not published"):
        store.get_version(sid, "v0002")
    monkeypatch.setattr(store, "_write_session", original)
    committed = commit(store, sid, job)
    assert committed.id == "v0003"
    assert [v.id for v in store.list_versions(sid)] == ["v0001", "v0003"]


def test_tampered_input_or_export_is_rejected(store, valid_bundle):
    sid = store.create_session("输入一致性").id
    job = start(store, sid)
    directory = ready(store, sid, job, valid_bundle)
    (directory / "parameters.json").write_text('{"length": 200}', encoding="utf-8")
    with pytest.raises(InvalidCandidate, match="inputs were changed"):
        commit(store, sid, job)
    assert store.get_session(sid).current_version_id is None


def test_modified_snapshot_cannot_be_restored(store, valid_bundle):
    sid = store.create_session("快照完整性").id
    version = publish(store, sid, valid_bundle)
    asset = store.get_asset_path(sid, version.id, "obj")
    asset.write_text("corrupted", encoding="utf-8")
    with pytest.raises(InvalidCandidate, match="modified"):
        store.restore_version(sid, version.id)


@pytest.mark.parametrize("session_id", ["../outside", "session_bad", "C:\\outside"])
def test_invalid_ids_cannot_escape_storage(store, session_id):
    with pytest.raises(StorageError):
        store.get_session(session_id)


def test_asset_allowlist_and_cross_session_references(store, valid_bundle):
    sid = store.create_session("会话一").id
    version = publish(store, sid, valid_bundle)
    other = store.create_session("会话二").id
    with pytest.raises(StorageError):
        store.get_asset_path(sid, version.id, "../../.env")
    with pytest.raises(StorageError):
        start(store, other, reference_version_ids=[version.id])


def test_two_store_instances_cannot_start_concurrent_jobs(store):
    sid = store.create_session("并发任务").id
    def try_start(_):
        try:
            return start(Storage(store.root), sid).id
        except SessionBusy:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_start, range(2)))
    assert sum(value is not None for value in outcomes) == 1
    assert len(store.get_session(sid).jobs) == 1


def test_negative_coordinates_allowed_but_nonfinite_and_bool_rejected():
    assert Parameters(values={"x": -10, "radius": 2}).values["x"] == -10
    for value in (float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            Parameters(values={"radius": value})


def test_transient_windows_reader_does_not_break_atomic_write(store, monkeypatch):
    import app.storage as module
    original = module.os.replace
    blocked = []
    def transient(source, target):
        if target.name == "session.json" and not blocked:
            blocked.append(True)
            raise PermissionError("Simulated transient Windows reader")
        return original(source, target)
    monkeypatch.setattr(module.os, "replace", transient)
    session = store.create_session("短暂文件占用")
    assert blocked and store.get_session(session.id).id == session.id
