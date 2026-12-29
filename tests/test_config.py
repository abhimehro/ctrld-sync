"""Tests for YAML configuration file support (load_config, get_default_config, _validate_config)."""

import sys
from pathlib import Path

import pytest
import yaml

import main

# ─────────────────────────────────────────────────────────────────────────────
# get_default_config
# ─────────────────────────────────────────────────────────────────────────────


def test_get_default_config_returns_dict():
    cfg = main.get_default_config()
    assert isinstance(cfg, dict)
    assert "folders" in cfg
    assert "allowed_blocklist_domains" in cfg
    assert "settings" in cfg


def test_get_default_config_folders_match_default_urls():
    cfg = main.get_default_config()
    urls = [entry["url"] for entry in cfg["folders"]]
    assert urls == main.DEFAULT_FOLDER_URLS


def test_get_default_config_allowed_domains_match_defaults():
    cfg = main.get_default_config()
    assert set(cfg["allowed_blocklist_domains"]) == set(
        main.DEFAULT_ALLOWED_BLOCKLIST_DOMAINS
    )


def test_get_default_config_settings_are_positive_ints():
    settings = main.get_default_config()["settings"]
    for key in ("batch_size", "delete_workers", "max_retries"):
        assert isinstance(settings[key], int)
        assert settings[key] > 0


# ─────────────────────────────────────────────────────────────────────────────
# _validate_config
# ─────────────────────────────────────────────────────────────────────────────


def test_validate_config_valid_minimal():
    cfg = {"folders": [{"url": "https://example.com/folder.json"}]}
    main._validate_config(cfg)  # must not raise


def test_validate_config_valid_full():
    cfg = {
        "folders": [
            {"name": "Test", "url": "https://example.com/f.json", "action": "block"},
            {"url": "https://example.com/f2.json", "action": "allow"},
        ],
        "settings": {"batch_size": 100, "delete_workers": 2, "max_retries": 5},
    }
    main._validate_config(cfg)  # must not raise


def test_validate_config_missing_folders_key():
    with pytest.raises(ValueError, match="missing the required 'folders'"):
        main._validate_config({})


def test_validate_config_empty_folders_list():
    with pytest.raises(ValueError, match="non-empty list"):
        main._validate_config({"folders": []})


def test_validate_config_folders_not_a_list():
    with pytest.raises(ValueError, match="non-empty list"):
        main._validate_config({"folders": "not-a-list"})


def test_validate_config_folder_entry_not_a_dict():
    with pytest.raises(ValueError, match="must be a mapping"):
        main._validate_config({"folders": ["https://example.com/f.json"]})


def test_validate_config_url_missing():
    with pytest.raises(ValueError, match="'url' must be an https://"):
        main._validate_config({"folders": [{}]})


def test_validate_config_url_not_https():
    with pytest.raises(ValueError, match="'url' must be an https://"):
        main._validate_config({"folders": [{"url": "http://example.com/f.json"}]})


def test_validate_config_invalid_action():
    cfg = {"folders": [{"url": "https://example.com/f.json", "action": "deny"}]}
    with pytest.raises(ValueError, match="'action' must be 'block' or 'allow'"):
        main._validate_config(cfg)


def test_validate_config_blank_name():
    cfg = {"folders": [{"url": "https://example.com/f.json", "name": "   "}]}
    with pytest.raises(ValueError, match="'name' must be a non-empty string"):
        main._validate_config(cfg)


def test_validate_config_settings_zero_value():
    cfg = {
        "folders": [{"url": "https://example.com/f.json"}],
        "settings": {"batch_size": 0},
    }
    with pytest.raises(ValueError, match="positive integer"):
        main._validate_config(cfg)


def test_validate_config_settings_negative_value():
    cfg = {
        "folders": [{"url": "https://example.com/f.json"}],
        "settings": {"max_retries": -1},
    }
    with pytest.raises(ValueError, match="positive integer"):
        main._validate_config(cfg)


def test_validate_config_settings_not_a_dict():
    cfg = {
        "folders": [{"url": "https://example.com/f.json"}],
        "settings": "bad",
    }
    with pytest.raises(ValueError, match="'settings' must be a mapping"):
        main._validate_config(cfg)


# ─────────────────────────────────────────────────────────────────────────────
# load_config – happy paths
# ─────────────────────────────────────────────────────────────────────────────


def _write_config(tmp_path: Path, data: dict, filename: str = "config.yaml") -> Path:
    p = tmp_path / filename
    p.write_text(yaml.dump(data), encoding="utf-8")
    return p


def test_load_config_returns_defaults_when_no_file(tmp_path, monkeypatch):
    """No config file anywhere → built-in defaults are returned."""
    # Ensure load_config() cannot see any real user-level config (e.g. ~/.ctrld-sync/config.yaml)
    # by pointing HOME to our empty temporary directory. This makes the test deterministic
    # regardless of the developer's environment.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    cfg = main.load_config()
    assert cfg == main.get_default_config()


