"""Parallel fetching and validation of remote folder JSON data."""

from __future__ import annotations

import concurrent.futures
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

import sync
from display import Colors
from gh_client import fetch_folder_data
from models import FolderData, PlanEntry, RuleAction
from validation import sanitize_for_log


@dataclass(frozen=True, slots=True)
class ApplyRuleBatch:
    """One action + hostname batch that live apply would push for a folder."""

    action: RuleAction
    hostnames: list[str]


@dataclass(frozen=True, slots=True)
class ApplyFolderIntent:
    """Canonical per-folder intent shared by dry-run plan and live apply."""

    name: str
    main_action: RuleAction
    batches: tuple[ApplyRuleBatch, ...]

    @property
    def total_rules(self) -> int:
        return sum(len(batch.hostnames) for batch in self.batches)


def _hostnames_from_rules(rules: list | None) -> list[str]:
    if not rules:
        return []
    return [pk for rule in rules if (pk := rule.get("PK"))]


_MISSING = object()


def _parse_binary_action_field(
    raw_action: Mapping[str, Any], field: str, default: int
) -> int:
    """Parse a documented binary action field (0 or 1), accepting numeric strings."""
    if field not in raw_action:
        return default
    value = raw_action[field]
    if isinstance(value, bool):
        raise ValueError(f"Invalid action.{field}: expected 0 or 1")
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped in ("0", "1"):
            return int(stripped)
    raise ValueError(f"Invalid action.{field}: expected 0 or 1")


def _extract_rule_action(raw_action: Any = _MISSING) -> RuleAction:
    """Extract a validated RuleAction, defaulting only omitted action/fields."""
    if raw_action is _MISSING:
        return RuleAction(do=0, status=1)
    if not isinstance(raw_action, Mapping):
        raise ValueError("Invalid action payload: expected a mapping")
    return RuleAction(
        do=_parse_binary_action_field(raw_action, "do", 0),
        status=_parse_binary_action_field(raw_action, "status", 1),
    )


def describe_apply_intents(
    folder_data_list: Sequence[FolderData],
) -> list[ApplyFolderIntent]:
    """Derive the exact folder/rule intents that live apply will execute.

    Dry-run plans and live apply must agree on these intents so plan-versus-
    apply equivalence can be tested without duplicating extraction logic.
    """
    intents: list[ApplyFolderIntent] = []
    for folder_data in folder_data_list:
        grp = folder_data["group"]
        name = grp["group"].strip()
        main_action = _extract_rule_action(grp.get("action", _MISSING))

        if "rule_groups" in folder_data:
            batches = tuple(
                ApplyRuleBatch(
                    action=_extract_rule_action(rule_group.get("action", _MISSING)),
                    hostnames=_hostnames_from_rules(rule_group.get("rules", [])),
                )
                for rule_group in folder_data["rule_groups"]
            )
        else:
            batches = (
                ApplyRuleBatch(
                    action=main_action,
                    hostnames=_hostnames_from_rules(folder_data.get("rules", [])),
                ),
            )

        intents.append(
            ApplyFolderIntent(name=name, main_action=main_action, batches=batches)
        )
    return intents


def _fetch_all_folder_data(folder_urls: Sequence[str]) -> list[FolderData] | None:
    """Fetches folder data for all URLs in parallel."""
    folder_data_list: list[FolderData] = []

    def _fetch_if_valid(url: str):
        if sync.validate_folder_url(url):
            # fetch_folder_data performs schema validation even when _gh_get serves
            # the response from the cache populated by warm_up_cache.
            # Tests patch sync.plan.fetch_folder_data via this module attribute.
            return fetch_folder_data(url)
        return None

    with concurrent.futures.ThreadPoolExecutor() as executor:
        future_to_url = {
            executor.submit(_fetch_if_valid, url): url for url in folder_urls
        }

        for future in concurrent.futures.as_completed(future_to_url):
            url = future_to_url[future]
            try:
                result = future.result()
                if result:
                    folder_data_list.append(result)
            except (httpx.HTTPError, KeyError, ValueError) as e:
                sync.log.error(
                    f"Failed to fetch folder data from {sanitize_for_log(url)}: {sanitize_for_log(e)}"
                )
                continue

    if not folder_data_list:
        sync.log.error("No valid folder data found")
        hint_message = (
            "💡 Hint: Check your --folder-url flags or your config file "
            "(see --config, config.yaml, or config.yml) for typos or unreachable URLs"
        )
        if sync.USE_COLORS:
            sync.log.warning(f"{Colors.DIM}{hint_message}{Colors.ENDC}")
        else:
            sync.log.warning(hint_message)
        return None

    return folder_data_list


def _build_plan_entry(profile_id: str, folder_data_list: list[FolderData]) -> PlanEntry:
    """Builds the plan entry for a given profile.

    Plan folder names/rule counts/actions are derived from the same apply
    intents that live sync executes, preserving plan-versus-apply equivalence.
    """
    intents = describe_apply_intents(folder_data_list)
    plan_entry: PlanEntry = {"profile": profile_id, "folders": []}

    for folder_data, intent in zip(folder_data_list, intents, strict=True):
        if "rule_groups" in folder_data:
            plan_entry["folders"].append(
                {
                    "name": intent.name,
                    "rules": intent.total_rules,
                    "rule_groups": [
                        {
                            "rules": len(batch.hostnames),
                            "action": batch.action.do,
                            "status": batch.action.status,
                        }
                        for batch in intent.batches
                    ],
                }
            )
        else:
            plan_entry["folders"].append(
                {
                    "name": intent.name,
                    "rules": intent.total_rules,
                    "action": intent.main_action.do,
                    "status": intent.main_action.status,
                }
            )
    return plan_entry
