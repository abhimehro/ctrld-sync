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


def _strip_inline_comment(raw_val: str) -> tuple[str, bool]:
    """Strip only a dotenv-style inline comment, preserving literals and trailing entries."""
    leading_ws = len(raw_val) - len(raw_val.lstrip())
    val = raw_val.strip()
    if not val:
        return "", False
    if val[0] in {'"', "'", "\u201c"}:
        closing = "\u201d" if val[0] == "\u201c" else val[0]
        escaped = False
        for idx in range(1, len(val)):
            ch = val[idx]
            if escaped:
                escaped = False
                continue
            if ch == "\\" and val[0] == '"':
                escaped = True
                continue
            if ch == closing:
                tail = val[idx + 1 :]
                if not tail:
                    return val, False
                if tail.lstrip().startswith("#"):
                    return val[: idx + 1], True
                # Preserve non-comment trailing content (e.g. "url",def456);
                # strip only a whitespace-preceded inline comment after it.
                tail_parts = re.split(r"\s+#", tail, maxsplit=1)
                if len(tail_parts) == 2:
                    return val[: idx + 1] + tail_parts[0], True
                return val, False
        return val, False
    if val.startswith("#") and leading_ws > 0:
        # python-dotenv requires whitespace between '=' and '#' for a comment.
        return "", True
    parts = re.split(r"\s+#", val, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), True
    return val, False


def _parse_env_content(content):
    parsed = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            val_no_comment, _ = _strip_inline_comment(val)
            parsed[key.strip()] = clean_val(val_no_comment)
    return parsed


def _looks_like_profile(val: str) -> bool:
    return (
        bool(val)
        and "api." not in val
        and (
            "," in val
            or "controld.com/dashboard/profiles/" in val
            or len(val) < 20
        )
    )


def _looks_like_token(val: str) -> bool:
    return bool(val) and (
        "api." in val
        or (
            len(val) > 40
            and "," not in val
            and "controld.com/dashboard/profiles/" not in val
        )
    )


def _resolve_assignments(parsed):
    token_val = parsed.get("TOKEN", "")
    profile_val = parsed.get("PROFILE", "")

    token_is_token = _looks_like_token(token_val)
    profile_is_token = _looks_like_token(profile_val)
    token_is_profile = _looks_like_profile(token_val)
    profile_is_profile = _looks_like_profile(profile_val)

    # Only swap when values appear genuinely inverted; never duplicate one value into both keys.
    if (profile_is_token and not token_is_token) or (
        token_is_profile and not profile_is_profile
    ):
        return profile_val, token_val
    return token_val, profile_val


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

    raw_lines = content.splitlines(keepends=True)
    extra_assignment_count = 0
    comment_line_count = 0
    blank_line_count = 0
    non_assignment_count = 0
    inline_comment_count = 0
    kept_lines: list[str] = []
    kept_no_comment_lines: list[str] = []
    for ln in raw_lines:
        stripped = ln.strip()
        if not stripped:
            blank_line_count += 1
        elif stripped.startswith("#"):
            comment_line_count += 1
        elif "=" not in ln:
            non_assignment_count += 1
        else:
            key, val = ln.split("=", 1)
            key_name = key.strip()
            if key_name in {"TOKEN", "PROFILE"}:
                val_no_comment, had_comment = _strip_inline_comment(val)
                if had_comment:
                    inline_comment_count += 1
                    leading = val[: len(val) - len(val.lstrip())]
                    nl = "\n" if ln.endswith(("\n", "\r")) else ""
                    kept_no_comment_lines.append(f"{key}={leading}{val_no_comment}{nl}")
                else:
                    kept_no_comment_lines.append(
                        ln.replace("\r\n", "\n").replace("\r", "\n")
                    )
                kept_lines.append(ln)
            else:
                extra_assignment_count += 1

    if extra_assignment_count:
        changes.append(
            f"remove {extra_assignment_count} non-TOKEN/PROFILE assignment line(s) (only TOKEN and PROFILE are kept)"
        )
    if comment_line_count:
        changes.append(f"remove {comment_line_count} comment line(s)")
    if inline_comment_count:
        changes.append(
            f"strip {inline_comment_count} inline comment(s) from TOKEN/PROFILE"
        )
    if non_assignment_count:
        changes.append(f"remove {non_assignment_count} non-assignment line(s)")
    if blank_line_count:
        changes.append(f"remove {blank_line_count} blank line(s)")

    kept_text = "".join(kept_lines)
    if "\r" in kept_text:
        changes.append("normalize line endings to LF")
    kept_lf = "".join(kept_no_comment_lines)
    has_other_removal = bool(
        extra_assignment_count
        or comment_line_count
        or inline_comment_count
        or non_assignment_count
        or blank_line_count
        or "\r" in kept_text
    )
    if kept_lf != new_content or (new_content != content and not has_other_removal):
        changes.append("standardize quotes and formatting")

    if mode is not None and mode != 0o600:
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
        with open(".env", encoding="utf-8", newline="") as f:
            content = f.read()
            mode: int | None = (
                None if os.name == "nt" else stat.S_IMODE(os.fstat(f.fileno()).st_mode)
            )
    except FileNotFoundError:
        print("Error: No .env file found in the current directory.", file=sys.stderr)
        print(
            'Hint: Create .env with owner-only permissions (0600 on Unix, private ACL on Windows) before adding TOKEN="..." and PROFILE="..." values, then re-run.',
            file=sys.stderr,
        )
        return False
    except UnicodeDecodeError as e:
        print(f"Error reading .env: file is not valid UTF-8 ({e}).", file=sys.stderr)
        print(
            "Hint: Resave .env with UTF-8 encoding and re-run.",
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
        elif os.name == "nt":
            print(
                "Dry run: .env is already normalized. Please verify .env is only readable by your user."
            )
        else:
            print("Dry run: .env is already normalized with 600 permissions.")
        return True

    if _write_env_securely(new_content):
        print(
            "Fixed .env file: standardized quotes and corrected variable assignments."
        )
        if os.name == "nt":
            print(
                "Security: Please verify .env is only readable by your user (Windows ACLs are not managed here)."
            )
        else:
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