def test_load_config_reads_config_yaml(tmp_path, monkeypatch):
    """config.yaml in cwd is picked up automatically."""
    monkeypatch.chdir(tmp_path)
    data = {"folders": [{"url": "https://example.com/f.json"}]}
    _write_config(tmp_path, data)
    cfg = main.load_config()
    assert cfg["folders"][0]["url"] == "https://example.com/f.json"


def test_load_config_reads_config_yml(tmp_path, monkeypatch):
    """config.yml (alternative extension) is also recognised."""
    monkeypatch.chdir(tmp_path)
    data = {"folders": [{"url": "https://example.com/f.json"}]}
    _write_config(tmp_path, data, filename="config.yml")
    cfg = main.load_config()
    assert cfg["folders"][0]["url"] == "https://example.com/f.json"


def test_load_config_explicit_path(tmp_path):
    """Explicit --config path is used when given."""
    data = {"folders": [{"url": "https://example.com/explicit.json"}]}
    p = _write_config(tmp_path, data, filename="my-config.yaml")
    cfg = main.load_config(config_path=str(p))
    assert cfg["folders"][0]["url"] == "https://example.com/explicit.json"


def test_load_config_explicit_path_takes_precedence_over_cwd(tmp_path, monkeypatch):
    """Explicit path wins over auto-discovered cwd config."""
    monkeypatch.chdir(tmp_path)
    cwd_data = {"folders": [{"url": "https://example.com/cwd.json"}]}
    _write_config(tmp_path, cwd_data)

    explicit_dir = tmp_path / "explicit"
    explicit_dir.mkdir()
    explicit_data = {"folders": [{"url": "https://example.com/explicit.json"}]}
    explicit_p = explicit_dir / "cfg.yaml"
    explicit_p.write_text(yaml.dump(explicit_data), encoding="utf-8")

    cfg = main.load_config(config_path=str(explicit_p))
    assert cfg["folders"][0]["url"] == "https://example.com/explicit.json"


# ─────────────────────────────────────────────────────────────────────────────
# load_config – error paths
# ─────────────────────────────────────────────────────────────────────────────


def test_load_config_invalid_yaml_exits(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    # Deliberately malformed YAML: unclosed bracket makes yaml.safe_load raise YAMLError
    (tmp_path / "config.yaml").write_text(
        "folders: [unclosed: bracket\n  - bad", encoding="utf-8"
    )
    with pytest.raises(SystemExit):
        main.load_config()


def test_load_config_invalid_schema_exits(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    data = {"folders": [{"url": "http://not-https.com/f.json"}]}
    _write_config(tmp_path, data)
    with pytest.raises(SystemExit):
        main.load_config()


def test_load_config_explicit_missing_path_exits(tmp_path):
    with pytest.raises(SystemExit):
        main.load_config(config_path=str(tmp_path / "nonexistent.yaml"))


def test_load_config_empty_file_exits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        main.load_config()


# ─────────────────────────────────────────────────────────────────────────────
# parse_args – --config flag
# ─────────────────────────────────────────────────────────────────────────────


def test_parse_args_config_default_is_none(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "--dry-run"])
    args = main.parse_args()
    assert args.config is None


def test_parse_args_config_long_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "--config", "cfg.yaml", "--dry-run"])
    args = main.parse_args()
    assert args.config == "cfg.yaml"


def test_parse_args_config_short_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "-c", "cfg.yaml", "--dry-run"])
    args = main.parse_args()
    assert args.config == "cfg.yaml"


# ─────────────────────────────────────────────────────────────────────────────
# config.yaml.example can be parsed and validated
# ─────────────────────────────────────────────────────────────────────────────


def test_config_yaml_example_is_valid():
    """The shipped example file must parse cleanly and pass validation."""
    example = Path(__file__).parent.parent / "config.yaml.example"
    assert example.exists(), "config.yaml.example not found in repo root"
    cfg = main.load_config(config_path=str(example))
    assert "folders" in cfg
    assert len(cfg["folders"]) > 0


# ─────────────────────────────────────────────────────────────────────────────
# Characterization tests for _validate_config behavior
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "cfg, expected",
    [
        ({}, "Configuration is missing the required 'folders' key."),
        ({"folders": None}, "'folders' must be a non-empty list."),
        ({"folders": []}, "'folders' must be a non-empty list."),
        ({"folders": "x"}, "'folders' must be a non-empty list."),
        ({"folders": ["x"]}, "folders[0] must be a mapping, got str."),
        (
            {"folders": [{}]},
            "folders[0]: 'url' must be an https:// string (got '').",
        ),
        # ordering: folders error must win over a broken settings block
        (
            {"folders": [{}], "settings": "bad"},
            "folders[0]: 'url' must be an https:// string (got '').",
        ),
        # ordering: allowed_blocklist_domains must be checked before settings
        (
            {
                "folders": [{"url": "https://e.com/f.json"}],
                "allowed_blocklist_domains": "nope",
                "settings": "bad",
            },
            "'allowed_blocklist_domains' must be a list.",
        ),
        (
            {"folders": [{"url": "https://e.com/f.json"}], "settings": None},
            "'settings' must be a mapping.",
        ),
    ],
)
def test_validate_config_exact_error_messages(cfg, expected):
    with pytest.raises(ValueError) as exc:
        main._validate_config(cfg)
    assert str(exc.value) == expected


