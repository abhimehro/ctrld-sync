"""Normalize and secure a local .env file for ctrld-sync."""

import argparse
import contextlib
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass, field

__all__ = ["fix_env", "clean_val", "escape_val", "main"]


@dataclass(frozen=True, slots=True)
class _StrippedValue:
    value: str
    had_comment: bool
    ambiguous: bool = False


@dataclass(slots=True)
class _EnvLineStats:
    extra_assignments: int = 0
    comment_lines: int = 0
    blank_lines: int = 0
    non_assignments: int = 0
    inline_comments: int = 0
    kept_lines: list[str] = field(default_factory=list)
    kept_no_comment_lines: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _DryRunSnapshot:
    content: str
    new_content: str
    parsed: dict[str, str]
    real_token: str
    real_profiles: str
    mode: int | None
    ambiguous_keys: frozenset[str] = frozenset()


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


def _find_closing_quote(val: str) -> int | None:
    """Return index of the matching closing quote, or None if unclosed."""
    closing = "\u201d" if val[0] == "\u201c" else val[0]
    escaped = False
    for index in range(1, len(val)):
        char = val[index]
        if escaped:
            escaped = False
        elif char == "\\" and val[0] == '"':
            escaped = True
        elif char == closing:
            return index
    return None


def _strip_quoted_inline_comment(val: str) -> _StrippedValue:
    """Strip inline comments after a closing quote while keeping trailing entries."""
    close_index = _find_closing_quote(val)
    if close_index is None:
        return _StrippedValue(val, False)
    tail = val[close_index + 1 :]
    if not tail:
        return _StrippedValue(val, False)
    if tail.lstrip().startswith("#"):
        return _StrippedValue(val[: close_index + 1], True)
    tail_parts = re.split(r"\s+#", tail, maxsplit=1)
    if len(tail_parts) == 2:
        return _StrippedValue(val[: close_index + 1] + tail_parts[0], True)
    return _StrippedValue(val, False)


def _inspect_inline_comment(raw_val: str) -> _StrippedValue:
    """Inspect a raw dotenv value for comments or ambiguous space-hash syntax."""
    leading_ws = len(raw_val) - len(raw_val.lstrip())
    val = raw_val.strip()
    if not val:
        return _StrippedValue("", False)
    if val[0] in {'"', "'", "\u201c"}:
        return _strip_quoted_inline_comment(val)
    if val.startswith("#") and leading_ws > 0:
        # Preserve ambiguous KEY= #value instead of silently erasing it.
        return _StrippedValue(val, had_comment=False, ambiguous=True)
    parts = re.split(r"\s+#", val, maxsplit=1)
    if len(parts) == 2:
        return _StrippedValue(parts[0].strip(), True)
    return _StrippedValue(val, False)


def _split_env_line(line: str) -> tuple[str, str] | None:
    """Return `(key, raw_val)` for an assignment line, or None otherwise."""
    stripped = line.strip()
    if not stripped:
        return None
    if stripped.startswith("#"):
        return None
    if "=" not in line:
        return None
    key_raw, raw_val = line.split("=", 1)
    return key_raw.strip(), raw_val


def _parse_env_content(content: str) -> dict[str, str]:
    """Parse key/value pairs from `.env` content without losing ambiguous values."""
    parsed: dict[str, str] = {}
    for line in content.splitlines():
        pair = _split_env_line(line)
        if pair is None:
            continue
        key, raw_val = pair
        parsed[key] = clean_val(_inspect_inline_comment(raw_val).value)
    return parsed


def _find_ambiguous_lines(content: str) -> dict[str, str]:
    """Return raw TOKEN/PROFILE lines starting with whitespace followed by '#'."""
    ambiguous_lines: dict[str, str] = {}
    for line in content.splitlines():
        pair = _split_env_line(line)
        if pair is None:
            continue
        key, raw_val = pair
        if key not in {"TOKEN", "PROFILE"}:
            continue
        if _inspect_inline_comment(raw_val).ambiguous:
            ambiguous_lines[key] = line.rstrip("\r\n")
        else:
            ambiguous_lines.pop(key, None)
    return ambiguous_lines


