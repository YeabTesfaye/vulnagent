"""A free local model through Ollama's OpenAI-compatible API."""

from typing import Any

import httpx2
import openai

from app.llm.base import LLMError
from app.llm.openai_provider import OpenAIProvider


def setup_help(model: str, base_url: str) -> str:
    return (
        f"Cannot reach Ollama at {base_url}.\n"
        "  1. Install it: https://ollama.com/download\n"
        "  2. Start it (the desktop app, or `ollama serve`)\n"
        f"  3. Pull the model: ollama pull {model}"
    )


def is_reachable(base_url: str, timeout: float = 2.0) -> bool:
    try:
        return httpx2.get(f"{base_url.rstrip('/')}/models", timeout=timeout).status_code == 200
    except httpx2.HTTPError:
        return False


class OllamaProvider(OpenAIProvider):
    name = "ollama"

    def __init__(
        self, model: str, base_url: str, client: Any = None, temperature: float | None = None
    ) -> None:
        self.base_url = base_url
        # Ollama ignores the key, but the SDK requires one.
        super().__init__(
            model,
            client=client or openai.OpenAI(base_url=base_url, api_key="ollama", max_retries=0),
        )
        self.temperature = temperature

    def _explain(self, exc: openai.OpenAIError) -> LLMError:
        if isinstance(exc, openai.APIConnectionError):
            return LLMError(setup_help(self.model, self.base_url))
        if isinstance(exc, openai.NotFoundError):
            return LLMError(f"Model not found. Run: ollama pull {self.model}")
        return super()._explain(exc)
