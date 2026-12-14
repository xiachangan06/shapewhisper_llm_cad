from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from .code_policy import CodeRejected, validate_code
from .llm_client import GenerationError, LLMClient
from .planning import complexity, repair_hint, token_budget
from .schemas import Failure, LLMCall, Parameters, utc_now
from .settings import ROOT
from .storage import Storage, StorageError, VersionConflict


@contextmanager
def server_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".server.lock").open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("This runs directory is already served by another process") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def run_worker(directory: Path, timeout: float, stop: threading.Event) -> Failure | None:
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update({"PYTHONIOENCODING": "utf-8", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", str(ROOT / "app" / "cad_worker.py"), str(directory)],
        cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=flags,
    )
    deadline = time.monotonic() + timeout
    aborted = None
    try:
        while process.poll() is None:
            if stop.is_set() or time.monotonic() >= deadline:
                aborted = Failure(category="interrupted" if stop.is_set() else "resource_timeout",
                    operation="build", message="任务已停止。" if stop.is_set() else "CAD 构建或导出超时，请简化运算。")
                break
            stop.wait(0.1)
    finally:
        if process.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
    if aborted:
        return aborted
    result_path = directory / "worker_result.json"
    if not result_path.is_file() or result_path.stat().st_size > 10000:
        return Failure(category="resource_limit", operation="worker",
                       message="CAD 子进程异常结束，未返回结果。")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if not result.get("ok"):
        return Failure.model_validate(result["error"])
    if process.returncode != 0:
        return Failure(category="code", operation="worker", message="CAD 子进程返回异常退出码。")
    return None


class JobRunner:
    def __init__(self, store: Storage, settings, generator=None, worker=None):
        self.store, self.settings = store, settings
        self.generator = generator or LLMClient(settings)
        self.worker = worker or run_worker
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cad-job")
        self.stop = threading.Event()
        self.futures = {}
        self.mutex = threading.Lock()

    def recover_interrupted(self):
        for session in self.store.list_sessions():
            if session.active_job_id:
                self.store.fail_job(session.id, session.active_job_id, error=Failure(
                    category="interrupted", operation="restart", message="服务重启，原任务已终止。可重新提交。"))

    def submit(self, session_id, job_id):
        with self.mutex:
            active = [f for f in self.futures.values() if not f.done()]
            if len(active) >= 8:
                raise StorageError("等待中的任务过多，请稍后重试。")
            self.futures = {k: f for k, f in self.futures.items() if not f.done()}
            self.futures[job_id] = self.pool.submit(self._run, session_id, job_id)

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True, cancel_futures=False)

    def _fail(self, sid, jid, failure):
        if self.store.get_session(sid).active_job_id == jid:
            self.store.fail_job(sid, jid, error=failure)

    def _check_current(self, sid, jid):
        session = self.store.get_session(sid)
        job = self.store.get_job(sid, jid)
        if self.stop.is_set():
            raise GenerationError(Failure(category="interrupted", operation="shutdown", message="服务正在停止。"))
        if session.active_job_id != jid or session.revision != job.base_revision:
            raise VersionConflict("生成期间当前版本已改变，本次结果不会覆盖当前模型。")

    def _run(self, sid, jid):
        try:
            self._run_inner(sid, jid)
        except VersionConflict:
            self._fail(sid, jid, Failure(category="conflict", operation="commit",
                message="生成期间当前版本已改变，本次结果未覆盖当前模型。"))
        except GenerationError as exc:
            self._fail(sid, jid, exc.failure)
        except Exception as exc:
            # No raw exception/credentials in user-visible logs.
            self._fail(sid, jid, Failure(category="code", operation=f"pipeline/{type(exc).__name__}",
                message="任务处理失败，当前成功模型已保留。请检查本机环境或重新提交。"))

    def _run_inner(self, sid, jid):
        context = self.store.get_job_context(sid, jid)
        level = complexity(context["request"], context["change_mode"])
        stage = "plan" if level == "complex" else "direct"
        ceiling = self.settings.llm_max_tokens
        budget = token_budget(level, stage, ceiling)
        repair = None
        # An optional design pass is separate from the shared repair allowance.
        max_calls = self.store.get_job(sid, jid).max_attempts + int(stage == "plan")
        previous_error = None
        raised_budget = False
        for call_number in range(max_calls):
            if call_number >= max_calls:
                break
            self._check_current(sid, jid)
            hint = repair.get("guidance") if repair else None
            self.store.start_call(sid, jid, stage=stage, budget=budget, complexity=level,
                                  max_calls=max_calls, hint=hint)
            started = utc_now()
            clock = time.monotonic()
            call = LLMCall(started_at=started, stage=stage, budget=budget, repair_hint=hint)
            try:
                plan, usage = self.generator.generate(
                    {**context, "stage": stage, "output_budget": budget}, repair)
            except GenerationError as exc:
                call.finished_at, call.usage, call.error = utc_now(), exc.usage, exc.failure
                self.store.record_call(sid, jid, call)
                failure = exc.failure
                # A failed plan must leave one call for code generation.
                if (failure.category != "protocol" or failure.operation == "content_filter"
                        or failure.fingerprint() == previous_error
                        or call_number + 1 + int(stage == "plan") >= max_calls):
                    raise
                if failure.operation == "output_limit":
                    if raised_budget or budget >= ceiling:
                        raise
                    budget = min(ceiling, budget * 2)
                    raised_budget = True
                previous_error = failure.fingerprint()
                repair = {"error": failure.model_dump(), "guidance": repair_hint(failure)}
                continue
            previous_error = None
            call.finished_at, call.usage = utc_now(), usage
            design = plan.as_plan() if stage == "plan" and plan.action == "build" else None
            self.store.record_call(sid, jid, call, design)
            self._check_current(sid, jid)
            if plan.action == "clarify":
                raise GenerationError(Failure(category="clarification", operation="requirements", message=plan.clarification))
            job = self.store.get_job(sid, jid)
            if job.change_mode == "auto":
                self.store.select_change_mode(sid, jid, plan.change_mode)
                context["change_mode"] = plan.change_mode
                job = self.store.get_job(sid, jid)
            elif plan.change_mode != job.change_mode:
                raise GenerationError(Failure(category="protocol", operation="mode",
                    message="模型回复尝试改变指定修改方式，请明确需求后重试。"))
            if design is not None and job.change_mode != "parameters":
                context["geometry_plan"] = design.model_dump()
                stage = "code"
                budget = token_budget(level, stage, ceiling)
                repair = None
                continue
            if design is not None:
                stage = "direct"
                max_calls -= 1
                budget = token_budget("parameters", stage, ceiling)
            parameters = Parameters(values=plan.parameters).values
            code = context["current"]["code"] if job.change_mode == "parameters" else plan.code
            attempt = self.store.begin_attempt(sid, jid, code=code, parameters=parameters)
            directory = self.store.attempt_directory(sid, jid, attempt.number)
            try:
                validate_code(code)
                failure = self.worker(directory, self.settings.cad_timeout, self.stop)
            except CodeRejected as exc:
                failure = Failure(category="code", operation="policy", message=str(exc))
            if failure:
                updated = self.store.fail_attempt(sid, jid, error=failure,
                    elapsed_seconds=time.monotonic() - clock, usage=usage)
                if updated.status == "failed":
                    return
                if call_number + 1 >= max_calls or failure.category.startswith("api_"):
                    raise GenerationError(failure)
                repair = {"error": failure.model_dump(), "code": code, "parameters": parameters,
                          "guidance": repair_hint(failure)}
                if job.change_mode == "parameters":
                    repair["guidance"] = "复用原有代码，只修正参数并保留明确给出的尺寸。无法满足时请求澄清。"
                continue
            self._check_current(sid, jid)
            self.store.set_phase(sid, jid, "validating")
            self.store.commit_version(sid, jid, change_summary=plan.summary,
                feature_summary=plan.feature_summary, constraints=plan.constraints,
                parameter_sources=plan.parameter_sources, elapsed_seconds=time.monotonic() - clock,
                usage=usage)
            return
        self._fail(sid, jid, Failure(category="protocol", operation="retry_limit",
            message="已达到本次任务的调用上限，当前成功模型已保留。"))