def _build_env_content(
    parsed: dict[str, str], ambiguous_lines: dict[str, str]
) -> tuple[str, str, str]:
    """Build normalized .env text while preserving ambiguous TOKEN/PROFILE lines."""
    if ambiguous_lines:
        real_token = parsed.get("TOKEN", "")
        real_profiles = parsed.get("PROFILE", "")
    else:
        real_token, real_profiles = _resolve_assignments(parsed)
    token_line = ambiguous_lines.get("TOKEN", f'TOKEN="{escape_val(real_token)}"')
    profile_line = ambiguous_lines.get(
        "PROFILE", f'PROFILE="{escape_val(real_profiles)}"'
    )
    return f"{token_line}\n{profile_line}\n", real_token, real_profiles


def _warn_ambiguous_lines(ambiguous_lines: dict[str, str]) -> None:
    """Warn on stderr about preserved ambiguous lines without exposing values."""
    for key in sorted(ambiguous_lines):
        print(
            f"Warning: {key} starts with whitespace followed by '#'; "
            "leaving line unchanged to avoid losing data.",
            file=sys.stderr,
        )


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


def _record_assignment_line(line: str, stats: _EnvLineStats) -> None:
    """Record a single assignment line for dry-run diff reporting."""
    key, raw_val = line.split("=", 1)
    if key.strip() not in {"TOKEN", "PROFILE"}:
        stats.extra_assignments += 1
        return
    stats.kept_lines.append(line)
    inspected = _inspect_inline_comment(raw_val)
    if not inspected.had_comment:
        stats.kept_no_comment_lines.append(
            line.replace("\r\n", "\n").replace("\r", "\n")
        )
        return
    stats.inline_comments += 1
    leading = raw_val[: len(raw_val) - len(raw_val.lstrip())]
    newline = "\n" if line.endswith(("\n", "\r")) else ""
    stats.kept_no_comment_lines.append(f"{key}={leading}{inspected.value}{newline}")


def _record_env_line(line: str, stats: _EnvLineStats) -> None:
    """Classify one `.env` line into dry-run statistics."""
    stripped = line.strip()
    if not stripped:
        stats.blank_lines += 1
    elif stripped.startswith("#"):
        stats.comment_lines += 1
    elif "=" not in line:
        stats.non_assignments += 1
    else:
        _record_assignment_line(line, stats)


def _scan_env_lines(content: str) -> _EnvLineStats:
    """Classify every line in `.env` for dry-run change reporting."""
    stats = _EnvLineStats()
    for line in content.splitlines(keepends=True):
        _record_env_line(line, stats)
    return stats


def _format_removal_changes(stats: _EnvLineStats) -> list[str]:
    """Convert non-zero line classification counts into dry-run messages."""
    templates = (
        (
            stats.extra_assignments,
            "remove {} non-TOKEN/PROFILE assignment line(s) "
            "(only TOKEN and PROFILE are kept)",
        ),
        (stats.comment_lines, "remove {} comment line(s)"),
        (stats.inline_comments, "strip {} inline comment(s) from TOKEN/PROFILE"),
        (stats.non_assignments, "remove {} non-assignment line(s)"),
        (stats.blank_lines, "remove {} blank line(s)"),
    )
    return [template.format(count) for count, template in templates if count]


def _assignments_swapped(snapshot: _DryRunSnapshot) -> bool:
    """Return True when non-ambiguous TOKEN and PROFILE values were swapped."""
    if snapshot.ambiguous_keys:
        return False
    if snapshot.real_token != snapshot.parsed.get("TOKEN", ""):
        return True
    return snapshot.real_profiles != snapshot.parsed.get("PROFILE", "")


def _needs_formatting_change(
    snapshot: _DryRunSnapshot, kept_lf: str, has_other_removal: bool
) -> bool:
    """Return True when quoting or whitespace formatting changes are pending."""
    if kept_lf != snapshot.new_content:
        return True
    if has_other_removal:
        return False
    return snapshot.new_content != snapshot.content


