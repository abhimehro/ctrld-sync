"""Tests for fetching and validating folder data during sync planning."""

import logging
from unittest.mock import patch

import pytest

import gh_client
import sync
import validation
from models import RuleAction
from sync.plan import _extract_rule_action, describe_apply_intents


def test_fetch_all_folder_data_revalidates_warmed_cache(monkeypatch, caplog):
    """JSON cached by warm-up must still pass the folder schema validator."""
    url = "https://example.com/malformed.json"
    malformed_data = {"rules": []}
    monkeypatch.setitem(sync._cache, url, malformed_data)
    monkeypatch.setattr(sync, "validate_folder_url", lambda _url: True)
    monkeypatch.setattr(gh_client, "validate_folder_url", lambda _url: True)

    with (
        patch.object(
            gh_client._gh,
            "stream",
            side_effect=AssertionError("Unexpected network access"),
        ) as mock_stream,
        patch.object(
            gh_client, "validate_folder_data", wraps=gh_client.validate_folder_data
        ) as mock_validate_data,
        caplog.at_level(logging.ERROR),
    ):
        result = sync.plan._fetch_all_folder_data([url])

    mock_stream.assert_not_called()
    mock_validate_data.assert_called_once_with(malformed_data, url)
    assert result is None
    assert "No valid folder data found" in caplog.text


def test_fetch_all_folder_data_skips_invalid_action_per_url_and_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One bad action source must be skipped with URL logging without blocking siblings."""
    bad_group_url = "https://example.com/bad-group-action.json"
    bad_rg_url = "https://example.com/bad-rg-action.json"
    good_url = "https://example.com/good.json"

    bad_group_data = {
        "group": {"group": "BadGroup", "action": {"do": 9, "status": 1}},
        "rules": [{"PK": "bad.example"}],
    }
    bad_rg_data = {
        "group": {"group": "BadRG", "action": {"do": 0, "status": 1}},
        "rule_groups": [{"action": "bad", "rules": [{"PK": "bad2.example"}]}],
    }
    good_data = {
        "group": {"group": "Good", "action": {"do": "1", "status": "0"}},
        "rules": [{"PK": "good.example"}],
    }

    assert validation.validate_folder_data(bad_group_data, bad_group_url) is False
    assert validation.validate_folder_data(bad_rg_data, bad_rg_url) is False
    assert validation.validate_folder_data(good_data, good_url) is True

    # (a) Through live validate_folder_data / fetch_folder_data cache boundary.
    monkeypatch.setitem(sync._cache, bad_group_url, bad_group_data)
    monkeypatch.setitem(sync._cache, bad_rg_url, bad_rg_data)
    monkeypatch.setitem(sync._cache, good_url, good_data)
    monkeypatch.setattr(sync, "validate_folder_url", lambda _url: True)
    monkeypatch.setattr(gh_client, "validate_folder_url", lambda _url: True)

    caplog.clear()
    with caplog.at_level(logging.ERROR):
        fetched = sync.plan._fetch_all_folder_data(
            [bad_group_url, bad_rg_url, good_url]
        )

    assert fetched == [good_data]
    assert bad_group_url in caplog.text
    assert "group.action.do" in caplog.text
    assert bad_rg_url in caplog.text
    assert "rule_groups[0].action" in caplog.text

    # (b) Even if fetch_folder_data returns an unvalidated payload with do=9.
    def fake_fetch(url: str) -> dict[str, object]:
        return bad_group_data if url == bad_group_url else good_data

    caplog.clear()
    with (
        patch.object(sync.plan, "fetch_folder_data", side_effect=fake_fetch),
        caplog.at_level(logging.ERROR),
    ):
        fetched_unvalidated = sync.plan._fetch_all_folder_data(
            [bad_group_url, good_url]
        )

    assert fetched_unvalidated == [good_data]
    assert bad_group_url in caplog.text


def test_extract_rule_action_validation_edge_cases() -> None:
    """Verify binary action defaults, numeric-string normalization, and rejections."""
    assert _extract_rule_action() == RuleAction(do=0, status=1)
    assert _extract_rule_action({}) == RuleAction(do=0, status=1)
    assert _extract_rule_action({"do": "1", "status": "0"}) == RuleAction(
        do=1, status=0
    )

    intents = describe_apply_intents(
        [
            {
                "group": {"group": "StrAction", "action": {"do": "1", "status": "0"}},
                "rule_groups": [
                    {
                        "action": {"do": "0", "status": "1"},
                        "rules": [{"PK": "a.example"}],
                    }
                ],
            }
        ]
    )
    assert intents[0].main_action == RuleAction(do=1, status=0)
    assert intents[0].batches[0].action == RuleAction(do=0, status=1)

    for bad_action in (None, "invalid", 1, [], {"do": True}, {"do": 9}, {"status": "2"}):
        with pytest.raises(ValueError):
            _extract_rule_action(bad_action)
