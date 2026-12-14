import json
import re
from typing import Literal
from urllib.parse import urlparse

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import Field, ValidationError

from .prompts import CODE_PROMPT, PLAN_PROMPT, SYSTEM_PROMPT
from .schemas import Failure, GeometryPlan, GeometryStep, Parameters, Record, Usage


class Generation(Record):
    action: Literal["build", "clarify"] = "build"
    clarification: str = Field(default="", max_length=1500)
    change_mode: Literal["create", "parameters", "structure"]
    parameters: dict = Field(default_factory=dict)
    code: str = Field(default="", max_length=30000)
    summary: str = Field(default="", max_length=2000)
    feature_summary: str = Field(default="", max_length=2000)
    constraints: list[str] = Field(default_factory=list, max_length=30)
    parameter_sources: dict[str, Literal["user", "default"]] = Field(default_factory=dict)
    steps: list[GeometryStep] = Field(default_factory=list, max_length=12)
    sections: list[tuple[float, float, float, float]] = Field(default_factory=list, max_length=32)

    def as_plan(self) -> GeometryPlan:
        return GeometryPlan.model_validate(self.model_dump(include=set(GeometryPlan.model_fields)))


class CodeReply(Record):
    code: str = Field(min_length=1, max_length=30000)


def _parse_plan(text: str, current: dict | None) -> Generation:
    data = json.loads(text)
    if isinstance(data, dict) and isinstance(data.get("parameters"), dict):
        # Source labels are optional metadata. Never coerce dimensions or
        # guess a source for new parameters with unrecognised labels.
        base = current or {}
        previous = base.get("parameters", {})
        given = data.get("parameter_sources")
        sources = {}
        for name, value in data["parameters"].items():
            if name in previous and previous[name] == value:
                tag = base.get("parameter_sources", {}).get(name)
            else:
                tag = given.get(name) if isinstance(given, dict) else None
            if tag in ("user", "default"):
                sources[name] = tag
        data["parameter_sources"] = sources
    return Generation.model_validate(data)


class GenerationError(Exception):
    def __init__(self, failure: Failure, usage: Usage | None = None):
        self.failure, self.usage = failure, usage
        super().__init__(failure.message)


