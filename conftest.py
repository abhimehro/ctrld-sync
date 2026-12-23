import pytest

import validation


@pytest.fixture(autouse=True)
def _default_test_blocklist_allowlist():
    validation.set_allowed_blocklist_domains(
        [
            "raw.githubusercontent.com",
            "github.com",
            "yokoffing.github.io",
            "example.com",
        ]
    )
    yield
    validation.set_allowed_blocklist_domains(None)
