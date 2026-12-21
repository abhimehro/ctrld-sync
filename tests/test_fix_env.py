import os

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
