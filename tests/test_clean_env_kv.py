import sys
import unittest
from unittest.mock import MagicMock


# Environment-Safe Testing: main.py performs top-level imports of httpx, yaml, etc.
# We ONLY mock these if they are missing from the environment to avoid interfering
# with other tests in a full environment (like CI) that use spec=httpx.Response.
def _maybe_mock(name):
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = MagicMock()


for dep in ["httpx", "dotenv", "yaml", "cache", "api_client"]:
    _maybe_mock(dep)

import config  # noqa: E402


class TestCleanEnvKV(unittest.TestCase):
    def test_clean_env_kv_none(self):
        self.assertIsNone(config._clean_env_kv(None, "TOKEN"))

    def test_clean_env_kv_empty(self):
        self.assertEqual(config._clean_env_kv("", "TOKEN"), "")

    def test_clean_env_kv_whitespace_only(self):
        self.assertEqual(config._clean_env_kv("   ", "TOKEN"), "")

    def test_clean_env_kv_raw_value(self):
        self.assertEqual(config._clean_env_kv("my-token-123", "TOKEN"), "my-token-123")

    def test_clean_env_kv_key_value_simple(self):
        self.assertEqual(
            config._clean_env_kv("TOKEN=my-token-123", "TOKEN"), "my-token-123"
        )

    def test_clean_env_kv_key_value_with_spaces(self):
        self.assertEqual(
            config._clean_env_kv("TOKEN = my-token-123", "TOKEN"), "my-token-123"
        )
        self.assertEqual(
            config._clean_env_kv("  TOKEN  =  my-token-123  ", "TOKEN"), "my-token-123"
        )

    def test_clean_env_kv_mismatched_key(self):
        # Should return the value as-is (stripped) if key doesn't match
        self.assertEqual(config._clean_env_kv("OTHER=value", "TOKEN"), "OTHER=value")

    def test_clean_env_kv_no_value_after_equals(self):
        self.assertEqual(config._clean_env_kv("TOKEN=", "TOKEN"), "TOKEN=")
        self.assertEqual(config._clean_env_kv("TOKEN= ", "TOKEN"), "TOKEN=")

    def test_clean_env_kv_profile_id(self):
        self.assertEqual(config._clean_env_kv("PROFILE=p12345", "PROFILE"), "p12345")
        self.assertEqual(config._clean_env_kv("p12345", "PROFILE"), "p12345")


if __name__ == "__main__":
    unittest.main()
