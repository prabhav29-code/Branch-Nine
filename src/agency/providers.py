"""Central OpenRouter model selection and asynchronous agent execution."""

import asyncio
import base64
import binascii
import json
import logging
import socket
import time
from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic_ai import Agent
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider

from agency.config import ConfigurationError, Settings, load_settings
from agency.contracts import (
    AgentName, AgentResult, AgentTask, ExecutionMetadata, ProviderAttemptMetadata,
)
from agency.events import safe_event_value

logger = logging.getLogger(__name__)
_OPENROUTER_AUDIO_URL = "https://openrouter.ai/api/v1/audio"
_OPENROUTER_RESPONSES_URL = "https://openrouter.ai/api/v1/responses"
_MAX_TRANSCRIPTION_BYTES = 15 * 1024 * 1024
_MAX_SPEECH_BYTES = 10 * 1024 * 1024
_MAX_AGENT_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_OUTPUT_TOKENS = {
    AgentName.CEO: 4096,
    AgentName.PLANNER: 4096,
    AgentName.RESEARCH: 4096,
    AgentName.BUILDER: 3072,
    AgentName.DATA: 3072,
    AgentName.CONTENT: 4096,
    AgentName.QA: 2048,
    AgentName.MONITOR: 2048,
    AgentName.VOICE: 1024,
}

# Successful secondary routes are remembered independently by agent/model. This
# is evidence for a later 402 failover, never a reason to skip OpenRouter first.
_VERIFIED_OMNIROUTE_ROUTES: set[tuple[AgentName, str]] = set()


class OpenRouterExecutionError(RuntimeError):
    """Safe provider failure with execution metadata, excluding credentials."""

    def __init__(self, metadata: ExecutionMetadata):
        self.metadata = metadata
        super().__init__(metadata.error or metadata.error_type or "OpenRouter request failed")


class OpenRouterAudioError(RuntimeError):
    """Credential-safe failure from the centralized OpenRouter audio endpoints."""

    def __init__(self, operation: str, model: str, category: str,
                 status_code: int | None = None, *, retryable: bool = False):
        self.operation = operation
        self.model = model
        self.category = category
        self.status_code = status_code
        self.retryable = retryable
        status = f" (HTTP {status_code})" if status_code is not None else ""
        super().__init__(f"OpenRouter {operation} failed: {category}{status}")


@lru_cache(maxsize=1)
def _provider(api_key: str) -> OpenRouterProvider:
    return OpenRouterProvider(api_key=api_key)


def model_for(agent: AgentName, settings: Settings | None = None) -> OpenRouterModel:
    config = settings or load_settings()
    if not config.openrouter_api_key:
        raise ConfigurationError("OPENROUTER_API_KEY is required to call OpenRouter")
    return OpenRouterModel(
        config.models[agent], provider=_provider(config.openrouter_api_key)
    )


