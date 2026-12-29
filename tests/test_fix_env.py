import os
from pathlib import Path

import pytest

import fix_env


def test_fix_env_skips_symlink(tmp_path):
    """
    Verify that fix_env skips modifying a symlink
    to prevent damaging the target file.
    """
    # Create a target file
    target_file = tmp_path / "target_file"

    # Use realistic values so fix_env heuristic doesn't swap them
    token = "api.1234567890abcdef"
    profile = "12345abc"
    target_file.write_text(f"TOKEN={token}\nPROFILE={profile}")

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        symlink = tmp_path / ".env"
        try:
            os.symlink(target_file.name, symlink.name)
        except OSError:
            pytest.skip("Symlinks not supported")

        fix_env.fix_env()

        # The symlink should still be a symlink (safely ignored)
        assert os.path.islink(".env")

        # The target file should remain untouched
        assert target_file.read_text() == f"TOKEN={token}\nPROFILE={profile}"

    finally:
        os.chdir(cwd)


def test_fix_env_creates_secure_file(tmp_path):
    """
    Verify that fix_env creates .env with 600 permissions.
    """
    if os.name == "nt":
        pytest.skip("Permission check not supported on Windows")

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        # Use realistic token (starts with api. or long)
        # nosec - testing token, not real secret
        token = "api.1234567890abcdef"
        profile = "12345abc"

        with open(".env", "w") as f:
            f.write(f"TOKEN={token}\nPROFILE={profile}")

        # Set permissions to 644 (world-readable), which should be fixed to 600
        # 0o777 is flagged by bandit B103
        os.chmod(".env", 0o644)

        # Run fix_env
        fix_env.fix_env()

        # Verify permissions are 600
        st = os.stat(".env")
        assert (st.st_mode & 0o777) == 0o600

        # Verify content is fixed and quoted
        content = open(".env").read()
        assert f'TOKEN="{token}"' in content
        assert f'PROFILE="{profile}"' in content

    finally:
        os.chdir(cwd)


def test_clean_val():
    """
    Verify clean_val correctly removes surrounding quotes and strips whitespace.
    """
    assert fix_env.clean_val(None) == ""
    assert fix_env.clean_val("") == ""
    assert fix_env.clean_val("   ") == ""
    assert fix_env.clean_val("value") == "value"
    assert fix_env.clean_val("  value  ") == "value"
    assert fix_env.clean_val('"value"') == "value"
    assert fix_env.clean_val("'value'") == "value"
    assert fix_env.clean_val("\u201cvalue\u201d") == "value"  # curly quotes
    assert fix_env.clean_val('""value""') == '"value"'  # only removes outermost


def test_escape_val():
    """
    Verify escape_val correctly escapes backslashes and double quotes.
    """
    assert fix_env.escape_val(None) == ""
    assert fix_env.escape_val("") == ""
    assert fix_env.escape_val("value") == "value"
    assert fix_env.escape_val('val"ue') == 'val\\"ue'
    assert fix_env.escape_val("val\\ue") == "val\\\\ue"
    assert fix_env.escape_val('val\\"ue') == 'val\\\\\\"ue'


def test_fix_env_preserves_trailing_profiles_after_quoted_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never drop trailing comma-separated profiles after a quoted value."""
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"
    original = (
        'TOKEN="api.1234567890abcdef"\n'
        'PROFILE="https://controld.com/dashboard/profiles/abc123/filters",def456\n'
    )
    env_file.write_text(original, encoding="utf-8")
    os.chmod(env_file, 0o600)

    assert fix_env.fix_env(dry_run=True) is True
    assert env_file.read_text(encoding="utf-8") == original

    assert fix_env.fix_env(dry_run=False) is True
    repaired = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="api.1234567890abcdef"\n' in repaired
    profile_line = next(ln for ln in repaired.splitlines() if ln.startswith("PROFILE="))
    assert "abc123" in profile_line
    assert ",def456" in profile_line


def test_fix_env_preserves_hash_prefixed_token_literal_and_strips_inline_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOKEN=#example stays literal while whitespace-preceded inline comments strip."""
    # Parser directly preserves short literal '#example' (pre-existing swap
    # heuristic treats <20-char non-'api.' TOKEN values as PROFILEs).
    assert fix_env._parse_env_content("TOKEN=#example\nPROFILE=12345abc # primary\n") == {
        "TOKEN": "#example",
        "PROFILE": "12345abc",
    }

    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TOKEN=#example_1234567890abcdef\nPROFILE=12345abc # primary\n",
        encoding="utf-8",
    )
    os.chmod(env_file, 0o600)

    assert fix_env.fix_env(dry_run=False) is True
    repaired = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="#example_1234567890abcdef"' in repaired
    assert 'PROFILE="12345abc"' in repaired


