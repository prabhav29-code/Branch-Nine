"""Offline tests for OpenRouter configuration and the centralized provider."""

import os
import asyncio
from dataclasses import replace
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from dotenv import dotenv_values

from agency.config import (
    ConfigurationError, MODEL_ENV_NAMES, Settings, load_retry_policy, load_settings,
)
from agency.contracts import AgentName, AgentResult, AgentTask
from agency.providers import (
    OpenRouterAudioError,
    OpenRouterExecutionError,
    execute_openrouter_task,
    model_for,
    synthesize_voice_audio,
    transcribe_voice_audio,
)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from agency.providers import _VERIFIED_OMNIROUTE_ROUTES
        _VERIFIED_OMNIROUTE_ROUTES.clear()
        self.settings = Settings(
            openrouter_api_key="test-key-do-not-log",
            models={
                AgentName.CEO: "nvidia/nemotron-3-ultra-550b-a55b:free",
                AgentName.PLANNER: "liquid/lfm-3-1.7b:free",
                AgentName.RESEARCH: "google/gemma-4-26b-a4b-it:free",
                AgentName.BUILDER: "recursive/flint-v1.1:free",
                AgentName.DATA: "recursive/flint-v1.0:free",
                AgentName.CONTENT: "google/gemma-4-31b-it:free",
                AgentName.QA: "perplexity/pplx-decider-v1.3:free",
                AgentName.MONITOR: "google/gemma-4-31b-it:free",
                AgentName.VOICE: "fish-audio/s3-pro:free",
            },
            voice_text_model="fish-audio/transcribe-2-pro:free",
        )

    def test_configured_model_is_selected_for_each_agent(self) -> None:
        example = dotenv_values(Path(__file__).parents[1] / ".env.example")
        loaded = load_settings(Path(__file__).parents[1] / ".env.example", require_api_key=False)
        self.assertEqual(loaded.models[AgentName.CEO], "nvidia/nemotron-3-ultra-550b-a55b:free")
        self.assertEqual(loaded.models[AgentName.CONTENT], "google/gemma-4-31b-it:free")
        for agent, env_name in MODEL_ENV_NAMES.items():
            with self.subTest(agent=agent):
                self.assertEqual(self.settings.models[agent], example[env_name])
                self.assertEqual(loaded.models[agent], example[env_name])
                self.assertEqual(model_for(agent, self.settings).model_name,
                                 self.settings.models[agent])

    def test_planner_prompt_separates_its_role_and_requires_a_compact_execution_plan(self) -> None:
        from agency.agents.planner import get_agent
        instructions = get_agent(self.settings).instructions
        self.assertIn("top-level AgentResult.agent field must be exactly planner", instructions)
        self.assertIn("at most four steps", instructions)
        self.assertIn("output.plan exactly as", instructions)
        self.assertIn("comparison/ranking/quantitative analysis to data", instructions)

    def test_key_can_be_loaded_from_environment_without_real_dotenv(self) -> None:
        example_path = Path(__file__).parents[1] / ".env.example"
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-env-key"}):
            config = load_settings(example_path)
        self.assertEqual(config.openrouter_api_key, "test-env-key")

    def test_process_model_variables_override_dotenv_configuration(self) -> None:
        example_path = Path(__file__).parents[1] / ".env.example"
        with patch.dict(os.environ, {
            "OPENROUTER_API_KEY": "test-env-key",
            "CEO_MODEL": "test/ceo-override",
        }):
            config = load_settings(example_path)
        self.assertEqual(config.models[AgentName.CEO], "test/ceo-override")
        self.assertEqual(config.models[AgentName.CONTENT], "google/gemma-4-31b-it:free")

    def test_omniroute_configuration_is_optional_and_openrouter_stays_primary(self) -> None:
        example_path = Path(__file__).parents[1] / ".env.example"
        config = load_settings(example_path, require_api_key=False)
        self.assertEqual(config.primary_provider, "openrouter")
        self.assertIsNone(config.omniroute_base_url)
        with patch.dict(os.environ, {
            "AGENCY_PRIMARY_PROVIDER": "omniroute",
        }, clear=True):
            config = load_settings(example_path, require_api_key=False)
        self.assertEqual(config.primary_provider, "openrouter")

    async def test_openrouter_stays_first_even_when_omniroute_is_configured(self) -> None:
        import json
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write brief")
        config = replace(
            self.settings, primary_provider="omniroute",
            omniroute_base_url="http://127.0.0.1:20128", omniroute_api_key="local-test-key",
            omniroute_models={AgentName.CONTENT: "configured/content-route"},
        )
        response_body = json.dumps({"choices": [{"message": {"content": json.dumps({
            "agent": "content", "summary": "Draft ready", "output": {}, "handoff_to": None,
        })}}]}).encode()
        fake_agent = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            output=AgentResult(agent=AgentName.CONTENT, summary="Draft ready"),
        )))
        with patch("agency.providers.Agent", return_value=fake_agent), patch("agency.providers._omniroute_post", return_value=(response_body, {
            "X-OmniRoute-Provider": "configured-provider",
            "X-OmniRoute-Model": "configured/content-route",
        })) as post:
            result = await execute_openrouter_task(
                AgentName.CONTENT, "Content role", task, config
            )
        self.assertEqual(result.execution.provider, "openrouter")
        self.assertEqual(result.execution.model, self.settings.models[AgentName.CONTENT])
        post.assert_not_called()

    async def test_retryable_openrouter_failure_fails_over_once_and_records_provider(self) -> None:
        import json
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write brief")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
            omniroute_models={AgentName.CONTENT: "configured/content-route"},
        )
        class RateLimited(Exception):
            status_code = 429
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=RateLimited("busy")))
        response_body = json.dumps({"choices": [{"message": {"content": json.dumps({
            "agent": "content", "summary": "Draft ready", "output": {}, "handoff_to": None,
        })}}]}).encode()
        with patch("agency.providers.Agent", return_value=fake_agent), patch(
            "agency.providers._omniroute_post", return_value=(response_body, {
                "X-OmniRoute-Provider": "connected-provider",
            })
        ) as post:
            result = await execute_openrouter_task(
                AgentName.CONTENT, "Content role", task, config
            )
        self.assertEqual(fake_agent.run.await_count, 1)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(result.execution.provider, "omniroute")
        self.assertEqual(result.execution.fallback_from, "openrouter")
        self.assertEqual(result.execution.fallback_reason, "rate_limit_429")
        self.assertEqual(result.execution.model, "configured/content-route")
        self.assertEqual([attempt.provider for attempt in result.execution.provider_attempts],
                         ["openrouter", "omniroute"])
        self.assertEqual([attempt.success for attempt in result.execution.provider_attempts],
                         [False, True])

    async def test_failover_decisions_are_independent_per_agent(self) -> None:
        import json
        content_task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write")
        qa_task = AgentTask(task_id=uuid4(), agent=AgentName.QA, objective="Review")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
        )
        class RateLimited(Exception):
            status_code = 429
        content_failure = SimpleNamespace(run=AsyncMock(side_effect=RateLimited("busy")))
        qa_success = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            output=AgentResult(agent=AgentName.QA, summary="Review complete"),
        )))
        gateway_body = json.dumps({"choices": [{"message": {"content": json.dumps({
            "agent": "content", "summary": "Draft ready", "output": {},
            "handoff_to": None,
        })}}]}).encode()
        with patch("agency.providers.Agent", side_effect=[content_failure, qa_success]), patch(
            "agency.providers._omniroute_post", return_value=(gateway_body, {})
        ) as secondary:
            content = await execute_openrouter_task(
                AgentName.CONTENT, "Content", content_task, config
            )
            qa = await execute_openrouter_task(AgentName.QA, "QA", qa_task, config)
        self.assertEqual(content.execution.provider, "omniroute")
        self.assertEqual(qa.execution.provider, "openrouter")
        self.assertEqual(secondary.call_count, 1)

    async def test_fallback_failure_records_both_provider_attempts(self) -> None:
        from urllib.error import HTTPError
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
        )
        class RateLimited(Exception):
            status_code = 429
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=RateLimited("primary busy")))
        gateway_error = HTTPError("http://gateway/v1/chat/completions", 503,
                                   "Unavailable", {}, None)
        with patch("agency.providers.Agent", return_value=fake_agent), patch(
            "agency.providers._omniroute_post", side_effect=gateway_error
        ):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(AgentName.CONTENT, "Content", task, config)
        record = caught.exception.metadata
        self.assertFalse(record.success)
        self.assertEqual(record.provider, "omniroute")
        self.assertEqual([item.provider_status_code for item in record.provider_attempts],
                         [429, 503])
        self.assertTrue(record.retryable)

    async def test_402_requires_prior_verified_omniroute_route(self) -> None:
        import io
        import json
        from urllib.error import HTTPError
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
        )
        failure = HTTPError("https://openrouter.ai", 402, "Payment Required", {},
                            io.BytesIO(json.dumps({"error": {"message": "no credits"}}).encode()))
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=failure)
        )), patch("agency.providers._omniroute_post") as secondary:
            with self.assertRaises(OpenRouterExecutionError):
                await execute_openrouter_task(AgentName.CONTENT, "Content", task, config)
        secondary.assert_not_called()

    async def test_402_can_fail_over_after_same_agent_route_was_verified(self) -> None:
        import io
        import json
        from urllib.error import HTTPError
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
        )
        success = json.dumps({"choices": [{"message": {"content": json.dumps({
            "agent": "content", "summary": "Draft", "output": {}, "handoff_to": None,
        })}}]}).encode()
        rate_limited = RuntimeError("network protocol")
        rate_limited.status_code = 429
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=rate_limited)
        )), patch("agency.providers._omniroute_post", return_value=(success, {})):
            await execute_openrouter_task(AgentName.CONTENT, "Content", task, config)

        payment_error = HTTPError("https://openrouter.ai", 402, "Payment Required", {},
                                  io.BytesIO(b'{"error":{"message":"no credits"}}'))
        with patch("agency.providers.Agent", return_value=SimpleNamespace(
            run=AsyncMock(side_effect=payment_error)
        )), patch("agency.providers._omniroute_post", return_value=(success, {})) as secondary:
            result = await execute_openrouter_task(
                AgentName.CONTENT, "Content", task, config
            )
        self.assertEqual(result.execution.provider, "omniroute")
        self.assertEqual(result.execution.fallback_reason, "payment_required_402")
        self.assertEqual(result.execution.provider_attempts[0].provider_status_code, 402)
        secondary.assert_called_once()

    async def test_429_and_5xx_are_eligible_but_bad_output_is_not(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.QA, objective="Review")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
        )
        import json
        good = json.dumps({"choices": [{"message": {"content": json.dumps({
            "agent": "qa", "summary": "Review", "output": {}, "handoff_to": None,
        })}}]}).encode()
        for status in (429, 503):
            class Failure(Exception):
                status_code = status
            with self.subTest(status=status), patch(
                "agency.providers.Agent", return_value=SimpleNamespace(
                    run=AsyncMock(side_effect=Failure("temporary"))
                )
            ), patch("agency.providers._omniroute_post", return_value=(good, {})) as secondary:
                result = await execute_openrouter_task(AgentName.QA, "QA", task, config)
                self.assertEqual(result.execution.provider, "omniroute")
                secondary.assert_called_once()
        wrong = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            output=AgentResult(agent=AgentName.CEO, summary="Wrong role"),
        )))
        with patch("agency.providers.Agent", return_value=wrong), patch(
            "agency.providers._omniroute_post"
        ) as secondary:
            with self.assertRaises(OpenRouterExecutionError):
                await execute_openrouter_task(AgentName.QA, "QA", task, config)
        secondary.assert_not_called()

    async def test_payment_failure_does_not_trigger_provider_fallback(self) -> None:
        import io
        import json
        from urllib.error import HTTPError
        task = AgentTask(task_id=uuid4(), agent=AgentName.CONTENT, objective="Write brief")
        config = replace(
            self.settings, omniroute_base_url="http://127.0.0.1:20128",
            omniroute_api_key="local-test-key",
            omniroute_models={AgentName.CONTENT: "configured/content-route"},
        )
        failure = HTTPError("https://openrouter.ai", 402, "Payment Required", {},
                            io.BytesIO(json.dumps({"error": {"message": "no credits"}}).encode()))
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=failure))
        with patch("agency.providers.Agent", return_value=fake_agent), patch(
            "agency.providers._omniroute_post"
        ) as post:
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.CONTENT, "Content role", task, config
                )
        self.assertEqual(caught.exception.metadata.provider_status_code, 402)
        self.assertFalse(caught.exception.metadata.retryable)
        post.assert_not_called()

    async def test_execution_returns_typed_result_and_safe_metadata(self) -> None:
        task = AgentTask(
            task_id=uuid4(), agent=AgentName.RESEARCH, objective="Find facts",
            workflow_id=uuid4(),
            context={"scope": "current request"},
        )
        expected = AgentResult(agent=AgentName.RESEARCH, summary="Three findings")
        response = SimpleNamespace(
            output=expected,
            all_messages=lambda: [SimpleNamespace(
                provider_details={
                    "server_tool_use": {"web_search_requests": 1},
                    "annotations": [{"type": "url_citation", "url_citation": {
                        "url": "https://example.org/source", "title": "Source"
                    }}],
                },
                parts=[],
            )],
        )
        fake_agent = SimpleNamespace(run=AsyncMock(return_value=response))
        with patch("agency.providers.Agent", return_value=fake_agent) as agent_factory:
            result = await execute_openrouter_task(
                AgentName.RESEARCH, "Research role", task, self.settings
            )
        self.assertEqual(result.summary, "Three findings")
        self.assertEqual(result.execution.model, self.settings.models[AgentName.RESEARCH])
        self.assertEqual(result.execution.workflow_id, task.workflow_id)
        self.assertTrue(result.execution.success)
        self.assertGreaterEqual(result.execution.duration_ms, 0)
        self.assertIn('"scope": "current request"', fake_agent.run.await_args.args[0])
        self.assertIn("field must exactly equal task.agent", fake_agent.run.await_args.args[0])
        request_settings = fake_agent.run.await_args.kwargs["model_settings"]
        self.assertEqual(request_settings["extra_body"]["tools"][0]["type"],
                         "openrouter:web_search")
        self.assertEqual(request_settings["extra_body"]["max_tool_calls"], 3)
        self.assertEqual(request_settings["max_tokens"], 4096)
        self.assertEqual(result.output["sources"][0]["url"], "https://example.org/source")
        self.assertEqual(result.output["tool_execution"]["web_search_requests"], 1)
        agent_factory.assert_called_once()

    async def test_research_without_provider_search_evidence_fails_honestly(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.RESEARCH, objective="Find sources")
        fake_agent = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            output=AgentResult(agent=AgentName.RESEARCH, summary="Unsupported answer"),
            all_messages=lambda: [],
        )))
        with patch("agency.providers.Agent", return_value=fake_agent):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.RESEARCH, "Research role", task, self.settings
                )
        self.assertIn("no verifiable URL citations", caught.exception.metadata.error)
        self.assertFalse(caught.exception.metadata.success)

    async def test_builder_uses_centralized_responses_shell_and_records_execution(self) -> None:
        import json

        task = AgentTask(task_id=uuid4(), agent=AgentName.BUILDER, objective="Write and test code")
        captured = []

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return None
            def read(self, limit=-1):
                return json.dumps({
                    "output_text": json.dumps({
                        "agent": "builder", "summary": "Created and tested a function",
                        "output": {"code": "def add(a, b): return a + b", "test": "passed"},
                        "handoff_to": None,
                    }),
                    "output": [{
                        "type": "openrouter:shell",
                        "output": [{
                            "stdout": "2\\n", "stderr": "",
                            "outcome": {"type": "exit", "exit_code": 0},
                        }],
                    }],
                }).encode()

        def fake_urlopen(request, timeout):
            captured.append((request, timeout))
            return Response()

        with patch("agency.providers.urlopen", side_effect=fake_urlopen):
            result = await execute_openrouter_task(
                AgentName.BUILDER, "Builder role", task, self.settings
            )
        self.assertEqual(result.summary, "Created and tested a function")
        self.assertEqual(result.output["tool_execution"]["hosted_shell_calls"], 1)
        self.assertEqual(result.output["tool_execution"]["hosted_shell_commands"], 1)
        self.assertEqual(result.output["tool_execution"]["successful_shell_commands"], 1)
        self.assertEqual(result.output["tool_execution"]["failed_shell_commands"], 0)
        self.assertEqual(result.execution.model, self.settings.models[AgentName.BUILDER])
        self.assertEqual(captured[0][0].full_url,
                         "https://openrouter.ai/api/v1/responses")
        request_body = json.loads(captured[0][0].data)
        self.assertEqual(request_body["tools"], [{
            "type": "openrouter:shell",
            "parameters": {"engine": "openrouter"},
        }])
        self.assertEqual(request_body["max_tool_calls"], 6)

    async def test_hosted_shell_with_only_failed_commands_fails_honestly(self) -> None:
        import json

        task = AgentTask(task_id=uuid4(), agent=AgentName.DATA, objective="Run an analysis")

        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): return None
            def read(self, limit=-1):
                return json.dumps({
                    "output_text": json.dumps({
                        "agent": "data", "summary": "Analysis complete", "output": {},
                    }),
                    "output": [{
                        "type": "openrouter:shell",
                        "output": [{
                            "stdout": "", "stderr": "test failed",
                            "outcome": {"type": "exit", "exit_code": 1},
                        }],
                    }],
                }).encode()

        with patch("agency.providers.urlopen", return_value=Response()):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(AgentName.DATA, "Data role", task, self.settings)

        self.assertIn("did not complete successfully", caught.exception.metadata.error)
        self.assertFalse(caught.exception.metadata.retryable)

    async def test_hosted_shell_permanent_http_error_is_not_retryable(self) -> None:
        from urllib.error import HTTPError

        task = AgentTask(task_id=uuid4(), agent=AgentName.DATA, objective="Analyze a small dataset")
        failure = HTTPError(
            "https://openrouter.ai/api/v1/responses", 404, "Not Found", {}, None,
        )
        with patch("agency.providers.urlopen", side_effect=failure):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.DATA, "Data analyst role", task, self.settings
                )

        self.assertEqual(caught.exception.metadata.provider_status_code, 404)
        self.assertFalse(caught.exception.metadata.retryable)

    async def test_missing_key_fails_clearly_without_logging_secret(self) -> None:
        no_key = replace(self.settings, openrouter_api_key=None)
        task = AgentTask(task_id=uuid4(), agent=AgentName.CEO, objective="Hello")
        with self.assertRaises(ConfigurationError):
            model_for(AgentName.CEO, no_key)
        with self.assertRaises(OpenRouterExecutionError) as caught:
            await execute_openrouter_task(AgentName.CEO, "CEO role", task, no_key)
        self.assertIn("OPENROUTER_API_KEY", caught.exception.metadata.error)
        self.assertFalse(caught.exception.metadata.success)

    async def test_network_and_malformed_response_failures_are_reported(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.QA, objective="Review")
        fake_agent = SimpleNamespace(run=AsyncMock(side_effect=TimeoutError("network timeout")))
        with patch("agency.providers.Agent", return_value=fake_agent):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(AgentName.QA, "QA role", task, self.settings)
        self.assertEqual(caught.exception.metadata.error_type, "TimeoutError")
        self.assertTrue(caught.exception.metadata.retryable)
        self.assertIn("timed out", caught.exception.metadata.error)

        wrong_output = AgentResult(agent=AgentName.CEO, summary="Wrong role")
        fake_agent.run = AsyncMock(return_value=SimpleNamespace(output=wrong_output))
        with patch("agency.providers.Agent", return_value=fake_agent):
            with self.assertRaises(OpenRouterExecutionError) as malformed:
                await execute_openrouter_task(AgentName.QA, "QA role", task, self.settings)
        self.assertEqual(malformed.exception.metadata.error_type, "ValueError")

    async def test_provider_timeout_is_enforced_and_classified(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.CEO, objective="Wait")

        async def slow_run(_: str, **__: object):
            await asyncio.sleep(0.05)

        with patch("agency.providers.Agent", return_value=SimpleNamespace(run=slow_run)):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.CEO, "CEO role", task,
                    replace(self.settings, provider_timeout_seconds=0.001),
                )
        self.assertTrue(caught.exception.metadata.retryable)
        self.assertIn("timed out", caught.exception.metadata.error)

    def test_retry_policy_is_configurable_without_model_credentials(self) -> None:
        with patch.dict(os.environ, {"AGENCY_MAX_ATTEMPTS_PER_TASK": "3"}):
            policy = load_retry_policy("missing-local-config.env")
        self.assertEqual(policy.max_attempts_per_task, 3)
        self.assertTrue(policy.may_retry(retryable=True, attempt=2))
        self.assertFalse(policy.may_retry(retryable=False, attempt=1))
        self.assertFalse(policy.may_retry(retryable=True, attempt=3))

    async def test_http_provider_error_is_preserved_for_orchestrator(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.RESEARCH, objective="Research")
        fake_agent = SimpleNamespace(
            run=AsyncMock(side_effect=RuntimeError("HTTP 429: provider rate limit"))
        )
        with patch("agency.providers.Agent", return_value=fake_agent):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.RESEARCH, "Research role", task, self.settings
                )
        self.assertEqual(caught.exception.metadata.error_type, "RuntimeError")
        self.assertIn("HTTP 429", caught.exception.metadata.error)

    async def test_http_status_classification_distinguishes_rate_limit_and_bad_request(self) -> None:
        class HttpFailure(Exception):
            def __init__(self, status_code: int):
                self.status_code = status_code
                super().__init__(f"HTTP {status_code}")

        task = AgentTask(task_id=uuid4(), agent=AgentName.QA, objective="Review")
        for status, retryable in ((429, True), (503, True), (400, False)):
            fake_agent = SimpleNamespace(run=AsyncMock(side_effect=HttpFailure(status)))
            with patch("agency.providers.Agent", return_value=fake_agent):
                with self.assertRaises(OpenRouterExecutionError) as caught:
                    await execute_openrouter_task(AgentName.QA, "QA role", task, self.settings)
            self.assertEqual(caught.exception.metadata.retryable, retryable)
            self.assertEqual(caught.exception.metadata.provider_status_code, status)

    async def test_http_error_keeps_safe_provider_message_and_limit_source(self) -> None:
        import io
        import json
        from urllib.error import HTTPError

        task = AgentTask(task_id=uuid4(), agent=AgentName.DATA, objective="Analyze data")
        body = json.dumps({
            "error": {
                "code": 402,
                "message": f"Insufficient credits for key {self.settings.openrouter_api_key}",
                "metadata": {"limit_source": "openrouter_credits"},
            }
        }).encode()
        failure = HTTPError(
            "https://openrouter.ai/api/v1/responses", 402,
            "Payment Required", {}, io.BytesIO(body),
        )
        with patch("agency.providers.urlopen", side_effect=failure):
            with self.assertRaises(OpenRouterExecutionError) as caught:
                await execute_openrouter_task(
                    AgentName.DATA, "Data role", task, self.settings
                )

        metadata = caught.exception.metadata
        self.assertEqual(metadata.provider_status_code, 402)
        self.assertFalse(metadata.retryable)
        self.assertIn("Insufficient credits", metadata.error)
        self.assertIn("openrouter_credits", metadata.error)
        self.assertNotIn(self.settings.openrouter_api_key, metadata.error)

    async def test_api_key_is_redacted_from_provider_errors_and_logs(self) -> None:
        task = AgentTask(task_id=uuid4(), agent=AgentName.CEO, objective="Hello")
        fake_agent = SimpleNamespace(
            run=AsyncMock(side_effect=RuntimeError(f"request failed for {self.settings.openrouter_api_key}"))
        )
        with patch("agency.providers.Agent", return_value=fake_agent):
            with self.assertLogs("agency.providers", level="ERROR") as logs:
                with self.assertRaises(OpenRouterExecutionError) as caught:
                    await execute_openrouter_task(
                        AgentName.CEO, "CEO role", task, self.settings
                    )
        self.assertNotIn(self.settings.openrouter_api_key, caught.exception.metadata.error)
        self.assertNotIn(self.settings.openrouter_api_key, "\n".join(logs.output))

    async def test_voice_provider_uses_configured_models_and_bounded_audio_requests(self) -> None:
        class Headers(dict):
            def get_content_type(self):
                return self.get("Content-Type", "application/octet-stream").split(";")[0]

        class Response:
            def __init__(self, body: bytes, content_type: str):
                self.body = body
                self.headers = Headers({"Content-Type": content_type})
            def __enter__(self): return self
            def __exit__(self, *_): return None
            def read(self, _limit=-1): return self.body

        import json
        import base64
        captured = []
        def fake_urlopen(request, timeout):
            payload = json.loads(request.data)
            captured.append((request.full_url, request.headers, payload, timeout))
            if request.full_url.endswith("/transcriptions"):
                return Response(b'{"text":"Turn right at the next street."}', "application/json")
            return Response(b"fake-mp3-data", "audio/mpeg")

        with patch("agency.providers.urlopen", side_effect=fake_urlopen):
            transcript = await transcribe_voice_audio(
                base64.b64encode(b"sample-audio").decode("ascii"), "webm", self.settings
            )
            audio, mime_type = await synthesize_voice_audio("Hello there", self.settings)

        self.assertEqual(transcript, "Turn right at the next street.")
        self.assertEqual(audio, b"fake-mp3-data")
        self.assertEqual(mime_type, "audio/mpeg")
        self.assertEqual(captured[0][2]["model"], self.settings.voice_text_model)
        self.assertEqual(captured[0][2]["input_audio"]["format"], "webm")
        self.assertEqual(captured[1][2]["model"], self.settings.models[AgentName.VOICE])
        self.assertEqual(captured[1][2]["input"], "Hello there")
        self.assertTrue(all("Authorization" in item[1] for item in captured))

    async def test_voice_provider_classifies_rate_limit_without_exposing_body(self) -> None:
        from urllib.error import HTTPError
        task = b'{"error":"sensitive provider response body"}'
        with patch("agency.providers.urlopen", side_effect=HTTPError(
            "https://openrouter.ai/api/v1/audio/transcriptions", 429,
            "rate limited", {}, __import__("io").BytesIO(task)
        )):
            with self.assertRaises(OpenRouterAudioError) as caught:
                await transcribe_voice_audio("YQ==", "wav", self.settings)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn("sensitive provider response body", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
