"""Existing rule collection and per-folder rule filtering."""

from __future__ import annotations

import concurrent.futures
import itertools

import httpx

import config
import sync
from display import pluralize
from validation import is_valid_rule, sanitize_for_log


def _fetch_root_rules(client: httpx.Client, profile_id: str) -> list[str]:
    """Fetch root-level rule PKs, returning an empty list on HTTP failure."""
    try:
        data = sync._api_get(client, f"{config.API_BASE}/{profile_id}/rules").json()
        root_rules = data.get("body", {}).get("rules", [])
        return [pk for rule in root_rules if (pk := rule.get("PK"))]
    except httpx.HTTPError as e:
        sync.log.debug(
            "Could not fetch root-level rules (will proceed with folder rules only): %s",
            sanitize_for_log(e),
        )
        return []


def _fetch_folder_rules(
    client: httpx.Client, profile_id: str, folder_id: str
) -> list[str]:
    """Fetch rule PKs for a single folder, logging and skipping on error."""
    try:
        data = sync._api_get(
            client, f"{config.API_BASE}/{profile_id}/rules/{folder_id}"
        ).json()
        folder_rules = data.get("body", {}).get("rules", [])
        return [pk for rule in folder_rules if (pk := rule.get("PK"))]
    except httpx.HTTPError as e:
        sync.log.debug(
            "Could not fetch rules for folder %s (will skip): %s",
            folder_id,
            sanitize_for_log(e),
        )
        return []
    except Exception as e:
        # Individual folder failure should not crash the overall sync.
        sync.log.warning(
            f"Error fetching rules for folder {folder_id}: {sanitize_for_log(e)}"
        )
        return []


def get_all_existing_rules(
    client: httpx.Client,
    profile_id: str,
    known_folders: dict[str, str] | None = None,
) -> set[str]:
    """
    Fetches all existing rules across root and all folders.

    Retrieves rules from the root level and all folders in parallel.
    Uses known_folders to avoid redundant API calls when provided.
    Returns set of rule IDs.
    """
    all_rules: set[str] = set()

    try:
        all_rules.update(_fetch_root_rules(client, profile_id))

        folders = (
            known_folders
            if known_folders is not None
            else sync.list_existing_folders(client, profile_id)
        )
        folder_ids = list(folders.values())

        if len(folder_ids) == 1:
            all_rules.update(_fetch_folder_rules(client, profile_id, folder_ids[0]))
        elif len(folder_ids) > 1:
            # Cap at 5 workers to stay friendly with API rate limits.
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(5, len(folder_ids))
            ) as executor:
                future_to_folder = {
                    executor.submit(
                        _fetch_folder_rules, client, profile_id, folder_id
                    ): folder_id
                    for folder_id in folder_ids
                }

                for future in concurrent.futures.as_completed(future_to_folder):
                    try:
                        result = future.result()
                        if result:
                            all_rules.update(result)
                    except Exception as e:
                        folder_id = future_to_folder[future]
                        sync.log.warning(
                            f"Failed to fetch rules for folder ID {folder_id}: {sanitize_for_log(e)}"
                        )

        sync.log.info(f"Total existing rules across all folders: {len(all_rules):,}")
        return all_rules
    except Exception as e:
        sync.log.error(f"Failed to get existing rules: {sanitize_for_log(e)}")
        return set()


def _deduplicate_hostnames(
    existing_rules: set[str], hostnames: list[str]
) -> dict[str, None]:
    """Optimization 1: Deduplicate and filter existing rules efficiently."""
    if not existing_rules:
        return dict.fromkeys(hostnames)

    # Filter first using itertools.filterfalse (C-speed), then deduplicate with dict.fromkeys.
    # This prevents redundant dictionary insertions for rules already in existing_rules,
    # and avoids materializing a large intermediate list before deduplication.
    return dict.fromkeys(itertools.filterfalse(existing_rules.__contains__, hostnames))


def _log_filtering_results(
    original_count: int,
    unique_hostnames_dict: dict[str, None],
    filtered_hostnames: list[str],
    folder_name: str,
) -> None:
    """Logs statistics for dropped entries and duplicated rules."""
    skipped_unsafe = len(unique_hostnames_dict) - len(filtered_hostnames)

    if skipped_unsafe > 0:
        is_safe = is_valid_rule
        sanitized_folder = sanitize_for_log(folder_name)
        for h in unique_hostnames_dict:
            if not is_safe(h):
                sync.log.warning(
                    f"Skipping unsafe rule in {sanitized_folder}: {sanitize_for_log(h)}"
                )
        sync.log.warning(
            f"Folder {sanitized_folder}: skipped {skipped_unsafe} unsafe {pluralize(skipped_unsafe, 'rule')}"
        )

    duplicates_count = original_count - len(filtered_hostnames) - skipped_unsafe

    if duplicates_count > 0:
        sync.log.info(
            f"Folder {sanitize_for_log(folder_name)}: skipping {duplicates_count} duplicate {pluralize(duplicates_count, 'rule')}"
        )


def _filter_rules_for_folder(
    existing_rules: set[str],
    hostnames: list[str],
    folder_name: str,
) -> list[str]:
    """
    Deduplicates and filters hostnames, logging dropped entries.
    """
    unique_hostnames_dict = _deduplicate_hostnames(existing_rules, hostnames)

    # NOTE: Use is_valid_rule (length + charset) so the hot path cannot drift
    # from the centralized validator. Inline issuperset skipped MAX_RULE_LENGTH
    # updates and other future checks.
    filtered_hostnames = [h for h in unique_hostnames_dict if is_valid_rule(h)]

    _log_filtering_results(
        len(hostnames), unique_hostnames_dict, filtered_hostnames, folder_name
    )

    return filtered_hostnames
