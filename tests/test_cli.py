"""Command-line entry point checks (PowerShell-friendly `python -m agency.cli`)."""

import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def test_python_m_agency_cli_check_config_runs_and_reports_valid(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "agency.cli", "check-config"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Model configuration is valid", completed.stdout)


if __name__ == "__main__":
    unittest.main()
