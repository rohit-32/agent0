"""Environment configuration. Keys never leave this module's getters."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = "openai/gpt-4o-mini"
DEFAULT_TIMEOUT_S = 120


@dataclass(frozen=True)
class Settings:
    model: str
    db_path: Path
    api_key: str
    timeout_s: int
    allow_generated_tools: bool
    chrome_path: str | None
    # Built web UI directory (AGENT0_WEB_DIR). None means auto-discover:
    # bundled agent0/webui, then <repo>/web/dist. None found = API only.
    web_dir: Path | None = None

    def provider_key(self, provider: str) -> str | None:
        """Return the env key for a provider, or None when it is not set."""
        candidates = {
            "openai": ("OPENAI_API_KEY",),
            "anthropic": ("ANTHROPIC_API_KEY",),
            "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "deepseek": ("DEEPSEEK_API_KEY",),
            "openrouter": ("OPENROUTER_API_KEY",),
            "groq": ("GROQ_API_KEY",),
            "mistral": ("MISTRAL_API_KEY",),
            "ollama": (),
        }
        for name in candidates.get(provider, (f"{provider.upper()}_API_KEY",)):
            value = os.environ.get(name)
            if value:
                return value
        return None

    def key_present(self, provider: str) -> bool:
        return self.provider_key(provider) is not None


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load() -> Settings:
    db = Path(os.environ.get("AGENT0_DB", "./data/agent0.db")).expanduser()
    timeout = os.environ.get("AGENT0_HTTP_TIMEOUT_S", str(DEFAULT_TIMEOUT_S))
    return Settings(
        model=os.environ.get("AGENT0_MODEL", DEFAULT_MODEL),
        db_path=db,
        api_key=os.environ.get("AGENT0_API_KEY", ""),
        timeout_s=int(timeout) if timeout.isdigit() else DEFAULT_TIMEOUT_S,
        allow_generated_tools=_flag("AGENT0_ALLOW_GENERATED_TOOLS", True),
        chrome_path=os.environ.get("AGENT0_CHROME_PATH") or None,
        web_dir=Path(os.environ["AGENT0_WEB_DIR"]).expanduser() if os.environ.get("AGENT0_WEB_DIR") else None,
    )


def silence_crewai_console() -> None:
    """CrewAI prints Rich panels to stdout; the API must not."""
    os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    try:
        from crewai_core.printer import set_suppress_console_output
    except ImportError:  # pragma: no cover - crewai_core ships with crewai
        return
    set_suppress_console_output(True)
