"""File-backed sessions with immutable snapshots and one atomic commit point.

session.json is authoritative for job states, visible versions, and the current
version. Files left behind by an interrupted write are never auto-published.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4

from .schemas import (
    AttemptRecord, Failure, GeometryPlan, JobRecord, LLMCall, Parameters, SessionRecord, Usage,
    VersionRecord, utc_now,
)
from .validation import SNAPSHOT_FILES, InvalidCandidate, describe_file, verify_candidate

DEFAULT_RUNS_DIR = Path(__file__).resolve().parents[1] / "runs"
ASSET_NAMES = {
    "code": "model.py", "parameters": "parameters.json", "step": "model.step",
    "stl": "model.stl", "obj": "model.obj",
}


class StorageError(ValueError):
    pass


class SessionBusy(StorageError):
    pass


class VersionConflict(StorageError):
    pass


def _json_bytes(data) -> bytes:
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json")
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def _atomic_json(path: Path, data) -> None:
    # Keep the temporary sibling short on deeply nested Windows paths.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(_json_bytes(data))
            stream.flush()
            os.fsync(stream.fileno())
        deadline = time.monotonic() + 3
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows readers/scanners may briefly hold a file without delete sharing.
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        if temporary.exists():
            temporary.unlink()


class Storage:
    def __init__(self, root: Path | str = DEFAULT_RUNS_DIR):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts)
        if not path.resolve().is_relative_to(self.root):
            raise StorageError("Path escapes the storage root")
        # Reject links/junctions even if they happen to point elsewhere in runs/.
        cursor = self.root
        for part in path.relative_to(self.root).parts:
            cursor = cursor / part
            if cursor.is_symlink() or (cursor.exists() and cursor.resolve() != cursor.absolute()):
                raise StorageError("Linked storage paths are not supported")
        return path

    @staticmethod
    def _check_id(value: str, kind: str) -> None:
        pattern = r"v[0-9]{4,}" if kind == "version" else rf"{kind}_[a-f0-9]{{32}}"
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise StorageError(f"Invalid {kind} ID")

    def _session_dir(self, session_id: str) -> Path:
        self._check_id(session_id, "session")
        path = self._path(session_id)
        if not path.is_dir():
            raise StorageError("Session does not exist")
        return path

    @contextmanager
    def _lock(self, session_id: str):
        self._session_dir(session_id)
        path = self._path(session_id, ".lock")
        with path.open("a+b") as stream:
            # Windows can lock a byte past EOF. Writing a placeholder before
            # acquiring the lock races with a simultaneous first submission.
            stream.seek(0)
            deadline = time.monotonic() + 5
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise SessionBusy("Another operation is updating this session") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def _write_session(self, session: SessionRecord) -> None:
        session.updated_at = utc_now()
        _atomic_json(self._path(session.id, "session.json"), session)

    def create_session(self, title: str) -> SessionRecord:
        session = SessionRecord(id=f"session_{uuid4().hex}", title=title)
        directory = self._path(session.id)
        directory.mkdir()
        (directory / "jobs").mkdir()
        (directory / "versions").mkdir()
        self._write_session(session)
        return session

    def get_session(self, session_id: str) -> SessionRecord:
        self._session_dir(session_id)
        session = SessionRecord.model_validate_json(self._path(session_id, "session.json").read_text(encoding="utf-8"))
        if session.id != session_id:
            raise StorageError("Session ID does not match its directory")
        return session

    def list_sessions(self) -> list[SessionRecord]:
        return [self.get_session(path.name) for path in sorted(self.root.glob("session_*"))
                if re.fullmatch(r"session_[a-f0-9]{32}", path.name)
                and (path / "session.json").is_file()]

    def get_job(self, session_id: str, job_id: str) -> JobRecord:
        self._check_id(job_id, "job")
        session = self.get_session(session_id)
        if job_id not in session.jobs:
            raise StorageError("Job does not belong to this session")
        return session.jobs[job_id]

    def _active_job(self, session: SessionRecord, job_id: str) -> JobRecord:
        self._check_id(job_id, "job")
        if session.active_job_id != job_id or job_id not in session.jobs:
            raise StorageError("Job is not active in this session")
        return session.jobs[job_id]

    def start_job(self, session_id: str, *, request: str, provider: str,
                  model: str, prompt_version: str, change_mode: str,
                  reference_version_ids: list[str] | None = None,
                  max_attempts: int = 3, expected_revision: int | None = None) -> JobRecord:
        with self._lock(session_id):
            session = self.get_session(session_id)
            if session.active_job_id:
                raise SessionBusy("This session already has an active job")
            if expected_revision is not None and session.revision != expected_revision:
                raise VersionConflict("Session changed; refresh before submitting")
            if change_mode in {"parameters", "structure"} and not session.current_version_id:
                raise StorageError("Editing requires a successful base version")
            references = list(dict.fromkeys(reference_version_ids or []))
            for reference in references:
                self.get_version(session_id, reference)
            job = JobRecord(
                id=f"job_{uuid4().hex}", request=request, provider=provider, model=model,
                prompt_version=prompt_version, change_mode=change_mode,
                base_version_id=session.current_version_id, base_revision=session.revision,
                reference_version_ids=references, max_attempts=max_attempts,
            )
            if session.title == "未命名设计" and not session.jobs:
                session.title = request.strip()[:28] or "未命名设计"
            directory = self._path(session_id, "jobs", job.id)
            directory.mkdir()
            (directory / "attempts").mkdir()
            _atomic_json(directory / "request.json", job)
            session.jobs[job.id] = job
            session.active_job_id = job.id
            self._write_session(session)
            return job

    def set_phase(self, session_id: str, job_id: str, phase: str) -> None:
        if phase not in {"generating", "validating", "repairing"}:
            raise StorageError("Invalid job phase")
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            job.status = phase
            self._write_session(session)

    def start_call(self, session_id: str, job_id: str, *, stage: str, budget: int,
                   complexity: str, max_calls: int, hint: str | None) -> None:
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            job.complexity = complexity
            job.max_calls = max_calls
            job.active_stage = stage
            job.active_budget = budget
            job.active_hint = hint
            job.status = "repairing" if hint else "generating"
            self._write_session(session)

    def record_call(self, session_id: str, job_id: str, call: LLMCall,
                    plan: GeometryPlan | None = None) -> None:
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            job.calls.append(call)
            if plan is not None:
                job.geometry_plan = plan
            job.active_stage = job.active_budget = job.active_hint = None
            self._write_session(session)

    def select_change_mode(self, session_id: str, job_id: str, mode: str) -> None:
        if mode not in {"create", "parameters", "structure"}:
            raise StorageError("Invalid change mode")
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            if job.change_mode != "auto" and job.change_mode != mode:
                raise StorageError("The requested change mode cannot be overridden")
            if job.attempts:
                raise StorageError("Cannot change mode after execution started")
            if not job.base_version_id and mode != "create":
                raise StorageError("A first model must use create mode")
            if job.base_version_id and mode == "create":
                raise StorageError("Use structure mode when replacing an existing model")
            job.change_mode = mode
            self._write_session(session)

    def begin_attempt(self, session_id: str, job_id: str, *, code: str,
                      parameters: dict) -> AttemptRecord:
        params = Parameters(values=parameters).values
        if not isinstance(code, str) or not code.strip() or len(code) > 100000:
            raise StorageError("Code must contain 1 to 100000 characters")
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            if job.change_mode == "auto":
                raise StorageError("Select a concrete change mode before executing")
            if len(job.attempts) >= job.max_attempts:
                raise StorageError("Attempt limit reached")
            if job.attempts and job.attempts[-1].status == "running":
                raise SessionBusy("Previous attempt is still running")
            if job.change_mode == "parameters":
                original = self.get_asset_path(session_id, job.base_version_id, "code").read_text(encoding="utf-8")
                if code != original:
                    raise StorageError("Parameter-only edits must reuse the exact base code")
            directory = self._path(session_id, "jobs", job_id, "attempts")
            existing = [int(p.name[8:]) for p in directory.glob("attempt_*")
                        if re.fullmatch(r"attempt_[0-9]{4,}", p.name)]
            number = max(existing, default=0) + 1
            attempt = AttemptRecord(number=number)
            target = self._path(session_id, "jobs", job_id, "attempts", f"attempt_{number:04d}")
            target.mkdir()
            (target / "model.py").write_text(code, encoding="utf-8", newline="")
            _atomic_json(target / "parameters.json", params)
            _atomic_json(target / "input.json", {
                "code": describe_file(target / "model.py").model_dump(),
                "parameters": describe_file(target / "parameters.json").model_dump(),
            })
            job.attempts.append(attempt)
            job.status = "executing"
            job.retry_guidance = None
            self._write_session(session)
            return attempt

    def attempt_directory(self, session_id: str, job_id: str, number: int) -> Path:
        job = self.get_job(session_id, job_id)
        if number not in {a.number for a in job.attempts}:
            raise StorageError("Attempt does not exist")
        return self._path(session_id, "jobs", job_id, "attempts", f"attempt_{number:04d}")

    @staticmethod
    def _running_attempt(job: JobRecord) -> AttemptRecord:
        if not job.attempts or job.attempts[-1].status != "running":
            raise StorageError("No running attempt")
        return job.attempts[-1]

    def fail_attempt(self, session_id: str, job_id: str, *, error: Failure,
                     elapsed_seconds: float, usage: Usage | None = None) -> JobRecord:
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            attempt = self._running_attempt(job)
            attempt.elapsed_seconds = elapsed_seconds
            attempt.usage = usage
            attempt.error = error
            attempt.status = "failed"
            attempt.finished_at = utc_now()
            repeated = (
                error.category in {"geometry", "code", "export", "resource_timeout", "resource_limit"}
                and len(job.attempts) >= 2
                and job.attempts[-2].error is not None
                and job.attempts[-2].error.fingerprint() == error.fingerprint()
            )
            terminal = repeated or len(job.attempts) >= job.max_attempts or error.category in {
                "api_auth", "conflict", "interrupted",
            }
            job.error = error
            if terminal:
                job.status = "failed"
                job.finished_at = utc_now()
                job.retry_guidance = f"stop_repeated_{error.category}" if repeated else "stop"
                session.active_job_id = None
            else:
                job.status = "repairing"
                if error.category in {"resource_timeout", "resource_limit"}:
                    job.retry_guidance = "simplify_operations_preserve_user_constraints"
                elif error.category.startswith("api_"):
                    job.retry_guidance = "check_service_do_not_change_geometry"
                else:
                    job.retry_guidance = "repair_parameters_first_preserve_user_constraints"
            self._write_session(session)
            return job

    def fail_job(self, session_id: str, job_id: str, *, error: Failure) -> JobRecord:
        """Also used to explicitly release an interrupted job after a restart."""
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            if job.attempts and job.attempts[-1].status == "running":
                attempt = job.attempts[-1]
                attempt.error = error
                attempt.status = "failed"
                attempt.finished_at = utc_now()
            job.error = error
            job.active_stage = job.active_budget = job.active_hint = None
            job.status = "failed"
            job.finished_at = utc_now()
            job.retry_guidance = "stop"
            session.active_job_id = None
            self._write_session(session)
            return job

    def commit_version(self, session_id: str, job_id: str, *, change_summary: str,
                       feature_summary: str, constraints: list[str] | None = None,
                       parameter_sources: dict | None = None, elapsed_seconds: float,
                       usage: Usage | None = None) -> VersionRecord:
        with self._lock(session_id):
            session = self.get_session(session_id)
            job = self._active_job(session, job_id)
            attempt = self._running_attempt(job)
            if session.revision != job.base_revision or session.current_version_id != job.base_version_id:
                raise VersionConflict("Current version changed while this job was running")
            source = self.attempt_directory(session_id, job_id, attempt.number)
            inputs = json.loads((source / "input.json").read_text(encoding="utf-8"))
            for name, field in (("model.py", "code"), ("parameters.json", "parameters")):
                if describe_file(source / name).model_dump() != inputs[field]:
                    raise InvalidCandidate("Attempt inputs were changed after creation")
            params = Parameters(values=json.loads((source / "parameters.json").read_text(encoding="utf-8"))).values
            if not set(parameter_sources or {}).issubset(params):
                raise StorageError("Parameter provenance contains unknown keys")
            report = verify_candidate(source)
            versions_dir = self._path(session_id, "versions")
            numbers = [int(p.name[1:]) for p in versions_dir.glob("v*")
                       if re.fullmatch(r"v[0-9]{4,}", p.name)]
            version_id = f"v{max(numbers, default=0) + 1:04d}"
            version = VersionRecord(
                id=version_id, parent_version_id=job.base_version_id,
                job_id=job_id, attempt_number=attempt.number, change_mode=job.change_mode,
                reference_version_ids=job.reference_version_ids,
                change_summary=change_summary, feature_summary=feature_summary,
                constraints=constraints or [], parameter_sources=parameter_sources or {},
                geometry=report.geometry, files=report.files,
            )
            attempt.elapsed_seconds = elapsed_seconds
            attempt.usage = usage
            stage = self._path(session_id, "versions", f".pending_{uuid4().hex}")
            stage.mkdir()
            for name in SNAPSHOT_FILES:
                shutil.copyfile(source / name, stage / name)
                if describe_file(stage / name) != version.files[name]:
                    raise InvalidCandidate("Artifact changed while copying the snapshot")
            _atomic_json(stage / "metadata.json", version)
            target = self._path(session_id, "versions", version_id)
            os.replace(stage, target)
            attempt.status = "completed"
            attempt.finished_at = utc_now()
            job.status = "completed"
            job.finished_at = utc_now()
            job.version_id = version_id
            job.error = None
            job.retry_guidance = None
            session.version_ids.append(version_id)
            session.current_version_id = version_id
            session.revision += 1
            session.active_job_id = None
            # This single replace commits both the version reference and job status.
            self._write_session(session)
            return version

    def get_version(self, session_id: str, version_id: str) -> VersionRecord:
        self._check_id(version_id, "version")
        session = self.get_session(session_id)
        if version_id not in session.version_ids:
            raise StorageError("Version is not published in this session")
        directory = self._path(session_id, "versions", version_id)
        version = VersionRecord.model_validate_json((directory / "metadata.json").read_text(encoding="utf-8"))
        if version.id != version_id or set(version.files) != set(SNAPSHOT_FILES):
            raise StorageError("Invalid snapshot metadata")
        for name, expected in version.files.items():
            if describe_file(self._path(session_id, "versions", version_id, name)) != expected:
                raise InvalidCandidate(f"Saved snapshot was modified: {name}")
        return version

    def list_versions(self, session_id: str) -> list[VersionRecord]:
        return [self.get_version(session_id, v) for v in self.get_session(session_id).version_ids]

    def get_asset_path(self, session_id: str, version_id: str, kind: str) -> Path:
        if kind not in ASSET_NAMES:
            raise StorageError("Unsupported asset type")
        self.get_version(session_id, version_id)
        return self._path(session_id, "versions", version_id, ASSET_NAMES[kind])

    def restore_version(self, session_id: str, version_id: str,
                        expected_revision: int | None = None) -> SessionRecord:
        with self._lock(session_id):
            self.get_version(session_id, version_id)
            session = self.get_session(session_id)
            if expected_revision is not None and session.revision != expected_revision:
                raise VersionConflict("Session changed; refresh before restoring")
            session.current_version_id = version_id
            # Increment even on an ABA restoration so stale jobs cannot overwrite it.
            session.revision += 1
            self._write_session(session)
            return session

    def get_job_context(self, session_id: str, job_id: str) -> dict:
        """Explicit references only; natural-language reference resolution is future work."""
        job = self.get_job(session_id, job_id)

        def snapshot(version_id: str, include_code: bool) -> dict:
            version = self.get_version(session_id, version_id)
            directory = self._path(session_id, "versions", version_id)
            item = {
                "version_id": version_id,
                "parameters": json.loads((directory / "parameters.json").read_text(encoding="utf-8")),
                "change_summary": version.change_summary,
                "feature_summary": version.feature_summary,
                "constraints": version.constraints,
                "parameter_sources": version.parameter_sources,
            }
            if include_code:
                item["code"] = (directory / "model.py").read_text(encoding="utf-8")
            return item

        return {
            "request": job.request,
            "change_mode": job.change_mode,
            "base_revision": job.base_revision,
            "current": snapshot(job.base_version_id, True) if job.base_version_id else None,
            "history": [snapshot(v, False) for v in job.reference_version_ids if v != job.base_version_id],
        }
