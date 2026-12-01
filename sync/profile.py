"""Per-profile orchestration: plan, delete, create folders and push rules."""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass

import httpx

import config
import sync
from display import pluralize, print_plan_details
from models import FolderData, SyncContext, SyncProfileOptions
from sync import folders as folders_mod
from sync.plan import ApplyFolderIntent, describe_apply_intents
from sync.recovery import (
    RecoveryCallbacks,
    build_snapshot,
    clear_snapshot,
    load_snapshot,
    recover_missing_folders,
    write_snapshot,
)
from validation import sanitize_for_log


@dataclass(frozen=True, slots=True)
class _FolderPreparationContext:
    """Shared state for preparing folders and collecting existing rules."""

    client: httpx.Client
    profile_id: str
    shared_executor: concurrent.futures.ThreadPoolExecutor
    no_delete: bool


@dataclass(frozen=True, slots=True)
class _PreparedFolders:
    """Result of access check, optional deletes, and existing-rule scan."""

    existing_folders: dict[str, str]
    existing_rules: set[str]
    deleted_folders: list[tuple[str, str]]
    deletion_occurred: bool


def _partition_folders_for_deletion(
    prep: _FolderPreparationContext,
    folder_data_list: list[FolderData],
    existing_folders: dict[str, str],
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Partition replacement folders while preserving target order."""
    folders_to_delete: list[tuple[str, str]] = []
    folders_to_scan = existing_folders.copy()

    if prep.no_delete:
        return folders_to_delete, folders_to_scan

    for folder_data in folder_data_list:
        name = folder_data["group"]["group"].strip()
        if name in existing_folders:
            folders_to_delete.append((name, existing_folders[name]))
            folders_to_scan.pop(name, None)

    return folders_to_delete, folders_to_scan


def _delete_folders(
    prep: _FolderPreparationContext,
    folders_to_delete: list[tuple[str, str]],
    existing_folders: dict[str, str],
) -> bool:
    """Delete replacement folders and return whether any deletion succeeded."""
    future_to_name = {
        prep.shared_executor.submit(
            sync.delete_folder, prep.client, prep.profile_id, name, folder_id
        ): name
        for name, folder_id in folders_to_delete
    }
    deletion_occurred = False

    for future in concurrent.futures.as_completed(future_to_name):
        name = future_to_name[future]
        try:
            if future.result():
                del existing_folders[name]
                deletion_occurred = True
        except Exception as exc:
            sync.log.error(
                "Failed to delete folder %s: %s",
                sanitize_for_log(name),
                sanitize_for_log(exc),
            )

    return deletion_occurred


def _wait_for_deletions(deletion_occurred: bool) -> None:
    """Wait for successfully deleted folders to leave the API."""
    if not deletion_occurred:
        return
    if not sync.USE_COLORS:
        sync.log.info(
            "Waiting 60s for deletions to propagate (prevents 'Badware Hoster' zombie state)..."
        )
    sync.countdown_timer(60, "Waiting for deletions to propagate")


def _resolve_rules_future(
    existing_rules_future: concurrent.futures.Future[set[str]],
) -> set[str]:
    """Resolve the background rules scan using its current error boundary."""
    try:
        return existing_rules_future.result()
    except Exception as e:
        sync.log.error(
            f"Failed to fetch existing rules in background: {sanitize_for_log(e)}"
        )
        return set()


def _prepare_folders_and_rules(
    prep: _FolderPreparationContext,
    folder_data_list: list[FolderData],
) -> _PreparedFolders | None:
    """
    Verifies access, snapshots planned deletes, deletes old folders, and
    fetches existing rules in background.
    """
    existing_folders = sync.verify_access_and_get_folders(prep.client, prep.profile_id)
    if existing_folders is None:
        return None

    folders_to_delete, folders_to_scan = _partition_folders_for_deletion(
        prep, folder_data_list, existing_folders
    )
    existing_rules_future = prep.shared_executor.submit(
        sync.get_all_existing_rules, prep.client, prep.profile_id, folders_to_scan
    )

    deletion_occurred = False
    deleted_folders: list[tuple[str, str]] = []

    if not prep.no_delete and folders_to_delete:
        # SECURITY: Persist planned payloads *before* destructive deletes so a
        # mid-sequence crash remains recoverable from local snapshot state.
        snapshot = build_snapshot(
            prep.profile_id, folder_data_list, folders_to_delete
        )
        write_snapshot(snapshot)
        deleted_folders = list(folders_to_delete)
        deletion_occurred = _delete_folders(prep, folders_to_delete, existing_folders)
        _wait_for_deletions(deletion_occurred)

    existing_rules = _resolve_rules_future(existing_rules_future)
    return _PreparedFolders(
        existing_folders=existing_folders,
        existing_rules=existing_rules,
        deleted_folders=deleted_folders,
        deletion_occurred=deletion_occurred,
    )


def _maybe_recover_stale_snapshot(
    client: httpx.Client,
    profile_id: str,
    existing_rules: set[str],
    batch_executor: concurrent.futures.Executor,
) -> bool:
    """Restore leftovers from an interrupted sync.

    Returns ``True`` when the live sync may continue (no snapshot, or every
    missing folder was restored). Returns ``False`` when recovery was
    incomplete so the caller can abort before preparation overwrites the
    existing snapshot.
    """
    stale = load_snapshot(profile_id)
    if stale is None:
        return True

    sync.log.warning(
        "Found recovery snapshot from interrupted sync for profile %s (created %s)",
        sanitize_for_log(profile_id),
        sanitize_for_log(stale.created_at),
    )
    ctx = SyncContext(
        profile_id=profile_id,
        client=client,
        existing_rules=existing_rules,
        batch_executor=batch_executor,
    )
    recovered, attempted = recover_missing_folders(
        ctx,
        stale,
        RecoveryCallbacks(
            process_folder=process_single_folder,
            list_folders=folders_mod.list_existing_folders,
        ),
    )
    if attempted and recovered != attempted:
        sync.log.error(
            "Stale recovery incomplete for profile %s (%d/%d); aborting before new sync",
            sanitize_for_log(profile_id),
            recovered,
            attempted,
        )
        return False

    clear_snapshot(profile_id)
    return True


def _log_sync_complete(success_count: int, total: int) -> None:
    sync.log.info(
        "Sync complete: %d/%d %s processed successfully",
        success_count,
        total,
        pluralize(total, "folder"),
    )


def _run_apply_phase(
    ctx: SyncContext, folder_data_list: list[FolderData]
) -> tuple[int, bool]:
    """Run create/push and return ``(success_count, all_ok)``."""
    try:
        success_count = _process_folders(ctx, folder_data_list)
    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
        sync.log.error(
            "Apply phase failed for profile %s: %s",
            sanitize_for_log(ctx.profile_id),
            sanitize_for_log(exc),
        )
        return 0, False
    return success_count, success_count == len(folder_data_list)


def _recover_after_failed_apply(
    ctx: SyncContext, success_count: int, total: int
) -> bool:
    """Restore missing folders from snapshot after a partial apply."""
    snapshot = load_snapshot(ctx.profile_id)
    if snapshot is None:
        return False

    sync.log.warning(
        "Apply incomplete after deletions; attempting snapshot recovery for profile %s",
        sanitize_for_log(ctx.profile_id),
    )
    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=process_single_folder,
            list_folders=folders_mod.list_existing_folders,
        ),
    )
    if attempted and recovered != attempted:
        return False

    clear_snapshot(ctx.profile_id)
    if recovered:
        sync.log.warning(
            "Recovered incomplete sync for profile %s via snapshot (%d folder(s) restored)",
            sanitize_for_log(ctx.profile_id),
            recovered,
        )
    if recovered == attempted and success_count + recovered >= total:
        _log_sync_complete(total, total)
        return True
    return False


def _apply_folders_with_recovery(
    ctx: SyncContext,
    folder_data_list: list[FolderData],
    *,
    deletions_pending_recovery: bool,
) -> bool:
    """Create/push folders; on failure after deletes, restore from snapshot.

    Successful applies clear a snapshot only when this run owned it (wrote it
    because deletes were planned). That preserves unresolved recovery data when
    ``--no-delete`` skips stale recovery.
    """
    total = len(folder_data_list)
    success_count, all_ok = _run_apply_phase(ctx, folder_data_list)
    if all_ok:
        if deletions_pending_recovery:
            clear_snapshot(ctx.profile_id)
        _log_sync_complete(success_count, total)
        return True

    if deletions_pending_recovery and _recover_after_failed_apply(
        ctx, success_count, total
    ):
        return True

    _log_sync_complete(success_count, total)
    return False


def _sync_profile_live(
    options: SyncProfileOptions,
    folder_data_list: list[FolderData],
) -> bool:
    """Execute the live (non-dry-run) portion of a profile sync."""
    with (
        concurrent.futures.ThreadPoolExecutor(
            max_workers=config.DELETE_WORKERS
        ) as shared_executor,
        sync.create_client(options.token) as client,
    ):
        # Recover leftovers from a previously interrupted delete/recreate cycle
        # before starting a new destructive sequence.
        if not options.no_delete and not _maybe_recover_stale_snapshot(
            client, options.profile_id, set(), shared_executor
        ):
            return False

        prep = _FolderPreparationContext(
            client=client,
            profile_id=options.profile_id,
            shared_executor=shared_executor,
            no_delete=options.no_delete,
        )
        prepared = _prepare_folders_and_rules(prep, folder_data_list)
        if prepared is None:
            return False

        ctx = SyncContext(
            profile_id=options.profile_id,
            client=client,
            existing_rules=prepared.existing_rules,
            batch_executor=shared_executor,
        )

        return _apply_folders_with_recovery(
            ctx,
            folder_data_list,
            deletions_pending_recovery=bool(prepared.deleted_folders)
            or prepared.deletion_occurred,
        )


def process_single_folder(
    ctx: SyncContext,
    folder_data: FolderData,
    intent: ApplyFolderIntent | None = None,
) -> bool:
    """Create one folder and push its rule batches from shared apply intents."""
    if intent is None:
        intent = describe_apply_intents([folder_data])[0]

    folder_id = sync.create_folder(ctx, intent.name, intent.main_action)
    if not folder_id:
        return False

    folder_success = True
    for batch in intent.batches:
        if not sync.push_rules(
            ctx,
            intent.name,
            folder_id,
            batch.action,
            batch.hostnames,
        ):
            folder_success = False

    return folder_success


# Keep the historical private alias for existing tests and package exports.
_process_single_folder = process_single_folder


def _process_folders(
    ctx: SyncContext,
    folder_data_list: list[FolderData],
) -> int:
    """Process folders serially (max_workers=1) and return the success count."""
    intents = describe_apply_intents(folder_data_list)
    success_count = 0
    # CRITICAL FIX: Switch to Serial Processing (1 worker)
    # This prevents API rate limits and ensures stability for large folders.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future_to_folder = {
            executor.submit(
                process_single_folder, ctx, folder_data, intent
            ): folder_data
            for folder_data, intent in zip(folder_data_list, intents, strict=True)
        }

        for future in concurrent.futures.as_completed(future_to_folder):
            folder_data = future_to_folder[future]
            folder_name = folder_data["group"]["group"].strip()
            try:
                if future.result():
                    success_count += 1
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
                sync.log.error(
                    f"Failed to process folder '{sanitize_for_log(folder_name)}': {sanitize_for_log(e)}"
                )

    return success_count


def sync_profile(options: SyncProfileOptions) -> bool:
    """
    Synchronizes Control D folders from remote blocklist URLs.

    Fetches folder data, optionally deletes existing folders with same names,
    creates new folders, and pushes rules in batches. In dry-run mode, only
    generates a plan without making API changes. Returns True if all folders
    sync successfully.
    """
    # SECURITY: Clear cached DNS validations at the start of each sync run.
    # This prevents TOCTOU issues where a domain's IP could change between runs.
    sync.validate_folder_url.cache_clear()
    sync.validate_hostname.cache_clear()

    try:
        folder_data_list = sync._fetch_all_folder_data(options.folder_urls)
        if folder_data_list is None:
            return False

        # Build plan entries
        plan_entry = sync._build_plan_entry(options.profile_id, folder_data_list)

        if options.plan_accumulator is not None:
            options.plan_accumulator.append(plan_entry)

        if options.dry_run:
            print_plan_details(plan_entry)
            sync.log.info("Dry-run complete: no API calls were made.")
            return True

        return _sync_profile_live(options, folder_data_list)

    except Exception as e:
        sync.log.error(
            f"Unexpected error during sync for profile {options.profile_id}: {sanitize_for_log(e)}"
        )
        return False
