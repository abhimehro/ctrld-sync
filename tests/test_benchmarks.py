import os
import sys

import pytest

import validation
from main import is_valid_rule

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import httpx

import main


# Benchmark pre-compiled regex validation (already optimized per discussion #219)
def test_is_valid_rule_benchmark(benchmark):
    """Regex-heavy rule validation should stay under 1ms per call."""
    result = benchmark(is_valid_rule, "example.com")
    assert result is True


# Benchmark hostname validation for global IPs (no DNS lookup, pure CPU accepted path)
def test_benchmark_validate_hostname(benchmark):
    """Hostname validation for a global IP (no DNS lookup) should stay under 1ms per call
    with a warm LRU cache.

    A globally-routable IP is used so the accepted fast-path is exercised without
    emitting log.warning on every benchmark iteration.
    """
    # Clear lru_cache once so this benchmark starts from a known state; subsequent
    # iterations within pytest-benchmark will run with a warm cache.
    validation.validate_hostname.cache_clear()
    result = benchmark(validation.validate_hostname, "8.8.8.8")
    assert result is True  # Global IP is accepted


# Benchmark log sanitization with a URL containing sensitive query parameters
def test_benchmark_sanitize_for_log(benchmark):
    """Log sanitization should handle typical URLs with sensitive params under 1ms per call."""
    url = "https://api.controld.com/profiles?token=supersecret&key=abc123"
    result = benchmark(validation.sanitize_for_log, url)
    assert "supersecret" not in result
    assert "abc123" not in result


@pytest.mark.benchmark
@pytest.mark.parametrize(
    "overlap_ratio", [0.0, 0.9], ids=["no_overlap", "high_overlap"]
)
def test_push_rules_benchmark_10k(benchmark, overlap_ratio):
    """Benchmark pushing 10,000 rules with varying overlap."""
    hostnames = [f"example{i}.com" for i in range(10_000)]

    num_existing = int(len(hostnames) * overlap_ratio)
    existing_rules = {f"example{i}.com" for i in range(num_existing)}

    profile_id = "benchmark-profile-id"
    folder_name = "benchmark-folder"
    folder_id = "benchmark-folder-id"

    class DummyClient(httpx.Client):
        def post(self, url, **kwargs):
            class Response:
                status_code = 200
                headers = {}

                def json(self):
                    return {}

                def raise_for_status(self):
                    pass

            return Response()

    mock_client = DummyClient()
    ctx = main.SyncContext(
        profile_id=profile_id, client=mock_client, existing_rules=existing_rules
    )
    action = main.RuleAction(do=1, status=1)

    benchmark(main.push_rules, ctx, folder_name, folder_id, action, hostnames)
