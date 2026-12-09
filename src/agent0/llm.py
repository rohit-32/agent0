"""Model resolution: spec model or env default -> a CrewAI LLM."""

from __future__ import annotations

from crewai import LLM

from agent0.config import Settings
from agent0.spec import ModelSpec

# Providers that only need an API key from env. Everything else is routed by
# CrewAI's own prefix table, which also falls back to litellm.
KNOWN_PROVIDERS = ("openai", "anthropic", "gemini", "deepseek", "openrouter", "groq", "mistral", "ollama")


class MissingKeyError(RuntimeError):
    pass


def resolve(spec_model: ModelSpec | None, settings: Settings, *, default: bool = False) -> LLM:
    """Build the LLM for an agent.

    ``default=True`` uses ``AGENT0_MODEL`` when the spec has no model.
    """
    if spec_model is None or (default and not spec_model.name):
        provider, _, name = settings.model.partition("/")
        model = ModelSpec(provider=provider or "openai", name=name or settings.model)
    else:
        model = spec_model

    if model.provider != "ollama" and not settings.key_present(model.provider):
        raise MissingKeyError(
            f"no API key for provider {model.provider!r}; set {model.provider.upper()}_API_KEY"
        )

    kwargs: dict[str, object] = {}
    if model.temperature is not None:
        kwargs["temperature"] = model.temperature
    return LLM(model=model.model_string, **kwargs)


def status(settings: Settings) -> dict[str, object]:
    provider, _, name = settings.model.partition("/")
    return {
        "default_model": settings.model,
        "provider": provider or "openai",
        "name": name or settings.model,
        "keys": {p: settings.key_present(p) for p in KNOWN_PROVIDERS},
    }
