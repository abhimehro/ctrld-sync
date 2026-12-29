"""Pre-delete recovery snapshots for interrupted Control D sync runs.

Live sync deletes matching folders before recreating them. If that sequence is
interrupted, the remote profile can be left without those folders. This module
persists a recoverable snapshot of the *planned* folder payloads before any
delete, then restores missing folders from that snapshot on failure or on the
next live run.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cache import get_cache_dir
from models import FolderData, SyncContext
from validation import is_valid_rule, sanitize_for_log

log = logging.getLogger("sync")

SNAPSHOT_VERSION = 1


@dataclass(frozen=True, slots=True)
class DeletedFolderRecord:
    """Metadata for a folder removed (or about to be removed) during sync."""

    name: str
    folder_id: str


@dataclass(frozen=True, slots=True)
class RecoverySnapshot:
    """Disk-persisted recovery state for one profile sync.

    Schema version is stamped into the on-disk JSON payload (not stored as a
    dataclass field) so loaders can reject unsupported formats.
    """

    profile_id: str
    created_at: str
    deleted_folders: tuple[DeletedFolderRecord, ...]
    planned_folders: tuple[FolderData, ...]


@dataclass(frozen=True, slots=True)
class RecoveryCallbacks:
    """Injected callables so recovery never imports profile/folders."""

    process_folder: Callable[..., bool]
    # Return None when listing fails so recovery can fail closed.
    list_folders: Callable[..., dict[str, str] | None] | None = None
    wait_for_propagation: Callable[[], None] | None = None


@contextmanager
def profile_sync_lock(
    profile_id: str, *, cache_dir: Path | None = None
) -> Iterator[None]:
    """Cross-process exclusive lock for one profile's recovery/delete/apply.

    SECURITY: Serializes snapshot write → delete → apply → clear so a second
    process cannot clear another run's recovery journal mid-flight.
    """
    target = snapshot_path(profile_id, cache_dir=cache_dir)
    lock_path = target.with_name(f"{target.name}.lock")
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _acquire_exclusive_lock(fd)
        try:
            yield
        finally:
            _release_exclusive_lock(fd)
    finally:
        os.close(fd)


def _acquire_exclusive_lock(fd: int) -> None:
    if platform.system() == "Windows":
        import msvcrt

        while True:
            try:
                # msvcrt locking APIs are Windows-only; stubs omit them on Linux.
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                return
            except OSError:
                time.sleep(0.1)
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)


def _release_exclusive_lock(fd: int) -> None:
    if platform.system() == "Windows":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            pass
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def snapshot_path(profile_id: str, *, cache_dir: Path | None = None) -> Path:
    """Return the recovery snapshot path for a profile (cache dir, owner-only)."""
    # SECURITY: profile_id is constrained to a safe filename fragment so a
    # malicious or mistyped ID cannot escape the cache directory.
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in profile_id)
    if not safe_id:
        safe_id = "unknown"
    base = cache_dir if cache_dir is not None else get_cache_dir()
    return base / f"recovery-{safe_id}.json"


def build_snapshot(
    profile_id: str,
    planned_folders: list[FolderData],
    deleted_folders: list[tuple[str, str]],
) -> RecoverySnapshot:
    """Build an in-memory recovery snapshot from planned apply data."""
    return RecoverySnapshot(
        profile_id=profile_id,
        created_at=datetime.now(UTC).isoformat(),
        deleted_folders=tuple(
            DeletedFolderRecord(name=name, folder_id=folder_id)
            for name, folder_id in deleted_folders
        ),
        planned_folders=tuple(planned_folders),
    )


def _cleanup_temp(temp_path: Path | None) -> None:
    if temp_path is None:
        return
    try:
        temp_path.unlink(missing_ok=True)
    except OSError:
        pass


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically with owner-only permissions."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        # mkstemp yields the path before any write so finally can always clean up.
        fd, raw_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        temp_path = Path(raw_name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        # SECURITY: owner-only mode on Unix; Windows ACLs differ (see cache.py).
        if platform.system() != "Windows":
            os.chmod(temp_path, 0o600)
        temp_path.replace(target)
        temp_path = None
    finally:
        _cleanup_temp(temp_path)


def write_snapshot(snapshot: RecoverySnapshot, *, path: Path | None = None) -> Path:
    """Atomically persist a recovery snapshot with owner-only permissions."""
    target = path if path is not None else snapshot_path(snapshot.profile_id)
    payload = {"version": SNAPSHOT_VERSION, **asdict(snapshot)}
    _atomic_write_json(target, payload)
    log.info(
        "Wrote recovery snapshot for profile %s (%d planned folder(s), %d delete(s))",
        sanitize_for_log(snapshot.profile_id),
        len(snapshot.planned_folders),
        len(snapshot.deleted_folders),
    )
    return target


def _read_json_object(target: Path) -> dict[str, Any] | None:
    try:
        with open(target, encoding="utf-8") as handle:
            raw: Any = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        log.warning(
            "Ignoring unreadable recovery snapshot %s: %s",
            sanitize_for_log(str(target)),
            sanitize_for_log(exc),
        )
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def load_snapshot(
    profile_id: str, *, path: Path | None = None
) -> RecoverySnapshot | None:
    """Load a recovery snapshot if present and structurally valid."""
    target = path if path is not None else snapshot_path(profile_id)
    if not target.exists():
        return None

    raw = _read_json_object(target)
    if raw is None or not _has_valid_snapshot_shape(raw, expected_profile=profile_id):
        log.warning(
            "Ignoring malformed recovery snapshot for profile %s",
            sanitize_for_log(profile_id),
        )
        return None

    return _snapshot_from_raw(raw)


def clear_snapshot(profile_id: str, *, path: Path | None = None) -> None:
    """Remove a recovery snapshot after a successful sync."""
    target = path if path is not None else snapshot_path(profile_id)
    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(
            "Failed to clear recovery snapshot %s: %s",
            sanitize_for_log(str(target)),
            sanitize_for_log(exc),
        )
        return
    log.info(
        "Cleared recovery snapshot for profile %s",
        sanitize_for_log(profile_id),
    )


def planned_folder_names(snapshot: RecoverySnapshot) -> set[str]:
    """Return the set of planned folder display names in a snapshot."""
    names: set[str] = set()
    for folder in snapshot.planned_folders:
        group = folder.get("group")
        if not isinstance(group, dict):
            continue
        name = group.get("group")
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
    return names


def _folder_name(folder_data: FolderData) -> str:
    return str(folder_data["group"]["group"]).strip()


def _missing_planned_folders(
    snapshot: RecoverySnapshot, existing_folders: dict[str, str]
) -> list[FolderData]:
    return [
        folder
        for folder in snapshot.planned_folders
        if _folder_name(folder) not in existing_folders
    ]


def _pending_deleted_names(
    snapshot: RecoverySnapshot, existing_folders: dict[str, str]
) -> list[str]:
    """Names whose recorded pre-delete IDs are still present remotely."""
    pending: list[str] = []
    for record in snapshot.deleted_folders:
        current_id = existing_folders.get(record.name)
        if current_id is not None and current_id == record.folder_id:
            pending.append(record.name)
    return pending


def _strip_empty_rule_groups(
    folder_data: FolderData, existing_rules: set[str]
) -> tuple[FolderData, int]:
    """Drop unused rule groups during legacy snapshot recovery; fail closed on malformed rules."""
    raw_groups = folder_data.get("rule_groups")
    if not isinstance(raw_groups, list):
        return folder_data, 0
    kept: list[Any] = []
    dropped = 0
    for rg in raw_groups:
        if isinstance(rg, dict):
            rules = rg.get("rules")
            if rules is None:
                dropped += 1
                continue
            if isinstance(rules, list) and all(isinstance(r, dict) for r in rules):
                pushable = [
                    pk
                    for r in rules
                    if isinstance((pk := r.get("PK")), str)
                    and pk
                    and pk not in existing_rules
                    and is_valid_rule(pk)
                ]
                if not pushable:
                    dropped += 1
                    continue
            else:
                raise ValueError("Malformed rule entry in recovery snapshot")
        kept.append(rg)
    if dropped == 0:
        return folder_data, 0
    return {**folder_data, "rule_groups": kept}, dropped


def _restore_one_folder(
    process_folder: Callable[..., bool],
    ctx: SyncContext,
    folder_data: FolderData,
    existing_folders: dict[str, str],
) -> bool:
    name = _folder_name(folder_data)
    log.warning(
        "Recovering missing folder %s for profile %s from snapshot",
        sanitize_for_log(name),
        sanitize_for_log(ctx.profile_id),
    )
    try:
        sanitized_folder, dropped = _strip_empty_rule_groups(
            folder_data, ctx.existing_rules
        )
        if dropped:
            log.warning(
                "Recovery dropped %d empty/unused rule group(s) from snapshot for folder %s",
                dropped,
                sanitize_for_log(name),
            )
        restored = bool(process_folder(ctx, sanitized_folder))
    except (OSError, RuntimeError, TypeError, ValueError, KeyError):
        log.exception(
            "Recovery raised for folder %s",
            sanitize_for_log(name),
        )
        return False
    if not restored:
        log.error("Recovery failed for folder %s", sanitize_for_log(name))
        return False
    existing_folders[name] = existing_folders.get(name, "")
    return True


def _list_folders_or_fail(
    ctx: SyncContext, callbacks: RecoveryCallbacks
) -> dict[str, str] | None:
    if callbacks.list_folders is None:
        raise TypeError("callbacks.list_folders is required for recovery")
    listed = callbacks.list_folders(ctx.client, ctx.profile_id)
    if listed is None:
        log.error(
            "Cannot recover profile %s: failed to list existing folders",
            sanitize_for_log(ctx.profile_id),
        )
    return listed


def _wait_out_pending_deletes(
    ctx: SyncContext,
    snapshot: RecoverySnapshot,
    callbacks: RecoveryCallbacks,
    existing_folders: dict[str, str],
) -> dict[str, str] | None:
    """Wait for recorded deletes to leave the API, then re-list folders."""
    pending = _pending_deleted_names(snapshot, existing_folders)
    if not pending:
        return existing_folders

    log.warning(
        "Recovery waiting for %d pending deletion(s) to propagate for profile %s: %s",
        len(pending),
        sanitize_for_log(ctx.profile_id),
        sanitize_for_log(", ".join(pending)),
    )
    if callbacks.wait_for_propagation is not None:
        callbacks.wait_for_propagation()

    refreshed = _list_folders_or_fail(ctx, callbacks)
    if refreshed is None:
        return None

    still_pending = _pending_deleted_names(snapshot, refreshed)
    if still_pending:
        # Same-ID listings mean those folders were never removed (or the API
        # has not dropped them yet). They are still present, so recovery must
        # continue for *other* planned names that are already gone — not abort
        # the whole restore (OCR C1/H1).
        log.warning(
            "Deletes still pending after wait for profile %s: %s "
            "(treating as still present; restoring only missing folders)",
            sanitize_for_log(ctx.profile_id),
            sanitize_for_log(", ".join(still_pending)),
        )
    return refreshed


def recover_missing_folders(
    ctx: SyncContext,
    snapshot: RecoverySnapshot,
    callbacks: RecoveryCallbacks,
) -> tuple[int, int]:
    """Recreate planned folders that are missing remotely.

    Callers inject ``callbacks`` so this module never imports ``sync.profile`` /
    ``sync.folders`` — avoiding a cycle.

    Returns ``(recovered_count, attempted_count)``. ``attempted_count == -1``
    means folder listing failed; callers must keep the snapshot and abort.
    Recorded deletes that still list under their old IDs are treated as present
    (no restore for those names); other missing planned folders are restored.
    """
    existing_folders = _list_folders_or_fail(ctx, callbacks)
    if existing_folders is None:
        return 0, -1

    existing_folders = _wait_out_pending_deletes(
        ctx, snapshot, callbacks, existing_folders
    )
    if existing_folders is None:
        return 0, -1

    missing = _missing_planned_folders(snapshot, existing_folders)
    if not missing:
        log.info(
            "Recovery check: all %d planned folder(s) already present for profile %s",
            len(snapshot.planned_folders),
            sanitize_for_log(ctx.profile_id),
        )
        return 0, 0

    recovered = sum(
        1
        for folder_data in missing
        if _restore_one_folder(
            callbacks.process_folder, ctx, folder_data, existing_folders
        )
    )
    log.warning(
        "Recovery finished for profile %s: restored %d/%d missing folder(s)",
        sanitize_for_log(ctx.profile_id),
        recovered,
        len(missing),
    )
    return recovered, len(missing)


def _is_deleted_record(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and isinstance(item.get("folder_id"), str)
    )


def _is_planned_folder(folder: Any) -> bool:
    if not isinstance(folder, dict):
        return False
    group = folder.get("group")
    return isinstance(group, dict) and isinstance(group.get("group"), str)


def _has_valid_header(raw: dict[str, Any], *, expected_profile: str) -> bool:
    return (
        raw.get("version") == SNAPSHOT_VERSION
        and raw.get("profile_id") == expected_profile
        and isinstance(raw.get("created_at"), str)
    )


def _has_valid_snapshot_shape(raw: dict[str, Any], *, expected_profile: str) -> bool:
    if not _has_valid_header(raw, expected_profile=expected_profile):
        return False
    deleted = raw.get("deleted_folders")
    planned = raw.get("planned_folders")
    if not isinstance(deleted, list) or not isinstance(planned, list):
        return False
    return all(_is_deleted_record(item) for item in deleted) and all(
        _is_planned_folder(folder) for folder in planned
    )


def _snapshot_from_raw(raw: dict[str, Any]) -> RecoverySnapshot:
    deleted = tuple(
        DeletedFolderRecord(name=item["name"], folder_id=item["folder_id"])
        for item in raw["deleted_folders"]
    )
    planned = tuple(raw["planned_folders"])
    return RecoverySnapshot(
        profile_id=str(raw["profile_id"]),
        created_at=str(raw["created_at"]),
        deleted_folders=deleted,
        planned_folders=planned,
    )


__all__ = [
    "DeletedFolderRecord",
    "RecoveryCallbacks",
    "RecoverySnapshot",
    "SNAPSHOT_VERSION",
    "build_snapshot",
    "clear_snapshot",
    "load_snapshot",
    "planned_folder_names",
    "profile_sync_lock",
    "recover_missing_folders",
    "snapshot_path",
    "write_snapshot",
]
