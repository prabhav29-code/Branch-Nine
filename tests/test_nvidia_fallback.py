"""OpenRouter -> OmniRoute -> NVIDIA (Nemotron) fallback chain tests."""

import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from uuid import uuid4

from agency.config import load_settings
from agency.contracts import AgentName, AgentResult, AgentTask
from agency.providers import OpenRouterExecutionError, execute_openrouter_task


def _chat_body(agent: AgentName, summary: str, output: dict | None = None) -> bytes:
    return json.dumps({
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "choices": [{"message": {"content": json.dumps({
            "agent": agent.value,
            "summary": summary,
            "output": output or {},
            "handoff_to": None,
        })}}],
    }).encode()


class NvidiaFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from agency.providers import _VERIFIED_OMNIROUTE_ROUTES
        _VERIFIED_OMNIROUTE_ROUTES.clear()
        self.settings = load_settings(
            Path(__file__).parents[1] / ".env.example", require_api_key=False
        )

    def _config(self, **updates):
        base = replace(
            self.settings,
            openrouter_api_key="test-openrouter-key",
            nvidia_api_key="nvapi-test-secret-key",
        )
        return replace(base, **updates)

    async def test_nvidia_used_when_openrouter_and_unconfigured_omniroute_fail(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write brief")
        class RateLimited(Exception):
            status_code = 429
        config = self._config()
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=RateLimited("busy")))
        request_seen = []

        def fake_post(request, timeout):
            request_seen.append((request, timeout))
            return _chat_body(AgentName.CONTENT, "Draft from Nemotron")

        with patch("agency.providers.Agent", return_value=fake_agent), patch(
            "agency.providers._nvidia_post", side_effect=fake_post
        ) as nvidia_post:
            result = await execute_openrouter_task(
                AgentName.CONTENT, "Content role", task, config
            )

        self.assertEqual(result.summary, "Draft from Nemotron")
        self.assertEqual(result.execution.provider, "nvidia")
        self.assertEqual(result.execution.model, config.nvidia_model)
        self.assertEqual(result.execution.fallback_from, "openrouter")
        self.assertEqual(result.execution.fallback_reason, "rate_limit_429")
        self.assertEqual(
            [attempt.provider for attempt in result.execution.provider_attempts],
            ["openrouter", "nvidia"],
        )
        self.assertEqual(
            [attempt.success for attempt in result.execution.provider_attempts],
            [False, True],
        )
        nvidia_post.assert_called_once()
        request = request_seen[0][0]
        self.assertEqual(
            request.full_url, "https://integrate.api.nvidia.com/v1/chat/completions"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer nvapi-test-secret-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], config.nvidia_model)
        self.assertFalse(payload["stream"])

    async def test_chain_tries_omniroute_then_nvidia_when_gateway_fails(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.QA, objective="Review")
        class RateLimited(Exception):
            status_code = 429
        config = self._config(
            omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
            omniroute_models={AgentName.QA: "configured/qa-route"},
        )
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=RateLimited("busy")))
        gateway_error = HTTPError(
            "http://gateway/v1/chat/completions", 503, "Unavailable", {}, None
        )
        with patch("agency.providers.Agent", return_value=fake_agent), patch(
            "agency.providers._omniroute_post", side_effect=gateway_error
        ) as omniroute_post, patch(
            "agency.providers._nvidia_post",
            return_value=_chat_body(AgentName.QA, "Review from Nemotron"),
        ) as nvidia_post:
            result = await execute_openrouter_task(AgentName.QA, "QA role", task, config)

        self.assertEqual(result.execution.provider, "nvidia")
        self.assertEqual(result.execution.fallback_from, "omniroute")
        self.assertEqual(result.execution.fallback_reason, "provider_5xx_503")
        self.assertEqual(
            [attempt.provider for attempt in result.execution.provider_attempts],
            ["openrouter", "omniroute", "nvidia"],
        )
        self.assertEqual(
            [attempt.provider_status_code for attempt in result.execution.provider_attempts],
            [429, 503, None],
        )
        omniroute_post.assert_called_once()
        nvidia_post.assert_called_once()

    async def test_openrouter_402_uses_nvidia_when_direct_key_is_configured(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.CEO, objective="Decide")
        payment_error = HTTPError(
            "https://openrouter.ai/api/v1/chat/completions", 402, "Payment Required", {},
            io.BytesIO(b'{"error":{"message":"no credits"}}'),
        )
        config = self._config()
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=payment_error)
        )), patch(
            "agency.providers._nvidia_post",
            return_value=_chat_body(AgentName.CEO, "Decision from Nemotron"),
        ):
            result = await execute_openrouter_task(
                AgentName.CEO, "CEO role", task, config
            )
        self.assertEqual(result.execution.provider, "nvidia")
        self.assertEqual(result.execution.fallback_reason, "payment_required_402")
        self.assertEqual(result.execution.provider_attempts[0].provider_status_code, 402)

    async def test_research_cannot_claim_verified_sources_from_nvidia_chat(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.RESEARCH, objective="Find sources")
        class RateLimited(Exception):
            status_code = 429
        fabricated = _chat_body(AgentName.RESEARCH, "Made up findings", {
            "sources": [{"url": "https://fake.example", "title": "Fake"}],
            "tool_execution": {"web_search_requests": 99},
        })
        config = self._config()
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=RateLimited("busy"))
        )), patch("agency.providers._nvidia_post", return_value=fabricated) as nvidia_post:
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.RESEARCH, "Research role", task, config
                )
        nvidia_post.assert_called_once()
        metadata = caught.exception.metadata
        self.assertFalse(metadata.success)
        self.assertEqual(metadata.provider, "nvidia")
        self.assertIn("cannot provide verified web-search", metadata.error)
        self.assertEqual(metadata.provider_attempts[-1].provider, "nvidia")
        self.assertFalse(metadata.provider_attempts[-1].success)
        self.assertFalse(metadata.retryable)

    async def test_builder_cannot_claim_hosted_shell_evidence_from_nvidia_chat(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.BUILDER, objective="Write code")
        fake_result = _chat_body(AgentName.BUILDER, "Code", {
            "tool_execution": {"hosted_shell_calls": 1, "successful_shell_commands": 1},
        })
        config = self._config()
        # Builder avoids pydantic-ai Agent; make OpenRouter's hosted shell fail.
        shell_failure = HTTPError(
            "https://openrouter.ai/api/v1/responses", 429, "Limited", {}, None
        )
        with patch("agency.providers.urlopen", side_effect=shell_failure), patch(
            "agency.providers._nvidia_post", return_value=fake_result
        ):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.BUILDER, "Builder role", task, config
                )
        self.assertEqual(caught.exception.metadata.provider, "nvidia")
        self.assertIn("cannot provide verified hosted-shell", caught.exception.metadata.error)

    async def test_nvidia_failure_is_recorded_and_key_is_redacted(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write")
        class RateLimited(Exception):
            status_code = 429
        config = self._config()
        leaky_failure = ConnectionError(
            f"NVIDIA connection failed with key {config.nvidia_api_key}"
        )
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=RateLimited("busy"))
        )), patch("agency.providers._nvidia_post", side_effect=leaky_failure):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(AgentName.CONTENT, "Content", task, config)
        metadata = caught.exception.metadata
        self.assertEqual(metadata.provider, "nvidia")
        self.assertEqual(
            [attempt.provider for attempt in metadata.provider_attempts],
            ["openrouter", "nvidia"],
        )
        self.assertNotIn(config.nvidia_api_key, metadata.error)
        self.assertNotIn(config.nvidia_api_key, metadata.provider_attempts[-1].error)
        self.assertTrue(metadata.retryable)

    async def test_nvidia_requires_api_key_and_uses_safe_defaults(self) -> None:
        self.assertIsNone(self.settings.nvidia_api_key)
        self.assertEqual(
            self.settings.nvidia_base_url, "https://integrate.api.nvidia.com/v1"
        )
        self.assertEqual(
            self.settings.nvidia_model, "nvidia/nemotron-3-ultra-550b-a55b"
        )


if __name__ == "__main__":
    unittest.main()
