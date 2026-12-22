""".env.example stays complete, secret-free and preserves model assignments."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agency.config import (
    ConfigurationError,
    DEFAULT_NVIDIA_BASE_URL,
    DEFAULT_NVIDIA_MODEL,
    load_settings,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")


class EnvTemplateTests(unittest.TestCase):
    def test_template_preserves_model_assignments_and_has_no_secret_values(self) -> None:
        for line in (
            "CEO_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free",
            "PLANNER_MODEL=liquid/lfm-3-1.7b:free",
            "RESEARCH_MODEL=google/gemma-4-26b-a4b-it:free",
            "BUILDER_MODEL=recursive/flint-v1.1:free",
            "DATA_MODEL=recursive/flint-v1.0:free",
            "CONTENT_MODEL=google/gemma-4-31b-it:free",
            "QA_MODEL=perplexity/pplx-decider-v1.3:free",
            "MONITOR_MODEL=google/gemma-4-31b-it:free",
            "VOICE_MODEL=fish-audio/s3-pro:free",
            "VOICE_TEXT_MODEL=fish-audio/transcribe-2-pro:free",
        ):
            self.assertIn(line, TEMPLATE.splitlines())
        for line in (
            "OPENROUTER_API_KEY=",
            "NVIDIA_API_KEY=",
            "NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1",
            "NVIDIA_MODEL=nvidia/nemotron-3-ultra-550b-a55b",
            "GMAIL_MONITOR_ENABLED=false",
            "GMAIL_CLIENT_ID=",
            "GMAIL_CLIENT_SECRET=",
            "GMAIL_REFRESH_TOKEN=",
        ):
            self.assertIn(line, TEMPLATE.splitlines())
        self.assertNotIn("sk-or-", TEMPLATE)

    def test_new_settings_default_to_disabled_and_validate_bounds(self) -> None:
        base = "\n".join(
            line for line in TEMPLATE.splitlines() if line and not line.startswith("#")
        )
        with tempfile.TemporaryDirectory() as folder:
            env_file = Path(folder) / "test.env"
            env_file.write_text(base, encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                settings = load_settings(env_file, require_api_key=False)
                self.assertFalse(settings.gmail_monitor_enabled)
                self.assertFalse(settings.nvidia_api_key)
                self.assertEqual(settings.nvidia_base_url, DEFAULT_NVIDIA_BASE_URL)
                self.assertEqual(settings.nvidia_model, DEFAULT_NVIDIA_MODEL)
                self.assertEqual(settings.models[next(
                    agent for agent in settings.models if agent.value == "ceo"
                )], "nvidia/nemotron-3-ultra-550b-a55b:free")

            env_file.write_text(base + "\nGMAIL_POLL_SECONDS=5\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ConfigurationError):
                    load_settings(env_file, require_api_key=False)

            env_file.write_text(base + "\nGMAIL_MONITOR_ENABLED=maybe\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ConfigurationError):
                    load_settings(env_file, require_api_key=False)


if __name__ == "__main__":
    unittest.main()
