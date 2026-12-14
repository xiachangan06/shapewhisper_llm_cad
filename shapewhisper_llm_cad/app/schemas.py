"""Persisted records. No API credentials belong in these models."""

from datetime import datetime, timezone
import hashlib
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, field_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_assignment=True)


class Parameters(Record):
    values: dict[str, StrictInt | StrictFloat]

    @field_validator("values")
    @classmethod
    def finite_numbers(cls, values):
        if not values or len(values) > 100:
            raise ValueError("Expected 1 to 100 numeric parameters")
        for name, value in values.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name):
                raise ValueError("Invalid parameter name")
            if not math.isfinite(value):
                raise ValueError("Parameters must be finite")
        # Negative coordinates are legitimate; dimension constraints are model-specific.
        return values


class Usage(Record):
    finish_reason: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class Failure(Record):
    category: Literal[
        "protocol", "code", "geometry", "export", "resource_timeout",
        "resource_limit", "api_timeout", "api_auth", "api_rate_limit",
        "api_connection", "conflict", "interrupted", "clarification",
    ]
    operation: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=2000)

    def fingerprint(self) -> str:
        message = re.sub(r"0x[0-9a-fA-F]+", "<address>", self.message)
        message = re.sub(r'File "[^"]+", line \d+', "<location>", message)
        message = " ".join(message.split())
        return hashlib.sha256(
            f"{self.category}:{self.operation}:{message}".encode("utf-8")
        ).hexdigest()


class AttemptRecord(Record):
    number: int = Field(ge=1)
    started_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None
    status: Literal["running", "failed", "completed"] = "running"
    elapsed_seconds: float | None = Field(default=None, ge=0)
    usage: Usage | None = None
    error: Failure | None = None


class LLMCall(Record):
    started_at: str
    finished_at: str = Field(default_factory=utc_now)
    stage: Literal["plan", "code", "direct"] | None = None
    budget: int | None = Field(default=None, ge=1)
    repair_hint: str | None = None
    usage: Usage | None = None
    error: Failure | None = None


class GeometryStep(Record):
    title: str = Field(min_length=1, max_length=50)
    detail: str = Field(min_length=1, max_length=320)


class GeometryPlan(Record):
    steps: list[GeometryStep] = Field(min_length=1, max_length=12)
    # Optional horizontal circular sections: x, y, z, radius, in mm.
    sections: list[tuple[float, float, float, float]] = Field(default_factory=list, max_length=32)
    parameters: dict[str, StrictFloat | StrictInt]
    summary: str = Field(min_length=1, max_length=2000)
    feature_summary: str = Field(min_length=1, max_length=2000)
    constraints: list[str] = Field(default_factory=list, max_length=30)
    parameter_sources: dict[str, Literal["user", "default"]] = Field(default_factory=dict)
    change_mode: Literal["create", "structure", "parameters"]

    @field_validator("sections")
    @classmethod
    def check_sections(cls, rows):
        if any(r <= 0 or max(map(abs, (x, y, z, r))) > 1e9 for x, y, z, r in rows):
            raise ValueError("Invalid circular section")
        if any(a[2] >= b[2] for a, b in zip(rows, rows[1:])):
            raise ValueError("Sections must be sorted by increasing Z")
        return rows


class JobRecord(Record):
    id: str
    request: str = Field(min_length=1, max_length=20000)
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    prompt_version: str = Field(min_length=1, max_length=100)
    change_mode: Literal["auto", "create", "parameters", "structure"]
    base_version_id: str | None
    base_revision: int = Field(ge=0)
    reference_version_ids: list[str] = Field(default_factory=list, max_length=5)
    created_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None
    status: Literal["queued", "generating", "executing", "validating", "repairing", "completed", "failed"] = "queued"
    max_attempts: int = Field(default=3, ge=1, le=10)
    complexity: Literal["parameters", "simple", "medium", "complex"] | None = None
    max_calls: int | None = Field(default=None, ge=1, le=10)
    active_stage: Literal["plan", "code", "direct"] | None = None
    active_budget: int | None = Field(default=None, ge=1)
    active_hint: str | None = None
    geometry_plan: GeometryPlan | None = None
    attempts: list[AttemptRecord] = Field(default_factory=list)
    calls: list[LLMCall] = Field(default_factory=list)
    error: Failure | None = None
    retry_guidance: str | None = None
    version_id: str | None = None


class SessionRecord(Record):
    schema_version: Literal[1] = 1
    id: str
    title: str = Field(min_length=1, max_length=200)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    revision: int = Field(default=0, ge=0)
    current_version_id: str | None = None
    version_ids: list[str] = Field(default_factory=list)
    active_job_id: str | None = None
    jobs: dict[str, JobRecord] = Field(default_factory=dict)


class Geometry(Record):
    units: Literal["mm"] = "mm"
    bounds_mm: tuple[float, float, float]
    volume_mm3: float = Field(gt=0)
    solid_count: int = Field(gt=0)

    @field_validator("bounds_mm")
    @classmethod
    def positive_bounds(cls, value):
        if any(v <= 0 for v in value):
            raise ValueError("Each bounding-box dimension must be positive")
        return value


class FileRecord(Record):
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(gt=0)


class CandidateReport(Record):
    geometry: Geometry
    files: dict[str, FileRecord]


class VersionRecord(Record):
    schema_version: Literal[1] = 1
    id: str
    parent_version_id: str | None
    job_id: str
    attempt_number: int = Field(ge=1)
    created_at: str = Field(default_factory=utc_now)
    change_mode: Literal["create", "parameters", "structure"]
    reference_version_ids: list[str] = Field(default_factory=list)
    change_summary: str = Field(min_length=1, max_length=2000)
    feature_summary: str = Field(min_length=1, max_length=2000)
    constraints: list[str] = Field(default_factory=list, max_length=30)
    parameter_sources: dict[str, Literal["user", "default"]] = Field(default_factory=dict)
    geometry: Geometry
    files: dict[str, FileRecord]

    @field_validator("constraints")
    @classmethod
    def bounded_constraints(cls, value):
        if any(not item.strip() or len(item) > 500 for item in value):
            raise ValueError("Constraint summaries must contain 1 to 500 characters")
        return value
