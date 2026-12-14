"""Check one text completion using the project's configured LLM service."""

from pathlib import Path
import math
import os

from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI


def main() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    load_dotenv(env_path)
    config = {
        name: os.getenv(name, "").strip()
        for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    }
    missing = [
        name
        for name, value in config.items()
        if not value or value.startswith("replace_with_")
    ]
    if missing:
        raise SystemExit(
            f"Please configure {', '.join(missing)} in {env_path}. "
            "No API request was sent."
        )

    try:
        timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "90"))
    except ValueError:
        raise SystemExit("LLM_TIMEOUT_SECONDS must be a positive number.") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise SystemExit("LLM_TIMEOUT_SECONDS must be a positive finite number.")

    try:
        with OpenAI(
            api_key=config["LLM_API_KEY"],
            base_url=config["LLM_BASE_URL"],
            timeout=timeout,
            max_retries=0,
        ) as client:
            response = client.chat.completions.create(
                model=config["LLM_MODEL"],
                messages=[{"role": "user", "content": "Reply with only OK."}],
            )
    except APITimeoutError:
        raise SystemExit(
            "API request timed out. Check the connection or timeout setting. "
            "The service may already have processed the request; no automatic retry."
        ) from None
    except APIConnectionError:
        raise SystemExit(
            "API connection failed. Check LLM_BASE_URL, network, and proxy settings."
        ) from None
    except APIStatusError as exc:
        hints = {
            401: "Check the API key and authentication format.",
            403: "Check account and model permissions.",
            404: "Check LLM_BASE_URL and LLM_MODEL.",
            429: "Check rate limits and account balance.",
        }
        hint = hints.get(exc.status_code, "Check the service status and API format.")
        # Do not print provider error bodies, which may contain credentials.
        raise SystemExit(f"API HTTP {exc.status_code}: {hint}") from None

    content = response.choices[0].message.content if response.choices else None
    if not isinstance(content, str) or not content.strip():
        raise SystemExit(
            "API returned no usable text. Check the model and response format."
        )
    print("API_REPLY:", content.strip())
    if response.usage is not None:
        print("USAGE:", response.usage.model_dump())
    print("API_SMOKE_OK")


if __name__ == "__main__":
    main()
