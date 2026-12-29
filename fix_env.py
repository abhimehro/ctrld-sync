import argparse
import contextlib
import os
import re
import stat
import sys
import tempfile

__all__ = ["fix_env", "clean_val", "escape_val", "main"]


# Helper to clean quotes (curly or straight)
def clean_val(val):
    if not val:
        return ""
    # Remove surrounding quotes of any kind
    val = val.strip()
    return re.sub(r"^[\"\u201c\u201d\']|[\"\u201c\u201d\']$", "", val)


# Helper to escape value for shell
def escape_val(val):
    if not val:
        return ""
    # Escape backslashes first, then double quotes
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _parse_env_content(content):
    parsed = {}
    for line in content.splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            parsed[key.strip()] = clean_val(val.strip())
    return parsed


def _resolve_assignments(parsed):
    token_val = parsed.get("TOKEN", "")
    profile_val = parsed.get("PROFILE", "")

    real_token = ""
    real_profiles = ""

    # Heuristic: Token usually starts with 'api.' or is long/alphanumeric
    # Profiles are usually comma-separated lists of ~12 chars
    if "api." in profile_val or len(profile_val) > 40:
        real_token = profile_val
    elif "api." in token_val or len(token_val) > 40:
        real_token = token_val

    if "," in token_val or (
        len(token_val) < 20 and len(token_val) > 0 and "api." not in token_val
    ):
        real_profiles = token_val
    elif "," in profile_val or (
        len(profile_val) < 20 and len(profile_val) > 0 and "api." not in profile_val
    ):
        real_profiles = profile_val

    # If we couldn't resolve clearly, fall back to what was there but cleaned
    if not real_token:
        real_token = token_val
    if not real_profiles:
        real_profiles = profile_val

    return real_token, real_profiles


def _write_env_securely(new_content):
    # Security: Write using os.open to a temp file, then os.replace to prevent TOCTOU
    # symlink attacks and ensure 0o600 permissions at creation time.
    # Use O_EXCL to prevent writing to an existing symlink or file.
    temp_file = None
    try:
        # tempfile.NamedTemporaryFile securely creates a unique file with O_CREAT | O_EXCL and 0o600 permissions
        # We specify dir="." to keep it on the same filesystem as .env for atomic os.replace
        with tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            prefix=".env.",
            suffix=".tmp",
            dir=".",
            encoding="utf-8",
            newline="\n",
        ) as f:
            temp_file = f.name
            f.write(new_content)

        # Atomic replace
        os.replace(temp_file, ".env")
        return True

    except OSError as e:
        print(f"Error writing .env: {e}", file=sys.stderr)
        # Clean up temp file on error
        if temp_file and os.path.exists(temp_file):
            with contextlib.suppress(OSError):
                os.unlink(temp_file)
        return False


def _describe_dry_run_changes(
    content: str,
    new_content: str,
    parsed: dict[str, str],
    real_token: str,
    real_profiles: str,
    mode: int | None,
) -> list[str]:
    """Summarize pending .env changes without exposing secret values."""
    changes: list[str] = []
    if real_token != parsed.get("TOKEN", "") or real_profiles != parsed.get(
        "PROFILE", ""
    ):
        changes.append("swap/correct TOKEN and PROFILE assignments")
    if new_content != content:
        changes.append("standardize quotes and formatting")
    if mode != 0o600:
        changes.append("set permissions to 600")
    return changes


def fix_env(dry_run: bool = False) -> bool:
    """Read `.env`, correct swapped TOKEN/PROFILE assignments, and rewrite securely.

    Uses heuristics to detect if TOKEN and PROFILE values have been swapped
    (e.g., the API key ends up in PROFILE and the profile ID in TOKEN).
    Writes the corrected values back using an atomic O_EXCL temp-file replace
    with 0o600 permissions to prevent symlink attacks and privilege escalation.

    When ``dry_run`` is True, reports pending changes without modifying `.env`.
    Returns True when `.env` was fixed or inspected cleanly, False on error.
    """
    # Security: Don't follow symlinks when fixing .env
    # This prevents attacks where .env is symlinked to a system file
    if os.path.islink(".env"):
        print(
            "Security Warning: .env is a symlink. Skipping to avoid damaging target file.",
            file=sys.stderr,
        )
        print(
            "Hint: Remove the symlink and create a regular .env file with TOKEN and PROFILE before re-running.",
            file=sys.stderr,
        )
        return False

    try:
        with open(".env", encoding="utf-8") as f:
            content = f.read()
            mode: int | None = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
    except FileNotFoundError:
        print("Error: No .env file found in the current directory.", file=sys.stderr)
        print(
            "Hint: Create a .env file with TOKEN and PROFILE, or run 'python main.py' for interactive setup.",
            file=sys.stderr,
        )
        return False
    except OSError as e:
        print(f"Error reading .env: {e}", file=sys.stderr)
        print(
            "Hint: Verify .env is a readable regular file owned by your user.",
            file=sys.stderr,
        )
        return False

    parsed = _parse_env_content(content)
    real_token, real_profiles = _resolve_assignments(parsed)

    # Write back with standard quotes
    new_content = (
        f'TOKEN="{escape_val(real_token)}"\nPROFILE="{escape_val(real_profiles)}"\n'
    )

    if dry_run:
        changes = _describe_dry_run_changes(
            content, new_content, parsed, real_token, real_profiles, mode
        )
        if changes:
            print(f"Dry run: would update .env ({', '.join(changes)}).")
        else:
            print("Dry run: .env is already normalized with 600 permissions.")
        return True

    if _write_env_securely(new_content):
        print(
            "Fixed .env file: standardized quotes and corrected variable assignments."
        )
        print("Security: .env permissions set to 600 (read/write only by owner).")
        return True

    return False


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for normalizing and securing a local `.env` file."""
    parser = argparse.ArgumentParser(
        description=(
            "Fix swapped TOKEN/PROFILE assignments and normalize quotes and "
            "0600 permissions in a local .env file."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying .env.",
    )
    args = parser.parse_args(argv)
    return 0 if fix_env(dry_run=args.dry_run) else 1


if __name__ == "__main__":
    raise SystemExit(main())