async def transcribe_voice_audio(
    audio_base64: str, audio_format: str, settings: Settings | None = None,
) -> str:
    """Transcribe bounded browser audio with the separately configured STT model."""
    config = settings or load_settings(require_api_key=False)
    if not config.openrouter_api_key:
        raise ConfigurationError("OPENROUTER_API_KEY is required for voice transcription")
    try:
        audio_bytes = base64.b64decode(audio_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Audio must be valid base64 data") from exc
    if not audio_bytes or len(audio_bytes) > _MAX_TRANSCRIPTION_BYTES:
        raise ValueError("Audio must be non-empty and no larger than 15 MB")
    model = config.voice_text_model
    payload = {
        "model": model,
        "input_audio": {"data": audio_base64, "format": audio_format},
    }
    started = time.perf_counter()
    try:
        response, _ = await asyncio.to_thread(
            _audio_post, "/transcriptions", payload, config.openrouter_api_key,
            config.provider_timeout_seconds, 2 * 1024 * 1024,
            "transcription", model,
        )
        decoded = json.loads(response.decode("utf-8"))
        text = decoded.get("text") if isinstance(decoded, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise OpenRouterAudioError("transcription", model, "invalid provider response")
        logger.info("OpenRouter transcription succeeded", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        return text.strip()
    except OpenRouterAudioError as exc:
        logger.warning("OpenRouter transcription failed", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "provider_status_code": exc.status_code, "error_category": exc.category,
            "retryable": exc.retryable,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        raise
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        error = OpenRouterAudioError("transcription", model, "invalid provider response")
        logger.warning("OpenRouter transcription failed", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "error_category": error.category,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        raise error from exc
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        error = _audio_error("transcription", model, exc)
        logger.warning("OpenRouter transcription failed", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "provider_status_code": error.status_code, "error_category": error.category,
            "retryable": error.retryable,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        raise error from exc


async def synthesize_voice_audio(
    text: str, settings: Settings | None = None,
) -> tuple[bytes, str]:
    """Synthesize speech with the Voice agent's configured model."""
    config = settings or load_settings(require_api_key=False)
    if not config.openrouter_api_key:
        raise ConfigurationError("OPENROUTER_API_KEY is required for voice output")
    if not text.strip() or len(text) > 4000:
        raise ValueError("Speech text must be non-empty and no longer than 4000 characters")
    model = config.models[AgentName.VOICE]
    started = time.perf_counter()
    try:
        audio, content_type = await asyncio.to_thread(
            _audio_post, "/speech",
            {"model": model, "input": text, "response_format": "mp3"},
            config.openrouter_api_key, config.provider_timeout_seconds, _MAX_SPEECH_BYTES,
            "speech synthesis", model,
        )
        if not audio or not content_type.startswith("audio/"):
            raise OpenRouterAudioError("speech synthesis", model, "invalid provider response")
        logger.info("OpenRouter speech synthesis succeeded", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        return audio, content_type
    except OpenRouterAudioError as exc:
        logger.warning("OpenRouter speech synthesis failed", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "provider_status_code": exc.status_code, "error_category": exc.category,
            "retryable": exc.retryable,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        raise
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        error = _audio_error("speech synthesis", model, exc)
        logger.warning("OpenRouter speech synthesis failed", extra={
            "agent": AgentName.VOICE.value, "model": model,
            "provider_status_code": error.status_code, "error_category": error.category,
            "retryable": error.retryable,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        })
        raise error from exc


def _audio_post(path: str, payload: dict[str, object], api_key: str,
                timeout: float, max_bytes: int, operation: str,
                model: str) -> tuple[bytes, str]:
    request = Request(
        f"{_OPENROUTER_AUDIO_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        content_type = response.headers.get_content_type()
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise OpenRouterAudioError(operation, model, "provider response exceeded size limit")
        return body, content_type


def _audio_error(operation: str, model: str, exc: Exception) -> OpenRouterAudioError:
    status = exc.code if isinstance(exc, HTTPError) else None
    if status == 429:
        category = "rate limited"
    elif status in {401, 403}:
        category = "authentication rejected"
    elif status in {408, 425} or (status is not None and status >= 500):
        category = "temporary provider failure"
    elif status is not None:
        category = "provider rejected request"
    elif isinstance(exc, (TimeoutError, socket.timeout)) or (
        isinstance(exc, URLError) and isinstance(exc.reason, (TimeoutError, socket.timeout))
    ):
        category = "network timeout"
    else:
        category = "network error"
    return OpenRouterAudioError(
        operation, model, category, status,
        retryable=(status in {408, 409, 425, 429} or (status is not None and status >= 500)
                   or status is None),
    )


def _configured_secrets(config: Settings | None) -> list[str]:
    if config is None:
        return []
    return [key for key in (
        config.openrouter_api_key,
        config.omniroute_api_key,
        config.nvidia_api_key,
    ) if key]


async def execute_openrouter_task(
    agent_name: AgentName,
    instructions: str,
    task: AgentTask,
    settings: Settings | None = None,
) -> AgentResult:
    """Try OpenRouter first, then OmniRoute, then NVIDIA's own Nemotron API.

    Secondary providers are only attempted after a transient/transport failure
    (or OpenRouter 402 credit exhaustion). Tool-dependent roles are never
    reported as complete through a chat-only fallback because that fallback
    cannot supply verified hosted tool evidence.
    """
    started = time.perf_counter()
    config: Settings | None = settings
    model_name = "unconfigured"
    actual_model = "unconfigured"
    attempts: list[ProviderAttemptMetadata] = []
    fallback_from = None
    fallback_reason = None
    provider_name = "openrouter"
    actual_provider: str | None = "openrouter"
    current_error: Exception | None = None
    result: AgentResult | None = None
    response = None
    try:
        config = config or load_settings(require_api_key=False)
        model_name = config.models.get(agent_name, "unconfigured")
        actual_model = model_name
        logger.info(
            "Model execution started",
            extra={"agent": agent_name.value, "task_id": str(task.task_id),
                   "workflow_id": str(task.workflow_id) if task.workflow_id else None,
                   "model": model_name},
        )
        prompt = (
            "Execute this structured task contract. Use its context as the only "
            "workflow inputs supplied. Return a valid AgentResult. Its `agent` "
            "field must exactly equal task.agent: this names your currently "
            "executing role, not a specialist you are assigning work to.\n"
            f"{task.model_dump_json(indent=2)}"
        )
        try:
            result, response = await _execute_openrouter_agent(
                config, agent_name, task, instructions, prompt, model_name
            )
            attempts.append(ProviderAttemptMetadata(
                provider="openrouter", model=model_name, success=True,
                duration_ms=round((time.perf_counter() - started) * 1000),
            ))
        except Exception as primary_error:
            current_error = primary_error
            attempts.append(_provider_attempt("openrouter", model_name, primary_error, started, config))

            # --- Second hop: OmniRoute (existing per-agent failover rules) ---
            omniroute_model = (config.omniroute_models or {}).get(agent_name) or model_name
            omniroute_configured = bool(config.omniroute_base_url and config.omniroute_api_key)
            status = _provider_status_code(primary_error)
            verified_route = (agent_name, omniroute_model) in _VERIFIED_OMNIROUTE_ROUTES
            failover_eligible = _is_provider_failover_eligible(primary_error)
            if status == 402:
                # 402 is eligible only after this exact agent/model previously
                # completed through the secondary gateway. A configured key/model
                # alone is not evidence of upstream access or credits.
                failover_eligible = verified_route
            if omniroute_configured and failover_eligible:
                fallback_from = "openrouter"
                fallback_reason = _failure_reason(primary_error)
                provider_name = "omniroute"
                actual_provider = None
                fallback_started = time.perf_counter()
                try:
                    result, actual_provider, actual_model = await _execute_omniroute_agent(
                        config, agent_name, task, instructions, prompt, omniroute_model
                    )
                    # The gateway is a chat endpoint; it cannot prove that an
                    # OpenRouter hosted tool ran. Reject tool-dependent work unless
                    # real execution evidence is supplied by the response path.
                    _validate_secondary_tool_evidence(agent_name, result)
                    attempts.append(ProviderAttemptMetadata(
                        provider="omniroute", model=actual_model, success=True,
                        duration_ms=round((time.perf_counter() - fallback_started) * 1000),
                    ))
                    _VERIFIED_OMNIROUTE_ROUTES.add((agent_name, omniroute_model))
                except Exception as fallback_error:
                    current_error = fallback_error
                    result = None
                    attempts.append(_provider_attempt(
                        "omniroute", omniroute_model, fallback_error, fallback_started, config
                    ))

            # --- Third hop: NVIDIA's own API (Nemotron) ---
            # A direct NVIDIA key is independent from OpenRouter/OmniRoute, so
            # credit exhaustion (402) is allowed to try this hop too.
            if result is None and config.nvidia_api_key:
                nvidia_error = current_error or primary_error
                nvidia_status = _provider_status_code(nvidia_error)
                nvidia_eligible = (
                    _is_provider_failover_eligible(nvidia_error) or nvidia_status == 402
                )
                if nvidia_eligible:
                    if fallback_from is None:
                        fallback_from = "openrouter"
                        fallback_reason = _failure_reason(primary_error)
                    elif provider_name != "nvidia":
                        fallback_from = provider_name
                        fallback_reason = _failure_reason(nvidia_error)
                    provider_name = "nvidia"
                    actual_provider = "nvidia"
                    actual_model = config.nvidia_model
                    fallback_started = time.perf_counter()
                    try:
                        result, actual_model = await _execute_nvidia_agent(
                            config, agent_name, task, instructions, prompt, config.nvidia_model
                        )
                        _validate_secondary_tool_evidence(
                            agent_name, result, provider_label="NVIDIA"
                        )
                        attempts.append(ProviderAttemptMetadata(
                            provider="nvidia", model=actual_model, success=True,
                            duration_ms=round((time.perf_counter() - fallback_started) * 1000),
                        ))
                    except Exception as nvidia_failure:
                        current_error = nvidia_failure
                        result = None
                        attempts.append(_provider_attempt(
                            "nvidia", config.nvidia_model, nvidia_failure,
                            fallback_started, config,
                        ))

            if result is None:
                # Preserve the original error type/status when no fallback
                # provider was configured or eligible.
                raise current_error or primary_error

        if result.agent != agent_name:
            raise ValueError(
                f"Response agent mismatch: expected {agent_name.value}, got {result.agent.value}"
            )
        if agent_name == AgentName.RESEARCH:
            if response is None:
                raise RuntimeError(
                    "Secondary chat providers did not provide web-search execution evidence"
                )
            search_count, sources = _research_evidence(response)
            if search_count < 1 or not sources:
                raise RuntimeError(
                    "OpenRouter web search returned no verifiable URL citations; "
                    "research cannot be reported as complete"
                )
            result = result.model_copy(update={
                "output": {
                    **result.output,
                    "sources": sources,
                    "tool_execution": {
                        "web_search_requests": search_count,
                        "verified_source_count": len(sources),
                    },
                }
            })
        metadata = ExecutionMetadata(
            model=actual_model,
            success=True,
            duration_ms=round((time.perf_counter() - started) * 1000),
            agent=agent_name,
            task_id=task.task_id,
            workflow_id=task.workflow_id,
            attempt=task.attempt,
            provider=provider_name,
            actual_provider=actual_provider,
            fallback_from=fallback_from,
            fallback_reason=fallback_reason,
            provider_attempts=attempts,
        )
        logger.info(
            "Model execution succeeded",
            extra={"agent": agent_name.value, "task_id": str(task.task_id),
                   "workflow_id": str(task.workflow_id) if task.workflow_id else None,
                   "model": model_name, "provider": provider_name,
                   "actual_provider": actual_provider,
                   "fallback_from": fallback_from, "fallback_reason": fallback_reason,
                   "duration_ms": metadata.duration_ms,
                   "tool_execution": result.output.get("tool_execution")},
        )
        return result.model_copy(update={"execution": metadata})
    except Exception as exc:
        api_keys = _configured_secrets(config)
        safe_message = (
            attempts[-1].error if attempts and attempts[-1].error
            else _safe_provider_error_message(exc, "")
        )
        for api_key in api_keys:
            safe_message = safe_message.replace(api_key, "[REDACTED]")
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) and config is not None:
            provider_label = {
                "openrouter": "OpenRouter", "omniroute": "OmniRoute", "nvidia": "NVIDIA",
            }.get(provider_name, provider_name.capitalize())
            safe_message = (f"{provider_label} execution timed out after "
                            f"{config.provider_timeout_seconds:g} seconds")
        retryable = _is_retryable(exc)
        if current_error is not None and _provider_status_code(current_error) == 402:
            retryable = False
        metadata = ExecutionMetadata(
            model=actual_model,
            success=False,
            duration_ms=round((time.perf_counter() - started) * 1000),
            agent=agent_name,
            task_id=task.task_id,
            workflow_id=task.workflow_id,
            provider_status_code=_provider_status_code(exc),
            attempt=task.attempt,
            provider=provider_name,
            actual_provider=actual_provider,
            fallback_from=fallback_from,
            fallback_reason=fallback_reason,
            provider_attempts=attempts,
            retryable=retryable,
            error_type=type(exc).__name__,
            error=safe_message,
        )
        logger.error(
            "Model execution failed",
            extra={"agent": agent_name.value, "task_id": str(task.task_id),
                   "workflow_id": str(task.workflow_id) if task.workflow_id else None,
                   "model": model_name, "provider": provider_name,
                   "actual_provider": actual_provider,
                   "fallback_from": fallback_from,
                   "provider_status_code": metadata.provider_status_code,
                   "duration_ms": metadata.duration_ms,
                   "attempt": task.attempt, "retryable": retryable,
                   "error_type": metadata.error_type, "error": safe_message},
        )
        raise OpenRouterExecutionError(metadata) from exc


async def _execute_openrouter_agent(
    config: Settings, agent_name: AgentName, task: AgentTask,
    instructions: str, prompt: str, model_name: str,
) -> tuple[AgentResult, object | None]:
    if agent_name in {AgentName.BUILDER, AgentName.DATA}:
        if not config.openrouter_api_key:
            raise ConfigurationError("OPENROUTER_API_KEY is required for hosted tool execution")
        shell_prompt = (
            prompt + "\nReturn only a JSON object matching AgentResult with keys "
            "agent, summary, output, and handoff_to. Use null for no handoff. "
            "Do not wrap the JSON in markdown."
        )
        result, _ = await asyncio.wait_for(asyncio.to_thread(
            _execute_hosted_shell, model=model_name, instructions=instructions,
            prompt=shell_prompt, api_key=config.openrouter_api_key,
            timeout=config.provider_timeout_seconds,
        ), timeout=config.provider_timeout_seconds)
        return result, None
    model = model_for(agent_name, config)
    client_agent = Agent(
        model, name=agent_name.value, instructions=instructions,
        output_type=AgentResult, deps_type=None,
    )
    tools = _server_tools_for(agent_name)
    model_settings = {
        "max_tokens": _MAX_OUTPUT_TOKENS[agent_name],
    }
    if tools:
        model_settings["extra_body"] = {
            "tools": tools, "usage": {"include": True}, "max_tool_calls": 3,
        }
    request = (client_agent.run(prompt, model_settings=model_settings)
               if model_settings else client_agent.run(prompt))
    response = await asyncio.wait_for(request, timeout=config.provider_timeout_seconds)
    return response.output, response


async def _execute_omniroute_agent(
    config: Settings, agent_name: AgentName, task: AgentTask,
    instructions: str, prompt: str, model_name: str,
) -> tuple[AgentResult, str | None, str]:
    """Call the explicitly configured local OmniRoute OpenAI-compatible gateway."""
    if not config.omniroute_base_url or not config.omniroute_api_key:
        raise ConfigurationError("OmniRoute is not configured")
    payload = json.dumps({
        "model": model_name,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt + (
                "\nReturn only JSON matching AgentResult: agent, summary, output, handoff_to."
            )},
        ],
        "stream": False,
    }).encode("utf-8")
    request = Request(
        f"{config.omniroute_base_url}/v1/chat/completions", data=payload,
        headers={
            "Authorization": f"Bearer {config.omniroute_api_key}",
            "Content-Type": "application/json",
            "x-omniroute-no-log": "true",
            "x-omniroute-no-memory": "true",
            "X-OmniRoute-No-Cache": "true",
        }, method="POST",
    )
    raw, headers = await asyncio.wait_for(asyncio.to_thread(
        _omniroute_post, request, config.provider_timeout_seconds,
    ), timeout=config.provider_timeout_seconds)
    try:
        envelope = json.loads(raw.decode("utf-8"))
        content = envelope["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("missing assistant content")
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:].strip()
        result = AgentResult.model_validate_json(text)
    except Exception as exc:
        raise ValueError("OmniRoute returned malformed AgentResult JSON") from exc
    if result.agent != agent_name:
        raise ValueError("OmniRoute returned a mismatched agent identifier")
    actual_provider = headers.get("X-OmniRoute-Provider") or None
    actual_model = headers.get("X-OmniRoute-Model") or model_name
    logger.info("OmniRoute execution succeeded", extra={
        "agent": agent_name.value, "task_id": str(task.task_id),
        "model": actual_model,
        "actual_provider": actual_provider,
        "fallback_attempts": headers.get("X-OmniRoute-Fallback-Attempts"),
    })
    return result, actual_provider, actual_model


async def _execute_nvidia_agent(
    config: Settings, agent_name: AgentName, task: AgentTask,
    instructions: str, prompt: str, model_name: str,
) -> tuple[AgentResult, str]:
    """Call NVIDIA's own OpenAI-compatible API with the configured Nemotron model."""
    if not config.nvidia_api_key:
        raise ConfigurationError("NVIDIA_API_KEY is not configured")
    payload = json.dumps({
        "model": model_name,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt + (
                "\nReturn only JSON matching AgentResult: agent, summary, output, handoff_to."
            )},
        ],
        "stream": False,
        "max_tokens": _MAX_OUTPUT_TOKENS.get(agent_name, 2048),
    }).encode("utf-8")
    request = Request(
        f"{config.nvidia_base_url}/chat/completions", data=payload,
        headers={
            "Authorization": f"Bearer {config.nvidia_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }, method="POST",
    )
    raw = await asyncio.wait_for(asyncio.to_thread(
        _nvidia_post, request, config.provider_timeout_seconds,
    ), timeout=config.provider_timeout_seconds)
    try:
        envelope = json.loads(raw.decode("utf-8"))
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("missing choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            raise ValueError("missing assistant content")
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:].strip()
        result = AgentResult.model_validate_json(text)
    except Exception as exc:
        raise ValueError("NVIDIA returned malformed AgentResult JSON") from exc
    if result.agent != agent_name:
        raise ValueError("NVIDIA returned a mismatched agent identifier")
    actual_model = (
        str(envelope.get("model")) if isinstance(envelope, dict) and envelope.get("model")
        else model_name
    )
    logger.info("NVIDIA execution succeeded", extra={
        "agent": agent_name.value, "task_id": str(task.task_id),
        "model": actual_model,
    })
    return result, actual_model


def _nvidia_post(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        body = response.read(_MAX_AGENT_RESPONSE_BYTES + 1)
    if len(body) > _MAX_AGENT_RESPONSE_BYTES:
        raise ValueError("NVIDIA response exceeded size limit")
    return body


def _provider_attempt(
    provider: str, model: str, exc: Exception, started: float, config: Settings,
) -> ProviderAttemptMetadata:
    message = _safe_provider_error_message(exc)
    for secret in _configured_secrets(config):
        message = message.replace(secret, "[REDACTED]")
    return ProviderAttemptMetadata(
        provider=provider,
        model=model,
        success=False,
        duration_ms=round((time.perf_counter() - started) * 1000),
        provider_status_code=_provider_status_code(exc),
        retryable=_is_retryable(exc),
        error_type=type(exc).__name__,
        error=message,
    )


def _is_provider_failover_eligible(exc: Exception) -> bool:
    """Only transport/transient HTTP failures trigger a provider switch."""
    status = _provider_status_code(exc)
    if status is not None:
        return status in {408, 409, 425, 429} or status >= 500
    if isinstance(exc, HTTPError):
        return False
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, URLError, OSError)):
        return True
    name = type(exc).__name__.lower()
    return any(token in name for token in ("timeout", "connect", "connection", "network"))


def _validate_secondary_tool_evidence(
    agent: AgentName, result: AgentResult, *, provider_label: str = "OmniRoute",
) -> None:
    """Never let a chat-only fallback claim OpenRouter-hosted tool execution."""
    if agent == AgentName.RESEARCH:
        raise RuntimeError(
            f"{provider_label} chat fallback cannot provide verified web-search execution evidence"
        )
    if agent in {AgentName.BUILDER, AgentName.DATA}:
        raise RuntimeError(
            f"{provider_label} chat fallback cannot provide verified hosted-shell execution evidence"
        )


def _omniroute_post(request: Request, timeout: float) -> tuple[bytes, dict[str, str]]:
    with urlopen(request, timeout=timeout) as response:
        body = response.read(_MAX_AGENT_RESPONSE_BYTES + 1)
        if len(body) > _MAX_AGENT_RESPONSE_BYTES:
            raise ValueError("OmniRoute response exceeded size limit")
        headers = {key: value for key, value in response.headers.items()
                   if key.lower().startswith("x-omniroute-")}
        return body, headers


def _failure_reason(exc: Exception) -> str:
    status = _provider_status_code(exc)
    if status == 429:
        return "rate_limit_429"
    if status == 402:
        return "payment_required_402"
    if status is not None and status >= 500:
        return f"provider_5xx_{status}"
    if status is not None:
        return f"provider_status_{status}"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "network_timeout"
    if isinstance(exc, (ConnectionError, URLError, OSError)):
        return "network_error"
    return type(exc).__name__.lower()


def _safe_provider_error_message(exc: Exception, api_key: str = "") -> str:
    """Retain a bounded provider explanation without storing its raw response body."""
    message = str(exc)
    if isinstance(exc, HTTPError):
        try:
            body = exc.read(8192)
            payload = json.loads(body.decode("utf-8")) if body else None
        except Exception:
            # Error-body decoding must never replace the original provider failure.
            payload = None
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            provider_message = error.get("message")
            metadata = error.get("metadata")
            limit_source = metadata.get("limit_source") if isinstance(metadata, dict) else None
            if isinstance(provider_message, str) and provider_message.strip():
                message = provider_message.strip()
                if isinstance(limit_source, str) and limit_source.strip():
                    message += f" (provider limit source: {limit_source.strip()[:100]})"
    if api_key:
        message = message.replace(api_key, "[REDACTED]")
    return str(safe_event_value(message))[:1000]


def _is_retryable(exc: Exception) -> bool:
    """Classify common transient provider failures; unknown/config errors fail closed."""
    status = _provider_status_code(exc)
    if status is not None:
        return status in {408, 409, 425, 429} or status >= 500
    # urllib.error.HTTPError is also an OSError. Check it before the generic
    # network branch so permanent HTTP 4xx failures are not retried as outages.
    if isinstance(exc, HTTPError):
        return False
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    name = type(exc).__name__.lower()
    return any(token in name for token in (
        "timeout", "connect", "connection", "network", "protocol", "ratelimit"
    ))


def _provider_status_code(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None and isinstance(exc, HTTPError):
        status = exc.code
    response = getattr(exc, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    if status is None:
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            status = body.get("code") or body.get("status_code")
    try:
        parsed = int(status) if status is not None else None
    except (TypeError, ValueError):
        return None
    return parsed if parsed is not None and 100 <= parsed <= 599 else None


def _server_tools_for(agent: AgentName) -> list[dict[str, object]]:
    """Return only hosted tools appropriate for this role."""
    if agent == AgentName.RESEARCH:
        return [{"type": "openrouter:web_search", "parameters": {"max_results": 5}}]
    return []


def _research_evidence(response: object) -> tuple[int, list[dict[str, str]]]:
    """Extract provider-reported search counts and URL citations from response messages."""
    messages = getattr(response, "all_messages", lambda: [])()
    searches = 0
    sources: dict[str, dict[str, str]] = {}
    for message in messages:
        message_parts = [message, *getattr(message, "parts", ())]
        for part in message_parts:
            details = getattr(part, "provider_details", None) or {}
            if not isinstance(details, dict):
                continue
            tool_use = details.get("server_tool_use")
            if isinstance(tool_use, dict):
                searches += int(tool_use.get("web_search_requests") or 0)
            for annotation in details.get("annotations", ()):
                citation = annotation.get("url_citation") if isinstance(annotation, dict) else None
                if not isinstance(citation, dict):
                    continue
                url = citation.get("url")
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    sources[url] = {"url": url, "title": str(citation.get("title") or url)[:300]}
    return searches, list(sources.values())


def _execute_hosted_shell(
    *, model: str, instructions: str, prompt: str, api_key: str, timeout: float,
) -> tuple[AgentResult, int]:
    """Execute a bounded task in OpenRouter's isolated hosted shell."""
    payload = {
        "model": model,
        "input": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt},
        ],
        "tools": [{
            "type": "openrouter:shell",
            "parameters": {"engine": "openrouter"},
        }],
        "max_tool_calls": 6,
        "text": {"format": {"type": "json_object"}},
    }
    request = Request(
        _OPENROUTER_RESPONSES_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        body = response.read(_MAX_AGENT_RESPONSE_BYTES + 1)
    if len(body) > _MAX_AGENT_RESPONSE_BYTES:
        raise ValueError("OpenRouter response exceeded the configured size limit")
    decoded = json.loads(body.decode("utf-8"))
    output_items = decoded.get("output", []) if isinstance(decoded, dict) else []
    shell_calls = 0
    command_count = 0
    successful_commands = 0
    failed_commands = 0
    for item in output_items:
        if not isinstance(item, dict) or item.get("type") != "openrouter:shell":
            continue
        shell_calls += 1
        for command_result in item.get("output", []):
            if not isinstance(command_result, dict):
                continue
            outcome = command_result.get("outcome")
            if not isinstance(outcome, dict):
                continue
            command_count += 1
            if outcome.get("type") == "exit" and outcome.get("exit_code") == 0:
                successful_commands += 1
            else:
                failed_commands += 1
    output_text = decoded.get("output_text") if isinstance(decoded, dict) else None
    if not isinstance(output_text, str):
        for item in output_items:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for content in item.get("content", []):
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    output_text = content["text"]
    if not isinstance(output_text, str) or not output_text.strip():
        raise ValueError("OpenRouter returned no structured agent output")
    result = AgentResult.model_validate_json(output_text)
    if shell_calls < 1 or command_count < 1:
        raise RuntimeError("Hosted shell returned no command execution evidence")
    if successful_commands < 1:
        raise RuntimeError("Hosted shell commands did not complete successfully")
    result = result.model_copy(update={
        "output": {
            **result.output,
            "tool_execution": {
                "hosted_shell_calls": shell_calls,
                "hosted_shell_commands": command_count,
                "successful_shell_commands": successful_commands,
                "failed_shell_commands": failed_commands,
            },
        }
    })
    return result, shell_calls
