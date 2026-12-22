"""Load application configuration and secrets exclusively from `.env`."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import dotenv_values

from agency.contracts import AgentName


class ConfigurationError(ValueError):
    """Raised when required `.env` configuration is missing or invalid."""


MODEL_ENV_NAMES = {
    AgentName.CEO: "CEO_MODEL",
    AgentName.PLANNER: "PLANNER_MODEL",
    AgentName.RESEARCH: "RESEARCH_MODEL",
    AgentName.BUILDER: "BUILDER_MODEL",
    AgentName.DATA: "DATA_MODEL",
    AgentName.CONTENT: "CONTENT_MODEL",
    AgentName.QA: "QA_MODEL",
    AgentName.MONITOR: "MONITOR_MODEL",
    AgentName.VOICE: "VOICE_MODEL",
}
OMNIROUTE_MODEL_ENV_NAMES = {
    agent: f"OMNIROUTE_{agent.name}_MODEL"
    for agent in MODEL_ENV_NAMES
    if agent != AgentName.VOICE
}
VOICE_TEXT_MODEL_ENV_NAME = "VOICE_TEXT_MODEL"
DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"


@dataclass(frozen=True)
class Settings:
    openrouter_api_key: str | None
    models: dict[AgentName, str]
    voice_text_model: str
    omniroute_base_url: str | None = None
    omniroute_api_key: str | None = None
    omniroute_models: dict[AgentName, str] | None = None
    primary_provider: str = "openrouter"
    # Direct NVIDIA API fallback (Nemotron). Optional; disabled without a key.
    nvidia_api_key: str | None = None
    nvidia_base_url: str = DEFAULT_NVIDIA_BASE_URL
    nvidia_model: str = DEFAULT_NVIDIA_MODEL
    # Read-only Gmail reply monitoring (off until credentials are supplied).
    gmail_monitor_enabled: bool = False
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None
    gmail_user_email: str | None = None
    gmail_poll_seconds: int = 60
    gmail_lookback_days: int = 3
    gmail_max_messages: int = 20
    log_level: str = "INFO"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    max_attempts_per_task: int = 2
    provider_timeout_seconds: float = 90.0


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts_per_task: int = 2

    def may_retry(self, *, retryable: bool, attempt: int) -> bool:
        return retryable and attempt < self.max_attempts_per_task


def load_retry_policy(env_file: Path | str = ".env") -> RetryPolicy:
    """Load retry bounds without requiring model configuration or credentials."""
    values = dotenv_values(env_file)
    names = {"AGENCY_MAX_ATTEMPTS_PER_TASK"}
    values.update({name: os.environ[name] for name in names if name in os.environ})
    try:
        maximum = int(values.get("AGENCY_MAX_ATTEMPTS_PER_TASK") or "2")
    except ValueError as exc:
        raise ConfigurationError("AGENCY_MAX_ATTEMPTS_PER_TASK must be an integer") from exc
    if not 1 <= maximum <= 5:
        raise ConfigurationError("AGENCY_MAX_ATTEMPTS_PER_TASK must be between 1 and 5")
    return RetryPolicy(max_attempts_per_task=maximum)


def _resolve_env_file(env_file: Path | str) -> Path | str:
    """Use `.env` when present; otherwise fall back to the checked-in template.

    This lets a fresh extract boot without secrets (in a degraded, no-provider
    mode) instead of crashing before the office UI can load.
    """
    path = Path(env_file)
    if path.exists() or path.name != ".env":
        return env_file
    candidates = (
        Path.cwd() / ".env.example",
        Path(__file__).resolve().parents[2] / ".env.example",
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return env_file


def load_settings(
    env_file: Path | str = ".env", *, require_api_key: bool = True
) -> Settings:
    """Read configuration from dotenv, with explicitly set process values overriding it."""
    values = dotenv_values(_resolve_env_file(env_file))
    config_names = {
        "OPENROUTER_API_KEY", "AGENCY_LOG_LEVEL", "AGENCY_API_HOST", "AGENCY_API_PORT",
        "AGENCY_MAX_ATTEMPTS_PER_TASK", "AGENCY_PROVIDER_TIMEOUT_SECONDS",
        "OMNIROUTE_BASE_URL", "OMNIROUTE_API_KEY", "AGENCY_PRIMARY_PROVIDER",
        "NVIDIA_API_KEY", "NVIDIA_BASE_URL", "NVIDIA_MODEL",
        "GMAIL_MONITOR_ENABLED", "GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET",
        "GMAIL_REFRESH_TOKEN", "GMAIL_USER_EMAIL", "GMAIL_POLL_SECONDS",
        "GMAIL_LOOKBACK_DAYS", "GMAIL_MAX_MESSAGES",
        VOICE_TEXT_MODEL_ENV_NAME, *MODEL_ENV_NAMES.values(),
        *OMNIROUTE_MODEL_ENV_NAMES.values(),
    }
    values.update({name: os.environ[name] for name in config_names if name in os.environ})
    missing = []
    api_key = values.get("OPENROUTER_API_KEY")
    if require_api_key and not api_key:
        missing.append("OPENROUTER_API_KEY")

    models: dict[AgentName, str] = {}
    for agent, env_name in MODEL_ENV_NAMES.items():
        model = values.get(env_name)
        if model:
            models[agent] = model
        else:
            missing.append(env_name)
    voice_text_model = values.get(VOICE_TEXT_MODEL_ENV_NAME)
    if not voice_text_model:
        missing.append(VOICE_TEXT_MODEL_ENV_NAME)
    if missing:
        raise ConfigurationError(
            f"Missing required values in {env_file}: {', '.join(missing)}"
        )

    try:
        api_port = int(values.get("AGENCY_API_PORT") or "8000")
    except ValueError as exc:
        raise ConfigurationError("AGENCY_API_PORT must be an integer") from exc
    if not 1 <= api_port <= 65535:
        raise ConfigurationError("AGENCY_API_PORT must be between 1 and 65535")
    try:
        timeout = float(values.get("AGENCY_PROVIDER_TIMEOUT_SECONDS") or "90")
        max_attempts = int(values.get("AGENCY_MAX_ATTEMPTS_PER_TASK") or "2")
    except ValueError as exc:
        raise ConfigurationError(
            "AGENCY_PROVIDER_TIMEOUT_SECONDS and AGENCY_MAX_ATTEMPTS_PER_TASK must be numeric"
        ) from exc
    if not 1 <= timeout <= 600:
        raise ConfigurationError("AGENCY_PROVIDER_TIMEOUT_SECONDS must be between 1 and 600")
    if not 1 <= max_attempts <= 5:
        raise ConfigurationError("AGENCY_MAX_ATTEMPTS_PER_TASK must be between 1 and 5")

    primary_provider = (values.get("AGENCY_PRIMARY_PROVIDER") or "openrouter").lower()
    if primary_provider not in {"openrouter", "omniroute"}:
        raise ConfigurationError("AGENCY_PRIMARY_PROVIDER must be openrouter or omniroute")
    omniroute_base_url = (values.get("OMNIROUTE_BASE_URL") or "").strip().rstrip("/") or None
    omniroute_api_key = values.get("OMNIROUTE_API_KEY") or None
    omniroute_models = {
        agent: values[name].strip()
        for agent, name in OMNIROUTE_MODEL_ENV_NAMES.items()
        if values.get(name) and values[name].strip()
    }
    # Provider routing is per request: OpenRouter is always primary. Keep
    # accepting the legacy setting so existing .env files remain loadable, but
    # never let it pin the whole agency to OmniRoute.

    nvidia_api_key = values.get("NVIDIA_API_KEY") or None
    nvidia_base_url = (
        (values.get("NVIDIA_BASE_URL") or "").strip().rstrip("/")
        or DEFAULT_NVIDIA_BASE_URL
    )
    nvidia_model = (values.get("NVIDIA_MODEL") or "").strip() or DEFAULT_NVIDIA_MODEL
    if not nvidia_base_url.startswith(("https://", "http://")):
        raise ConfigurationError("NVIDIA_BASE_URL must be an http(s) URL")
    if not nvidia_model:
        raise ConfigurationError("NVIDIA_MODEL must not be blank")

    raw_gmail_enabled = (values.get("GMAIL_MONITOR_ENABLED") or "false").strip().lower()
    if raw_gmail_enabled not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
        raise ConfigurationError("GMAIL_MONITOR_ENABLED must be true or false")
    gmail_monitor_enabled = raw_gmail_enabled in {"true", "1", "yes", "on"}
    try:
        gmail_poll_seconds = int(values.get("GMAIL_POLL_SECONDS") or "60")
        gmail_lookback_days = int(values.get("GMAIL_LOOKBACK_DAYS") or "3")
        gmail_max_messages = int(values.get("GMAIL_MAX_MESSAGES") or "20")
    except ValueError as exc:
        raise ConfigurationError(
            "GMAIL_POLL_SECONDS, GMAIL_LOOKBACK_DAYS and GMAIL_MAX_MESSAGES must be integers"
        ) from exc
    if not 15 <= gmail_poll_seconds <= 3600:
        raise ConfigurationError("GMAIL_POLL_SECONDS must be between 15 and 3600")
    if not 1 <= gmail_lookback_days <= 30:
        raise ConfigurationError("GMAIL_LOOKBACK_DAYS must be between 1 and 30")
    if not 1 <= gmail_max_messages <= 100:
        raise ConfigurationError("GMAIL_MAX_MESSAGES must be between 1 and 100")

    return Settings(
        openrouter_api_key=api_key,
        models=models,
        voice_text_model=voice_text_model,
        omniroute_base_url=omniroute_base_url,
        omniroute_api_key=omniroute_api_key,
        omniroute_models=omniroute_models,
        primary_provider="openrouter",
        nvidia_api_key=nvidia_api_key,
        nvidia_base_url=nvidia_base_url,
        nvidia_model=nvidia_model,
        gmail_monitor_enabled=gmail_monitor_enabled,
        gmail_client_id=values.get("GMAIL_CLIENT_ID") or None,
        gmail_client_secret=values.get("GMAIL_CLIENT_SECRET") or None,
        gmail_refresh_token=values.get("GMAIL_REFRESH_TOKEN") or None,
        gmail_user_email=values.get("GMAIL_USER_EMAIL") or None,
        gmail_poll_seconds=gmail_poll_seconds,
        gmail_lookback_days=gmail_lookback_days,
        gmail_max_messages=gmail_max_messages,
        log_level=(values.get("AGENCY_LOG_LEVEL") or "INFO").upper(),
        api_host=values.get("AGENCY_API_HOST") or "127.0.0.1",
        api_port=api_port,
        max_attempts_per_task=max_attempts,
        provider_timeout_seconds=timeout,
    )