@pytest.mark.parametrize("name", ["", None, 0, []])
def test_validate_config_falsy_name_is_accepted(name):
    """Falsy `name` short-circuits the truthiness gate — preserved quirk."""
    main._validate_config({"folders": [{"url": "https://e.com/f.json", "name": name}]})


def test_validate_config_action_null_is_accepted():
    """`action: null` is accepted by the `is not None` gate."""
    main._validate_config(
        {"folders": [{"url": "https://e.com/f.json", "action": None}]}
    )


def test_validate_config_settings_empty_dict_is_accepted():
    main._validate_config(
        {"folders": [{"url": "https://e.com/f.json"}], "settings": {}}
    )


@pytest.mark.parametrize(
    "key, value",
    [
        ("batch_size", 0),
        ("batch_size", -1),
        ("batch_size", True),
        ("batch_size", False),
        ("batch_size", 1.5),
        ("batch_size", "10"),
        ("delete_workers", 0),
        ("delete_workers", -1),
        ("delete_workers", True),
        ("delete_workers", False),
        ("delete_workers", 1.5),
        ("delete_workers", "10"),
        ("max_retries", 0),
        ("max_retries", -1),
        ("max_retries", True),
        ("max_retries", False),
        ("max_retries", 1.5),
        ("max_retries", "10"),
    ],
)
def test_validate_config_settings_rejects_invalid_values(key, value):
    """Only positive non-bool ints are accepted for runtime tuning keys."""
    cfg = {
        "folders": [{"url": "https://example.com/f.json"}],
        "settings": {key: value},
    }
    with pytest.raises(ValueError, match="positive integer"):
        main._validate_config(cfg)


@pytest.mark.parametrize(
    "key, value",
    [
        ("batch_size", 1),
        ("batch_size", 3),
        ("batch_size", 10),
        ("batch_size", None),
        ("delete_workers", 1),
        ("delete_workers", 3),
        ("delete_workers", 10),
        ("delete_workers", None),
        ("max_retries", 1),
        ("max_retries", 3),
        ("max_retries", 10),
        ("max_retries", None),
    ],
)
def test_validate_config_settings_accepts_valid_values(key, value):
    """Positive non-bool ints (and omitted/None) are accepted for runtime tuning keys."""
    cfg = {
        "folders": [{"url": "https://example.com/f.json"}],
        "settings": {key: value},
    }
    main._validate_config(cfg)  # must not raise


@pytest.mark.parametrize(
    "allowed_blocklist_domains, expected",
    [
        (None, None),
        (
            "nope",
            "'allowed_blocklist_domains' must be a list.",
        ),
        (
            [""],
            "allowed_blocklist_domains[0]: must be a non-empty string (got '').",
        ),
        (
            [123],
            "allowed_blocklist_domains[0]: must be a non-empty string (got 123).",
        ),
    ],
)
def test_validate_config_allowed_blocklist_domains(allowed_blocklist_domains, expected):
    cfg = {
        "folders": [{"url": "https://e.com/f.json"}],
        "allowed_blocklist_domains": allowed_blocklist_domains,
    }
    if expected is None:
        main._validate_config(cfg)  # must not raise
    else:
        with pytest.raises(ValueError) as exc:
            main._validate_config(cfg)
        assert str(exc.value) == expected


def test_load_config_yaml_merge_sequence_keeps_first_mapping_precedence(tmp_path):
    """Earlier mappings in a YAML merge sequence win conflicting keys.

    In `<<: [*preferred, *fallback]` the first mapping takes precedence. PyYAML
    6.0.4 reverses this (later mappings overwrite earlier ones), which would
    silently sync a fallback blocklist URL instead of the preferred one.
    Guards dependency bumps such as ctrld-sync#1450.
    """
    p = tmp_path / "merge-config.yaml"
    p.write_text(
        "presets:\n"
        "  preferred: &preferred\n"
        "    url: https://example.com/preferred.json\n"
        "  fallback: &fallback\n"
        "    url: https://example.com/fallback.json\n"
        "    name: Fallback name\n"
        "folders:\n"
        "  - <<: [*preferred, *fallback]\n",
        encoding="utf-8",
    )
    cfg = main.load_config(config_path=str(p))
    folder = cfg["folders"][0]
    assert folder["url"] == "https://example.com/preferred.json"  # nosec B101
    # Keys present only in the later mapping are still merged in.
    assert folder["name"] == "Fallback name"  # nosec B101
