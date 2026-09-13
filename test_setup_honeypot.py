import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import setup_honeypot as wizard


class TestWizard(unittest.TestCase):
    def run_wizard(self, answers, existing=None):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / ".env"
            if existing is not None:
                output.write_text(existing, encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    wizard.__file__,
                    "--no-verify",
                    "--output",
                    str(output),
                ],
                input=answers,
                capture_output=True,
                text=True,
                timeout=10,
            )
            return result, output.read_text() if output.exists() else None

    def test_openai(self):
        result, settings = self.run_wizard("1\n1\nsk-test-only\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("AI_BASE_URL=https://api.openai.com/v1", settings)
        self.assertIn("AI_MODEL=gpt-4o-mini", settings)
        self.assertNotIn("sk-test-only", result.stdout)

    def test_huggingface(self):
        result, settings = self.run_wizard("2\n\nowner/model:provider\nhf_test_only\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("AI_BASE_URL=https://router.huggingface.co/v1", settings)
        self.assertIn("AI_MODEL=owner/model:provider", settings)

    def test_keep_existing(self):
        result, settings = self.run_wizard("n\n", "UNCHANGED=yes\n")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(settings, "UNCHANGED=yes\n")

    def test_eof_aborts(self):
        result, settings = self.run_wizard("2\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(settings)

    def test_reject_unsafe_settings(self):
        for key, model, endpoint in [
            ("hf_test\nOTHER=bad", "owner/model", "https://router.huggingface.co/v1"),
            ("hf_test", "${SECRET}", "https://router.huggingface.co/v1"),
            ("hf_test", "owner/model", "http://example.com/v1"),
            ("hf_test", "owner/model", "https://user:pass@example.com/v1"),
        ]:
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                wizard.validate_settings(key, model, endpoint)

    def test_verification_uses_selected_endpoint(self):
        with patch("openai.OpenAI") as factory:
            factory.return_value = MagicMock()
            self.assertTrue(
                wizard.verify_key("hf_test", "owner/model", "https://example.com/v1")
            )
            self.assertEqual(
                factory.call_args.kwargs["base_url"], "https://example.com/v1"
            )
            self.assertEqual(
                factory.return_value.chat.completions.create.call_args.kwargs["model"],
                "owner/model",
            )
            factory.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