class LLMClient:
    def __init__(self, settings):
        self.settings = settings

    def check_connection(self) -> str:
        """Use the same SDK and settings as generation, without sending any design."""
        if not self.settings.configured:
            return "unconfigured"
        try:
            with OpenAI(api_key=self.settings.api_key, base_url=self.settings.base_url,
                        timeout=8, max_retries=0) as client:
                client.models.list()
        except APITimeoutError:
            return "timeout"
        except APIConnectionError:
            return "unreachable"
        except APIStatusError as exc:
            if exc.status_code in (401, 403):
                return "auth"
            if exc.status_code == 429:
                return "rate_limit"
            return "unavailable"
        return "connected"

    def generate(self, context: dict, repair: dict | None = None) -> tuple[Generation, Usage | None]:
        stage = context.get("stage", "direct")
        prompt = {"plan": PLAN_PROMPT, "code": CODE_PROMPT, "direct": SYSTEM_PROMPT}[stage]
        budget = min(self.settings.llm_max_tokens, context.get("output_budget", self.settings.llm_max_tokens))
        options = {"max_tokens": budget}
        # Keep provider-specific options away from other compatible APIs.
        if (urlparse(self.settings.base_url).hostname == "api.deepseek.com"
                and self.settings.model == "deepseek-flash"):
            options["response_format"] = {"type": "json_object"}
            options["extra_body"] = {"thinking": {"type": self.settings.deepseek_thinking}}
        try:
            with OpenAI(api_key=self.settings.api_key, base_url=self.settings.base_url,
                        timeout=self.settings.llm_timeout, max_retries=0) as client:
                response = client.chat.completions.create(
                    model=self.settings.model,
                    messages=[{"role": "system", "content": prompt},
                              {"role": "user", "content": json.dumps(
                                  {"context": context, "repair": repair}, ensure_ascii=False, separators=(",", ":"))}],
                    **options,
                )
        except APITimeoutError:
            raise GenerationError(Failure(category="api_timeout", operation="generate",
                message="模型接口超时，请检查网络或稍后重试；服务端可能已经处理本次请求。")) from None
        except APIConnectionError:
            raise GenerationError(Failure(category="api_connection", operation="generate",
                message="本机后端无法连接模型服务。请点「检测连接」，检查启动后端的环境能否访问外网。")) from None
        except APIStatusError as exc:
            category = "api_auth" if exc.status_code in {401, 403} else "api_rate_limit" if exc.status_code == 429 else "api_connection"
            raise GenerationError(Failure(category=category, operation="generate",
                message=f"模型服务返回 HTTP {exc.status_code}，请检查账号额度、模型名称与配置。")) from None
        choice = response.choices[0] if response.choices else None
        usage = Usage(finish_reason=choice.finish_reason if choice else None,
                      prompt_tokens=getattr(response.usage, "prompt_tokens", None),
                      completion_tokens=getattr(response.usage, "completion_tokens", None),
                      total_tokens=getattr(response.usage, "total_tokens", None))
        if choice and choice.finish_reason == "length":
            raise GenerationError(Failure(category="protocol", operation="output_limit",
                message=f"本次回复达到 {budget} tokens 输出上限，被截断。请精简需求或分步修改。"), usage)
        if choice and choice.finish_reason == "content_filter":
            raise GenerationError(Failure(category="protocol", operation="content_filter",
                message="模型服务未返回可用的建模回复，请调整描述后重试。"), usage)
        text = choice.message.content if choice else None
        if not isinstance(text, str) or not text.strip():
            raise GenerationError(Failure(category="protocol", operation="empty_response",
                message="模型没有返回有效正文，请返回完整的 JSON 对象。"), usage)
        if len(text) > 60000:
            raise GenerationError(Failure(category="protocol", operation="response_size",
                message="模型回复超过 60000 字符，请缩短说明和代码，并保留要求的尺寸与结构。"), usage)
        text = text.strip()
        fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n?```", text, re.I | re.S)
        if fenced:
            text = fenced.group(1).strip()
        field = "response"
        try:
            if stage == "code":
                reply = CodeReply.model_validate_json(text)
                plan = Generation.model_validate({**context["geometry_plan"], "code": reply.code})
            elif stage == "plan":
                plan = _parse_plan(text, context.get("current"))
            else:
                plan = Generation.model_validate_json(text)
            if plan.action == "build":
                field = "parameters"
                plan.parameters = Parameters(values=plan.parameters).values
                if not plan.summary.strip() or not plan.feature_summary.strip():
                    raise ValueError("summary 和 feature_summary 必须为非空字符串。")
                if stage == "plan":
                    field = "steps / sections"
                    plan.as_plan()
                elif plan.change_mode != "parameters" and not plan.code.strip():
                    raise ValueError("create/structure 模式必须返回完整的 code 字符串。")
                if not set(plan.parameter_sources).issubset(plan.parameters):
                    raise ValueError("parameter_sources 的键必须对应 parameters 中的参数。")
                if any(not c.strip() or len(c) > 500 for c in plan.constraints):
                    raise ValueError("constraints 中每项必须为 1 到 500 字符。")
            elif not plan.clarification.strip():
                raise ValueError("clarify 模式必须返回非空的 clarification。")
            if plan.action == "build" and "change_mode" in context:
                expected = context["change_mode"]
                if (expected != "auto" and plan.change_mode != expected) or (
                        expected == "auto" and plan.change_mode == "create"):
                    raise ValueError(f"修改方式需遵循 {expected}，已有模型不能选择 create。")
        except json.JSONDecodeError:
            raise GenerationError(Failure(category="protocol", operation="json_syntax",
                message="方案必须是一个完整的 JSON 对象。"), usage) from None
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_url=False, include_context=False)
            if any(error["type"] == "json_invalid" for error in errors):
                message = "模型正文不是有效 JSON。请只返回一个完整 JSON 对象，正确转义 code 中的换行和引号。"
                operation = "json_syntax"
            else:
                # Never include response values or arbitrary model-supplied keys.
                if field == "response" and errors and errors[0]["loc"]:
                    candidate = errors[0]["loc"][0]
                    field = candidate if candidate in Generation.model_fields else "response"
                message = f"模型回复字段 {field} 不符合约定的类型或取值范围，请按 JSON 示例修正。"
                operation = "schema"
            raise GenerationError(Failure(category="protocol", operation=operation, message=message), usage) from None
        except ValueError as exc:
            raise GenerationError(Failure(category="protocol", operation="schema",
                message=f"模型回复字段不完整：{exc}"), usage) from None
        return plan, usage
