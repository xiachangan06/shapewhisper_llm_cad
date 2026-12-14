from contextlib import asynccontextmanager
from importlib.metadata import version
import json
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from .analysis import analysis_router
from pydantic import Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .jobs import JobRunner, server_lock
from .llm_client import LLMClient
from .prompts import PROMPT_VERSION
from .schemas import Failure, Record
from .settings import ROOT, Settings
from .storage import Storage, SessionBusy, StorageError, VersionConflict
from .validation import InvalidCandidate


class NewSession(Record):
    title: str = Field(default="未命名设计", min_length=1, max_length=200)


class Message(Record):
    content: str = Field(min_length=1, max_length=12000)
    change_mode: Literal["auto", "parameters", "structure"] = "auto"
    reference_version_ids: list[str] = Field(default_factory=list, max_length=5)
    expected_revision: int | None = Field(default=None, ge=0)

    @field_validator("content")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("请输入建模需求")
        return value.strip()


class Restore(Record):
    version_id: str
    expected_revision: int | None = Field(default=None, ge=0)


def create_app(settings=None, generator=None, worker=None):
    settings = settings or Settings.load()
    store = Storage(settings.runs_dir)
    runner = JobRunner(store, settings, generator, worker)

    @asynccontextmanager
    async def lifespan(app):
        with server_lock(store.root):
            runner.recover_interrupted()
            try:
                yield
            finally:
                runner.close()

    app = FastAPI(title="形语 CAD 2", version="2.0.0", lifespan=lifespan)
    app.include_router(analysis_router(store))
    app.state.store, app.state.runner = store, runner
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "::1", "testserver"])

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "请求来源不匹配。"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/assets/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(StorageError)
    async def storage_error(request, exc):
        code = 409 if isinstance(exc, (SessionBusy, VersionConflict)) else 400
        return JSONResponse({"detail": str(exc)}, status_code=code)

    @app.exception_handler(InvalidCandidate)
    async def invalid_candidate(request, exc):
        return JSONResponse({"detail": "模型文件不完整或已被修改，无法读取。"}, status_code=409)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "api_configured": settings.configured,
                "model": settings.model, "cadquery": version("cadquery"), "version": "2.0.0",
                "prompt_version": PROMPT_VERSION, "output_ceiling": settings.llm_max_tokens}

    @app.post("/api/model-check")
    def check_connection():
        return {"status": LLMClient(settings).check_connection()}

    @app.get("/api/sessions")
    def sessions():
        return [{"id": s.id, "title": s.title, "updated_at": s.updated_at,
                 "current_version_id": s.current_version_id, "active_job_id": s.active_job_id}
                for s in sorted(store.list_sessions(), key=lambda s: s.updated_at, reverse=True)]

    @app.post("/api/sessions", status_code=201)
    def new_session(body: NewSession):
        return store.create_session(body.title)

    @app.get("/api/sessions/{sid}")
    def session(sid: str):
        return store.get_session(sid)

    @app.post("/api/sessions/{sid}/messages", status_code=202)
    def message(sid: str, body: Message):
        if not settings.configured and generator is None:
            raise HTTPException(503, "请先在本机 .env 配置模型服务。")
        state = store.get_session(sid)
        mode = body.change_mode if state.current_version_id else "create"
        job = store.start_job(sid, request=body.content, provider="configured-api", model=settings.model,
            prompt_version=PROMPT_VERSION, change_mode=mode, reference_version_ids=body.reference_version_ids,
            max_attempts=settings.max_repairs + 1, expected_revision=body.expected_revision)
        try:
            runner.submit(sid, job.id)
        except Exception:
            store.fail_job(sid, job.id, error=Failure(category="resource_limit", operation="queue",
                message="任务队列暂时不可用，请稍后重试。"))
            raise HTTPException(503, "任务队列暂时不可用。") from None
        return {"job_id": job.id, "session_id": sid, "status": "queued"}

    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        store._check_id(jid, "job")
        for state in store.list_sessions():
            if jid in state.jobs:
                return {**state.jobs[jid].model_dump(mode="json"), "session_id": state.id}
        raise HTTPException(404, "任务不存在。")

    @app.get("/api/sessions/{sid}/versions")
    def versions(sid: str):
        state = store.get_session(sid)
        return {"current_version_id": state.current_version_id,
                "versions": store.list_versions(sid)}

    @app.get("/api/sessions/{sid}/versions/{vid}")
    def version_detail(sid: str, vid: str):
        item = store.get_version(sid, vid)
        return {"metadata": item, "parameters": json.loads(store.get_asset_path(sid, vid, "parameters").read_text(encoding="utf-8")),
                "code": store.get_asset_path(sid, vid, "code").read_text(encoding="utf-8")}

    @app.post("/api/sessions/{sid}/restore")
    def restore(sid: str, body: Restore):
        return store.restore_version(sid, body.version_id, body.expected_revision)

    @app.get("/api/assets/{sid}/{vid}/{kind}")
    def asset(sid: str, vid: str, kind: str):
        path = store.get_asset_path(sid, vid, kind)
        item = store.get_version(sid, vid)
        return FileResponse(path, media_type="application/octet-stream",
            filename=f"{vid}_{path.name}", headers={"ETag": f'"{item.files[path.name].sha256}"',
                                                    "Cache-Control": "private, max-age=31536000, immutable"})

    @app.get("/")
    def index():
        return FileResponse(ROOT / "app" / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
    return app


app = create_app()
