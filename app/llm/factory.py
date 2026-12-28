"""Pick a provider from settings."""

from app.config import Settings
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.base import LLMProvider
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAIProvider
from app.llm.scripted_provider import ScriptedProvider


def make_provider(settings: Settings) -> LLMProvider:
    match settings.llm_provider:
        case "anthropic":
            return AnthropicProvider(settings.anthropic_model, settings.anthropic_api_key)
        case "openai":
            return OpenAIProvider(settings.openai_model, settings.openai_api_key)
        case "ollama":
            return OllamaProvider(
                settings.ollama_model,
                settings.ollama_base_url,
                temperature=settings.ollama_temperature,
            )
        case "scripted":
            return ScriptedProvider()
