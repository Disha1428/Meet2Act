"""Environment-based application configuration for the backend."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

# Resolve from this module, not the shell's working directory. Existing process
# environment values take precedence over values in the local file.
load_dotenv(dotenv_path=ENV_FILE, override=False)


def get_setting(key: str, default: str | None = None) -> str | None:
    """Read a configuration value from environment variables."""
    value = os.getenv(key)
    if value is not None:
        return value
    return default


APP_NAME = get_setting("APP_NAME", "Meet2Act")
APP_ENV = get_setting("APP_ENV", "development")
DEBUG = get_setting("DEBUG", "true").lower() == "true"


def get_groq_api_key() -> str:
    """Return the configured Groq key without logging or exposing it."""
    return (os.getenv("GROQ_API_KEY") or "").strip()


GROQ_BASE_URL = (get_setting("GROQ_BASE_URL", "https://api.groq.com/openai/v1") or "https://api.groq.com/openai/v1").rstrip("/")
GROQ_TRANSCRIPTION_MODEL = get_setting("GROQ_TRANSCRIPTION_MODEL", "whisper-large-v3-turbo") or "whisper-large-v3-turbo"
GROQ_LLM_MODEL = get_setting("GROQ_LLM_MODEL", "qwen/qwen3.8-27b") or "qwen/qwen3.8-27b"
