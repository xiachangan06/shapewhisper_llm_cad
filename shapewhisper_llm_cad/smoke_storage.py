"""Exercise storage with trusted CadQuery models, without any LLM request."""

from pathlib import Path
import json
import time

from app.schemas import Failure, utc_now
from app.storage import Storage, VersionConflict
from app.validation import export_model
from examples.plate import build

ROOT = Path(__file__).resolve().parent


def main():
    store = Storage()
    session = store.create_session("数据保存验证：带孔板")
    code = (ROOT / "examples" / "plate.py").read_text(encoding="utf-8")
    params = {"length": 120, "width": 80, "thickness": 10, "hole_diameter": 12}

    def start(request, mode, references=None):
        return store.start_job(
            session.id, request=request, provider="local", model="handwritten-plate",
            prompt_version="storage-smoke-v1", change_mode=mode,
            reference_version_ids=references,
        )

    def publish(job, values, summary):
        started = time.monotonic()
        attempt = store.begin_attempt(session.id, job.id, code=code, parameters=values)
        export_model(build(values), store.attempt_directory(session.id, job.id, attempt.number))
        return store.commit_version(
            session.id, job.id, change_summary=summary,
            feature_summary="矩形板，中心一个圆形通孔，Z 方向为板厚。",
            constraints=["板的长宽保持 120 × 80 mm", "通孔必须完全位于板内"],
            parameter_sources={name: "user" for name in values},
            elapsed_seconds=time.monotonic() - started,
        )

    v1 = publish(start("生成带孔板", "create"), params, "创建直径 12 mm 的中心通孔。")
    v2 = publish(start("只把孔径改为 20 mm", "parameters"),
                 {**params, "hole_diameter": 20}, "孔径从 12 mm 改为 20 mm。")

    failed = start("模拟尺寸冲突", "parameters")
    started = time.monotonic()
    bad = {**params, "thickness": -1}
    store.begin_attempt(session.id, failed.id, code=code, parameters=bad)
    try:
        build(bad)
    except ValueError as exc:
        failure = Failure(category="geometry", operation="build", message=str(exc))
        store.fail_attempt(session.id, failed.id, error=failure, elapsed_seconds=time.monotonic() - started)
        store.fail_job(session.id, failed.id, error=failure)
    else:
        raise AssertionError("The invalid model was unexpectedly accepted")
    assert store.get_session(session.id).current_version_id == v2.id

    pending = start("引用第一版孔径，同时保留当前其余尺寸", "parameters", [v1.id])
    context = store.get_job_context(session.id, pending.id)
    assert context["current"]["parameters"]["hole_diameter"] == 20
    assert context["history"][0]["parameters"]["hole_diameter"] == 12
    assert "code" not in context["history"][0]
    attempt = store.begin_attempt(session.id, pending.id, code=code, parameters=params)
    export_model(build(params), store.attempt_directory(session.id, pending.id, attempt.number))
    store.restore_version(session.id, v1.id)
    try:
        store.commit_version(
            session.id, pending.id, change_summary="已过期的结果", feature_summary="带孔板",
            elapsed_seconds=0,
        )
    except VersionConflict:
        store.fail_job(session.id, pending.id, error=Failure(
            category="conflict", operation="commit", message="Current version was restored during generation",
        ))
    else:
        raise AssertionError("A stale job overwrote a restored version")
    assert store.get_session(session.id).current_version_id == v1.id

    v3 = publish(start("在恢复的第一版基础上把板厚改为 12 mm", "parameters"),
                 {**params, "thickness": 12}, "从第一版分支，板厚从 10 mm 改为 12 mm。")
    assert v3.parent_version_id == v1.id
    assert [v.id for v in store.list_versions(session.id)] == [v1.id, v2.id, v3.id]
    # Reload from disk, then restore a previous version without deleting snapshots.
    reopened = Storage()
    reopened.restore_version(session.id, v2.id)
    assert reopened.get_session(session.id).current_version_id == v2.id
    assert len(reopened.list_versions(session.id)) == 3
    report = {
        "status": "passed", "checked_at_utc": utc_now(),
        "session_id": session.id, "current_version_id": v2.id,
        "version_ids": [v1.id, v2.id, v3.id],
        "session_path": f"runs/{session.id}/session.json",
        "checks": ["validated_exports", "parameter_only_edit", "failed_job_preserves_current",
                   "history_without_old_code", "stale_commit_rejected", "branch_parent",
                   "restart_readback", "restore_preserves_snapshots"],
        "api_requests": 0,
    }
    report_path = ROOT / "reports" / "storage_smoke.json"
    report_path.parent.mkdir(exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SESSION:", session.id)
    print("VERSIONS:", ", ".join(report["version_ids"]))
    print("CURRENT:", v2.id)
    print("REPORT:", report_path)
    print("STORAGE_SMOKE_OK")


if __name__ == "__main__":
    main()
