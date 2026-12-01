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
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

import sync
from cache import get_cache_dir
from models import FolderData, SyncContext
from validation import sanitize_for_log

log = logging.getLogger("sync")

SNAPSHOT_VERSION = 1


class DeletedFolderRecord(TypedDict):
    """Metadata for a folder removed (or about to be removed) during sync."""

    name: str
    folder_id: str


class RecoverySnapshot(TypedDict):
    """Disk-persisted recovery state for one profile sync."""

    version: int
    profile_id: str
    created_at: str
    deleted_folders: list[DeletedFolderRecord]
    planned_folders: list[FolderData]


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
        version=SNAPSHOT_VERSION,
        profile_id=profile_id,
        created_at=datetime.now(UTC).isoformat(),
        deleted_folders=[
            DeletedFolderRecord(name=name, folder_id=folder_id)
            for name, folder_id in deleted_folders
        ],
        planned_folders=list(planned_folders),
    )


def write_snapshot(snapshot: RecoverySnapshot, *, path: Path | None = None) -> Path:
    """Atomically persist a recovery snapshot with owner-only permissions."""
    target = path if path is not None else snapshot_path(snapshot["profile_id"])
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
            encoding="utf-8",
        ) as handle:
            temp_path = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            json.dump(snapshot, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(target)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    log.info(
        "Wrote recovery snapshot for profile %s (%d planned folder(s), %d delete(s))",
        sanitize_for_log(snapshot["profile_id"]),
        len(snapshot["planned_folders"]),
        len(snapshot["deleted_folders"]),
    )
    return target


def load_snapshot(
    profile_id: str, *, path: Path | None = None
) -> RecoverySnapshot | None:
    """Load a recovery snapshot if present and structurally valid."""
    target = path if path is not None else snapshot_path(profile_id)
    if not target.exists():
        return None

    try:
        with open(target, encoding="utf-8") as handle:
            raw: Any = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        log.warning(
            "Ignoring unreadable recovery snapshot %s: %s",
            sanitize_for_log(str(target)),
            sanitize_for_log(exc),
        )
        return None

    if not _is_valid_snapshot(raw, expected_profile=profile_id):
        log.warning(
            "Ignoring malformed recovery snapshot for profile %s",
            sanitize_for_log(profile_id),
        )
        return None

    # _is_valid_snapshot narrows structure; cast keeps the TypedDict return exact.
    return RecoverySnapshot(
        version=int(raw["version"]),
        profile_id=str(raw["profile_id"]),
        created_at=str(raw["created_at"]),
        deleted_folders=list(raw["deleted_folders"]),
        planned_folders=list(raw["planned_folders"]),
    )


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
    for folder in snapshot["planned_folders"]:
        group = folder.get("group")
        if isinstance(group, dict):
            name = group.get("group")
            if isinstance(name, str) and name.strip():
                names.add(name.strip())
    return names


def recover_missing_folders(
    ctx: SyncContext,
    snapshot: RecoverySnapshot,
    *,
    existing_folders: dict[str, str] | None = None,
) -> tuple[int, int]:
    """Recreate planned folders that are missing remotely.

    Returns ``(recovered_count, attempted_count)``.
    """
    if existing_folders is None:
        existing_folders = sync.list_existing_folders(ctx.client, ctx.profile_id)

    missing = [
        folder
        for folder in snapshot["planned_folders"]
        if _folder_name(folder) not in existing_folders
    ]
    if not missing:
        log.info(
            "Recovery check: all %d planned folder(s) already present for profile %s",
            len(snapshot["planned_folders"]),
            sanitize_for_log(ctx.profile_id),
        )
        return 0, 0

    recovered = 0
    for folder_data in missing:
        name = _folder_name(folder_data)
        log.warning(
            "Recovering missing folder %s for profile %s from snapshot",
            sanitize_for_log(name),
            sanitize_for_log(ctx.profile_id),
        )
        try:
            if sync._process_single_folder(ctx, folder_data):
                recovered += 1
                existing_folders[name] = existing_folders.get(name, "")
            else:
                log.error(
                    "Recovery failed for folder %s",
                    sanitize_for_log(name),
                )
        except Exception as exc:
            log.error(
                "Recovery raised for folder %s: %s",
                sanitize_for_log(name),
                sanitize_for_log(exc),
            )

    log.warning(
        "Recovery finished for profile %s: restored %d/%d missing folder(s)",
        sanitize_for_log(ctx.profile_id),
        recovered,
        len(missing),
    )
    return recovered, len(missing)


def _folder_name(folder_data: FolderData) -> str:
    return str(folder_data["group"]["group"]).strip()


def _is_valid_snapshot(raw: Any, *, expected_profile: str) -> bool:
    if not isinstance(raw, dict):
        return False
    if raw.get("version") != SNAPSHOT_VERSION:
        return False
    if raw.get("profile_id") != expected_profile:
        return False
    if not isinstance(raw.get("created_at"), str):
        return False
    deleted = raw.get("deleted_folders")
    planned = raw.get("planned_folders")
    if not isinstance(deleted, list) or not isinstance(planned, list):
        return False
    for item in deleted:
        if not isinstance(item, dict):
            return False
        if not isinstance(item.get("name"), str) or not isinstance(
            item.get("folder_id"), str
        ):
            return False
    for folder in planned:
        if not isinstance(folder, dict):
            return False
        group = folder.get("group")
        if not isinstance(group, dict) or not isinstance(group.get("group"), str):
            return False
    return True


__all__ = [
    "DeletedFolderRecord",
    "RecoverySnapshot",
    "SNAPSHOT_VERSION",
    "build_snapshot",
    "clear_snapshot",
    "load_snapshot",
    "planned_folder_names",
    "recover_missing_folders",
    "snapshot_path",
    "write_snapshot",
]