def _describe_dry_run_changes(snapshot: _DryRunSnapshot) -> list[str]:
    """Summarize pending .env changes without exposing secret values."""
    changes: list[str] = []
    if _assignments_swapped(snapshot):
        changes.append("swap/correct TOKEN and PROFILE assignments")
    stats = _scan_env_lines(snapshot.content)
    removal_changes = _format_removal_changes(stats)
    changes.extend(removal_changes)
    has_crlf = "\r" in "".join(stats.kept_lines)
    if has_crlf:
        changes.append("normalize line endings to LF")
    kept_lf = "".join(stats.kept_no_comment_lines)
    if _needs_formatting_change(snapshot, kept_lf, bool(removal_changes) or has_crlf):
        changes.append("standardize quotes and formatting")
    if snapshot.mode is not None and snapshot.mode != 0o600:
        changes.append("set permissions to 600")
    return changes


_SYMLINK_ERROR = (
    "Security Warning: .env is a symlink. Skipping to avoid damaging target file.",
    "Remove the symlink and create a regular .env file "
    "with TOKEN and PROFILE before re-running.",
)
_MISSING_ENV_ERROR = (
    "Error: No .env file found in the current directory.",
    "Create .env with owner-only permissions (0600 on Unix, private ACL on Windows) "
    'before adding TOKEN="..." and PROFILE="..." values, then re-run.',
)


def _print_env_error(message: str, hint: str) -> None:
    """Print an error message and remediation hint to stderr."""
    print(message, file=sys.stderr)
    print(f"Hint: {hint}", file=sys.stderr)


def _read_env_file() -> tuple[str, int | None] | None:
    """Read `.env` safely without following symlinks, returning content and file mode."""
    if os.path.islink(".env"):
        _print_env_error(*_SYMLINK_ERROR)
        return None
    try:
        with open(".env", encoding="utf-8", newline="") as env_file:
            mode = None if os.name == "nt" else stat.S_IMODE(os.fstat(env_file.fileno()).st_mode)
            return env_file.read(), mode
    except FileNotFoundError:
        _print_env_error(*_MISSING_ENV_ERROR)
    except UnicodeDecodeError as err:
        _print_env_error(
            f"Error reading .env: file is not valid UTF-8 ({err}).",
            "Resave .env with UTF-8 encoding and re-run.",
        )
    except OSError as err:
        _print_env_error(f"Error reading .env: {err}", "Verify .env is a readable regular file owned by your user.")
    return None


def _report_dry_run(changes: list[str]) -> None:
    """Print the dry-run summary for pending `.env` changes."""
    if changes:
        print(f"Dry run: would update .env ({', '.join(changes)}).")
    elif os.name == "nt":
        print(
            "Dry run: .env is already normalized. "
            "Please verify .env is only readable by your user."
        )
    else:
        print("Dry run: .env is already normalized with 600 permissions.")


def _print_fix_result() -> None:
    """Report that `.env` was rewritten with owner-only permissions."""
    print("Fixed .env file: standardized quotes and corrected variable assignments.")
    if os.name == "nt":
        print(
            "Security: Please verify .env is only readable by your user "
            "(Windows ACLs are not managed here)."
        )
    else:
        print("Security: .env permissions set to 600 (read/write only by owner).")


def fix_env(dry_run: bool = False) -> bool:
    """Read `.env`, correct swapped TOKEN/PROFILE assignments, and rewrite securely.

    Uses heuristics to detect if TOKEN and PROFILE values have been swapped.
    Ambiguous `KEY= #value` lines are preserved verbatim with a stderr warning.
    When ``dry_run`` is True, reports pending changes without modifying `.env`.
    Returns True when `.env` was fixed or inspected cleanly, False on error.
    """
    loaded = _read_env_file()
    if loaded is None:
        return False
    content, mode = loaded
    parsed = _parse_env_content(content)
    ambiguous_lines = _find_ambiguous_lines(content)
    _warn_ambiguous_lines(ambiguous_lines)
    new_content, real_token, real_profiles = _build_env_content(parsed, ambiguous_lines)
    if dry_run:
        snapshot = _DryRunSnapshot(
            content, new_content, parsed, real_token, real_profiles, mode, frozenset(ambiguous_lines)
        )
        _report_dry_run(_describe_dry_run_changes(snapshot))
        return True
    if not _write_env_securely(new_content):
        return False
    _print_fix_result()
    return True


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
