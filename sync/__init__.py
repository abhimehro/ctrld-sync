"""Control D folder/rule synchronization package."""

from __future__ import annotations

import concurrent.futures  # noqa: F401
import logging

import api_client
import display
import gh_client
import sync.batches
import sync.client
import sync.folders
import sync.plan
import sync.profile
import sync.recovery
import sync.rules
import validation

log = logging.getLogger("sync")
USE_COLORS = display.USE_COLORS

_api_get = api_client._api_get
_api_post = api_client._api_post
_api_post_form = api_client._api_post_form
_api_delete = api_client._api_delete

countdown_timer = display.countdown_timer

validate_folder_url = validation.validate_folder_url
validate_hostname = validation.validate_hostname

_cache = gh_client._cache

create_client = sync.client.create_client
create_folder = sync.folders.create_folder
delete_folder = sync.folders.delete_folder
list_existing_folders = sync.folders.list_existing_folders
verify_access_and_get_folders = sync.folders.verify_access_and_get_folders
_extract_from_groups_list = sync.folders._extract_from_groups_list
_poll_for_folder_id = sync.folders._poll_for_folder_id
get_all_existing_rules = sync.rules.get_all_existing_rules
push_rules = sync.batches.push_rules
_build_plan_entry = sync.plan._build_plan_entry
_fetch_all_folder_data = sync.plan._fetch_all_folder_data
describe_apply_intents = sync.plan.describe_apply_intents
_FolderPreparationContext = sync.profile._FolderPreparationContext
_prepare_folders_and_rules = sync.profile._prepare_folders_and_rules
process_single_folder = sync.profile.process_single_folder
_process_single_folder = sync.profile.process_single_folder
sync_profile = sync.profile.sync_profile
build_snapshot = sync.recovery.build_snapshot
clear_snapshot = sync.recovery.clear_snapshot
load_snapshot = sync.recovery.load_snapshot
recover_missing_folders = sync.recovery.recover_missing_folders
snapshot_path = sync.recovery.snapshot_path
write_snapshot = sync.recovery.write_snapshot

__all__ = [
    "create_client",
    "sync_profile",
    "push_rules",
    "get_all_existing_rules",
    "list_existing_folders",
    "verify_access_and_get_folders",
    "delete_folder",
    "create_folder",
]