def test_fix_env_preserves_leading_hash_and_strips_trailing_inline_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leading '#' stays literal while a later whitespace-preceded ' # note' strips."""
    assert fix_env._parse_env_content(
        "TOKEN=#example_1234567890abcdef # note\nPROFILE=12345abc\n"
    ) == {
        "TOKEN": "#example_1234567890abcdef",
        "PROFILE": "12345abc",
    }

    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TOKEN=#example_1234567890abcdef # note\nPROFILE=12345abc\n",
        encoding="utf-8",
    )
    os.chmod(env_file, 0o600)

    assert fix_env.fix_env(dry_run=False) is True
    repaired = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="#example_1234567890abcdef"' in repaired
    assert "# note" not in repaired

    # Short non-'api.' token with trailing inline comment must not overwrite valid PROFILE.
    env_file.write_text(
        "TOKEN=#example123 # primary credential\nPROFILE=12345abc\n",
        encoding="utf-8",
    )
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=False) is True
    short_repaired = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="#example123"' in short_repaired
    assert 'PROFILE="12345abc"' in short_repaired

    # Genuinely swapped credentials still swap cleanly.
    env_file.write_text(
        "TOKEN=12345abc\nPROFILE=api.1234567890abcdef\n",
        encoding="utf-8",
    )
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=False) is True
    swapped_repaired = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="api.1234567890abcdef"' in swapped_repaired
    assert 'PROFILE="12345abc"' in swapped_repaired


def test_fix_env_dry_run_and_error_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cover formatting preview alongside comments, invalid UTF-8, and missing-file hint."""
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"

    # Canonical values with trailing spaces + standalone comment must report both.
    content_with_comment_and_spaces = (
        '# note\nTOKEN="api.1234567890abcdef"\nPROFILE="12345abc"   \n'
    )
    env_file.write_text(content_with_comment_and_spaces, encoding="utf-8")
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=True) is True
    out = capsys.readouterr().out
    assert "comment line" in out
    assert "standardize quotes and formatting" in out
    assert env_file.read_text(encoding="utf-8") == content_with_comment_and_spaces

    # Leading spaces after '=' alongside an inline comment must report both.
    content_with_eq_spaces_and_inline = (
        'TOKEN="api.1234567890abcdef"\nPROFILE=   "12345abc" # primary\n'
    )
    env_file.write_text(content_with_eq_spaces_and_inline, encoding="utf-8")
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=True) is True
    inline_out = capsys.readouterr().out
    assert "inline comment" in inline_out
    assert "standardize quotes and formatting" in inline_out
    assert env_file.read_text(encoding="utf-8") == content_with_eq_spaces_and_inline

    # Invalid UTF-8 bytes must fail cleanly without rewriting .env.
    env_file.write_bytes(b"\xff\xfe")
    assert fix_env.fix_env(dry_run=False) is False
    err = capsys.readouterr().err
    assert "UTF-8" in err
    assert env_file.read_bytes() == b"\xff\xfe"

    # Missing .env must recommend owner-only permissions and avoid running main.py.
    env_file.unlink()
    assert fix_env.fix_env(dry_run=False) is False
    missing_err = capsys.readouterr().err
    assert "0600" in missing_err
    assert "main.py" not in missing_err


def test_fix_env_preserves_ambiguous_space_hash_line_and_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ambiguous KEY= #value lines must stay unchanged with a stderr warning."""
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"

    # Case A: ambiguous TOKEN line with space before '#'.
    dummy_token = "dummy_1234567890abcdef"
    case_a = f"TOKEN= #{dummy_token}\nPROFILE=12345abc\n"
    assert fix_env._parse_env_content(case_a)["TOKEN"] != ""

    env_file.write_text(case_a, encoding="utf-8")
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=True) is True
    err_dry = capsys.readouterr().err
    assert "TOKEN" in err_dry
    assert dummy_token not in err_dry
    assert env_file.read_text(encoding="utf-8") == case_a

    assert fix_env.fix_env(dry_run=False) is True
    err_apply = capsys.readouterr().err
    assert "TOKEN" in err_apply
    assert dummy_token not in err_apply
    repaired_a = env_file.read_text(encoding="utf-8")
    assert f"TOKEN= #{dummy_token}\n" in repaired_a
    assert 'TOKEN=""' not in repaired_a
    assert 'PROFILE="12345abc"\n' in repaired_a
    if os.name != "nt":
        assert (os.stat(env_file).st_mode & 0o777) == 0o600

    # Case B: ambiguous PROFILE line must not swap with or erase TOKEN.
    dummy_profile = "dummy_profile_note"
    case_b = f"TOKEN=api.1234567890abcdef\nPROFILE= #{dummy_profile}\n"
    env_file.write_text(case_b, encoding="utf-8")
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=False) is True
    err_b = capsys.readouterr().err
    assert "PROFILE" in err_b
    assert dummy_profile not in err_b
    repaired_b = env_file.read_text(encoding="utf-8")
    assert 'TOKEN="api.1234567890abcdef"\n' in repaired_b
    assert f"PROFILE= #{dummy_profile}\n" in repaired_b

    # Case C: already-normalized file except ambiguous line must not claim reformat.
    case_c = f'TOKEN= #{dummy_token}\nPROFILE="12345abc"\n'
    env_file.write_text(case_c, encoding="utf-8")
    os.chmod(env_file, 0o600)
    assert fix_env.fix_env(dry_run=True) is True
    captured_c = capsys.readouterr()
    assert "TOKEN" in captured_c.err
    assert dummy_token not in captured_c.err
    assert "standardize quotes and formatting" not in captured_c.out
    assert "already normalized" in captured_c.out
