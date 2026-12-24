from unittest.mock import MagicMock

import pytest

import main
import validation


@pytest.fixture
def mock_main_log() -> MagicMock:
    mock_log = MagicMock()
    original_log = main.log
    main.log = mock_log
    try:
        yield mock_log
    finally:
        main.log = original_log


@pytest.mark.usefixtures("mock_main_log")
def test_folder_name_security_valid_and_simple_invalid() -> None:
    """validate_folder_data accepts safe names and rejects obvious bad input."""
    valid_data = {"group": {"group": "Safe Folder Name (Work)"}}
    assert validation.validate_folder_data(valid_data, "http://valid.com") is True

    xss_data = {"group": {"group": "<script>alert(1)</script>"}}
    assert validation.validate_folder_data(xss_data, "http://evil.com") is False

    invalid_type_data = {"group": {"group": 123}}
    assert validation.validate_folder_data(invalid_type_data, "http://badtype.com") is False

    dangerous_data = {"group": {"group": 'Folder"Name'}}
    assert validation.validate_folder_data(dangerous_data, "http://dangerous.com") is False

    empty_data = {"group": {"group": "   "}}
    assert validation.validate_folder_data(empty_data, "http://empty.com") is False


@pytest.mark.usefixtures("mock_main_log")
@pytest.mark.parametrize("separator", ["/", "\\"])
def test_folder_name_security_rejects_path_separators(separator: str) -> None:
    separator_data = {"group": {"group": f"Folder{separator}Name"}}
    assert (
        validation.validate_folder_data(
            separator_data, f"http://sep-{ord(separator)}.com"
        )
        is False
    ), f"Path separator '{separator}' should be blocked"


_BIDI_TEST_CASES = [
    ("\u202a", "LRE - LEFT-TO-RIGHT EMBEDDING"),
    ("\u202b", "RLE - RIGHT-TO-LEFT EMBEDDING"),
    ("\u202c", "PDF - POP DIRECTIONAL FORMATTING"),
    ("\u202d", "LRO - LEFT-TO-RIGHT OVERRIDE"),
    ("\u202e", "RLO - RIGHT-TO-LEFT OVERRIDE (primary attack)"),
    ("\u2066", "LRI - LEFT-TO-RIGHT ISOLATE"),
    ("\u2067", "RLI - RIGHT-TO-LEFT ISOLATE"),
    ("\u2068", "FSI - FIRST STRONG ISOLATE"),
    ("\u2069", "PDI - POP DIRECTIONAL ISOLATE"),
    ("\u200e", "LRM - LEFT-TO-RIGHT MARK"),
    ("\u200f", "RLM - RIGHT-TO-LEFT MARK"),
]


@pytest.mark.usefixtures("mock_main_log")
@pytest.mark.parametrize("char,description", _BIDI_TEST_CASES)
@pytest.mark.parametrize("position", ["middle", "start", "end"])
def test_folder_name_security_rejects_bidi_characters(
    char: str,
    description: str,
    position: str,
) -> None:
    if position == "middle":
        test_name = f"Safe{char}Name"
    elif position == "start":
        test_name = f"{char}StartName"
    else:
        test_name = f"EndName{char}"
    bidi_data = {"group": {"group": test_name}}
    assert (
        validation.validate_folder_data(bidi_data, f"http://bidi-{ord(char)}.com")
        is False
    ), (
        f"Bidi character {description} (U+{ord(char):04X}) should be blocked in '{test_name}'"
    )


@pytest.mark.usefixtures("mock_main_log")
@pytest.mark.parametrize("pt_name", [".", ".."])
def test_folder_name_security_rejects_path_traversal(pt_name: str) -> None:
    pt_data = {"group": {"group": pt_name}}
    assert (
        validation.validate_folder_data(pt_data, f"http://pt-{pt_name}.com") is False
    ), f"Path traversal name '{pt_name}' should be blocked"


@pytest.mark.usefixtures("mock_main_log")
@pytest.mark.parametrize("opt_name", ["-flag", "--flag", "-v", "--verbose"])
def test_folder_name_security_rejects_option_injection(opt_name: str) -> None:
    opt_data = {"group": {"group": opt_name}}
    assert (
        validation.validate_folder_data(opt_data, f"http://opt-{opt_name}.com") is False
    ), f"Option injection name '{opt_name}' should be blocked"


def test_validate_folder_data_rule_pk_types():
    """
    Verify that validate_folder_data rejects non-string PK values in rules
    (top-level and inside rule_groups) and accepts absent or string PK values.
    """
    mock_log = MagicMock()
    original_log = main.log
    main.log = mock_log

    base_group = {"group": {"group": "Test Folder"}}

    try:
        # ── Top-level 'rules' list ──────────────────────────────────────────

        # String PK is valid
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": [{"PK": "example.com"}]},
                "http://ok.com",
            )
            is True
        )

        # Absent PK is valid (the key simply isn't present)
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": [{"host": "example.com"}]},
                "http://ok-no-pk.com",
            )
            is True
        )

        # Numeric PK must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": [{"PK": 12345}]},
                "http://bad-int-pk.com",
            )
            is False
        )

        # Boolean PK must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": [{"PK": True}]},
                "http://bad-bool-pk.com",
            )
            is False
        )

        # List PK must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": [{"PK": ["example.com"]}]},
                "http://bad-list-pk.com",
            )
            is False
        )

        # Non-dict rule entry must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rules": ["example.com"]},
                "http://bad-rule-type.com",
            )
            is False
        )

        # ── rule_groups[*].rules list ───────────────────────────────────────

        # String PK inside rule_group is valid
        assert (
            validation.validate_folder_data(
                {**base_group, "rule_groups": [{"rules": [{"PK": "ads.example.com"}]}]},
                "http://rg-ok.com",
            )
            is True
        )

        # Absent PK inside rule_group is valid
        assert (
            validation.validate_folder_data(
                {
                    **base_group,
                    "rule_groups": [{"rules": [{"host": "ads.example.com"}]}],
                },
                "http://rg-no-pk.com",
            )
            is True
        )

        # Numeric PK inside rule_group must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rule_groups": [{"rules": [{"PK": 99}]}]},
                "http://rg-bad-int-pk.com",
            )
            is False
        )

        # Boolean PK inside rule_group must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rule_groups": [{"rules": [{"PK": False}]}]},
                "http://rg-bad-bool-pk.com",
            )
            is False
        )

        # Non-dict rule inside rule_group must be rejected
        assert (
            validation.validate_folder_data(
                {**base_group, "rule_groups": [{"rules": ["ads.example.com"]}]},
                "http://rg-bad-rule-type.com",
            )
            is False
        )

    finally:
        main.log = original_log
