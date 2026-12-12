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


@dataclass(frozen=True)
class Settings:
    openrouter_api_key: str | None
    models: dict[AgentName, str]
    voice_text_model: str
    omniroute_base_url: str | None = None
    omniroute_api_key: str | None = None
    omniroute_models: dict[AgentName, str] | None = None
    primary_provider: str = "openrouter"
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


def load_settings(
    env_file: Path | str = ".env", *, require_api_key: bool = True
) -> Settings:
    """Read configuration from dotenv, with explicitly set process values overriding it."""
    values = dotenv_values(env_file)
    config_names = {
        "OPENROUTER_API_KEY", "AGENCY_LOG_LEVEL", "AGENCY_API_HOST", "AGENCY_API_PORT",
        "AGENCY_MAX_ATTEMPTS_PER_TASK", "AGENCY_PROVIDER_TIMEOUT_SECONDS",
        "OMNIROUTE_BASE_URL", "OMNIROUTE_API_KEY", "AGENCY_PRIMARY_PROVIDER",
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

    return Settings(
        openrouter_api_key=api_key,
        models=models,
        voice_text_model=voice_text_model,
        omniroute_base_url=omniroute_base_url,
        omniroute_api_key=omniroute_api_key,
        omniroute_models=omniroute_models,
        primary_provider="openrouter",
        log_level=(values.get("AGENCY_LOG_LEVEL") or "INFO").upper(),
        api_host=values.get("AGENCY_API_HOST") or "127.0.0.1",
        api_port=api_port,
        max_attempts_per_task=max_attempts,
        provider_timeout_seconds=timeout,
    )
