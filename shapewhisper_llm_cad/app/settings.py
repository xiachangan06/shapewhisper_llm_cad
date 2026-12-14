from dataclasses import dataclass, field
from pathlib import Path
import math
import os
from urllib.parse import urlparse

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    llm_timeout: float = 90
    cad_timeout: float = 30
    max_repairs: int = 2
    runs_dir: Path = ROOT / "runs"
    llm_max_tokens: int = 32768
    deepseek_thinking: str = "disabled"

    @property
    def configured(self):
        return all(value and not value.startswith("replace_with_")
                   for value in (self.api_key, self.base_url, self.model))

    @classmethod
    def load(cls):
        config_file = ROOT / ".env"
        config = {**dotenv_values(config_file, encoding="utf-8-sig"), **os.environ}
        def number(name, default):
            value = float(config.get(name, default))
            if not math.isfinite(value) or not 1 <= value <= 600:
                raise ValueError(f"{name} must be between 1 and 600 seconds")
            return value
        url = (config.get("LLM_BASE_URL") or "https://api.deepseek.com").strip().rstrip("/")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("Invalid LLM_BASE_URL")
        repairs = int(config.get("MAX_REPAIR_ATTEMPTS", "2"))
        if not 0 <= repairs <= 4:
            raise ValueError("MAX_REPAIR_ATTEMPTS must be between 0 and 4")
        max_tokens = int(config.get("LLM_MAX_TOKENS", "32768"))
        if not 1 <= max_tokens <= 65536:
            raise ValueError("LLM_MAX_TOKENS must be between 1 and 65536")
        thinking = (config.get("DEEPSEEK_THINKING") or "disabled").strip().lower()
        if thinking not in {"enabled", "disabled"}:
            raise ValueError("DEEPSEEK_THINKING must be enabled or disabled")
        return cls(api_key=(config.get("LLM_API_KEY") or "").strip(), base_url=url,
                   model=(config.get("LLM_MODEL") or "").strip(),
                   llm_timeout=number("LLM_TIMEOUT_SECONDS", 90),
                   cad_timeout=number("CAD_TIMEOUT_SECONDS", 30), max_repairs=repairs,
                   llm_max_tokens=max_tokens, deepseek_thinking=thinking)
