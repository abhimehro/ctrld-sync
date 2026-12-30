"""Tests for sync recovery snapshots and plan-versus-apply equivalence."""

from __future__ import annotations

import concurrent.futures
import json
import stat
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import sync
from models import FolderData, RuleAction, SyncContext, SyncProfileOptions
from sync.plan import describe_apply_intents
from sync.recovery import (
    RecoveryCallbacks,
    build_snapshot,
    clear_snapshot,
    load_snapshot,
    planned_folder_names,
    recover_missing_folders,
    snapshot_path,
    write_snapshot,
)


def _legacy_folder(name: str, hosts: list[str], *, do: int = 0) -> FolderData:
    return {
        "group": {"group": name, "action": {"do": do, "status": 1}},
        "rules": [{"PK": host} for host in hosts],
    }


def _multi_folder(name: str) -> FolderData:
    return {
        "group": {"group": name, "action": {"do": 0, "status": 1}},
        "rule_groups": [
            {
                "action": {"do": 0, "status": 1},
                "rules": [{"PK": "bad.example"}],
            },
            {
                "action": {"do": 1, "status": 1},
                "rules": [{"PK": "ok.example"}, {"PK": "also-ok.example"}],
            },
        ],
    }


def test_snapshot_roundtrip_is_atomic_and_owner_only(tmp_path: Path):
    planned = [_legacy_folder("Ads", ["a.example", "b.example"])]
    snap = build_snapshot("prof-1", planned, [("Ads", "old-id")])
    path = write_snapshot(snap, path=tmp_path / "recovery-prof-1.json")

    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".recovery-prof-1.json.*.tmp")) == []

    loaded = load_snapshot("prof-1", path=path)
    assert loaded is not None
    assert loaded.profile_id == "prof-1"
    assert loaded.deleted_folders == (
        sync.recovery.DeletedFolderRecord(name="Ads", folder_id="old-id"),
    )
    assert loaded.planned_folders[0]["group"]["group"] == "Ads"

    clear_snapshot("prof-1", path=path)
    assert not path.exists()
    assert load_snapshot("prof-1", path=path) is None


def test_snapshot_path_sanitizes_profile_id(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    path = snapshot_path("../evil/profile")
    assert path.parent == tmp_path
    assert path.name == "recovery-___evil_profile.json"
    assert ".." not in path.name


def test_load_snapshot_rejects_wrong_profile_and_malformed(tmp_path: Path):
    good = build_snapshot("a", [_legacy_folder("F", ["x.example"])], [])
    path = tmp_path / "recovery-a.json"
    write_snapshot(good, path=path)

    assert load_snapshot("b", path=path) is None

    path.write_text("{not-json", encoding="utf-8")
    assert load_snapshot("a", path=path) is None

    path.write_text(json.dumps({"version": 1, "profile_id": "a"}), encoding="utf-8")
    assert load_snapshot("a", path=path) is None

    path.write_bytes(b"\xff\xfe not utf-8")
    assert load_snapshot("a", path=path) is None


def test_plan_versus_apply_intents_match_legacy_and_multi():
    folders = [
        _legacy_folder("Legacy", ["one.example", "two.example"], do=1),
        _multi_folder("Mixed"),
    ]
    intents = describe_apply_intents(folders)
    plan = sync._build_plan_entry("profile", folders)

    assert [folder["name"] for folder in plan["folders"]] == [
        intent.name for intent in intents
    ]
    assert [folder["rules"] for folder in plan["folders"]] == [
        intent.total_rules for intent in intents
    ]

    legacy_intent, mixed_intent = intents
    assert legacy_intent.main_action == RuleAction(do=1, status=1)
    assert legacy_intent.batches[0].hostnames == ["one.example", "two.example"]
    assert mixed_intent.total_rules == 3
    assert [batch.action.do for batch in mixed_intent.batches] == [0, 1]
    assert mixed_intent.batches[1].hostnames == ["ok.example", "also-ok.example"]

    # Plan multi-action shape mirrors apply batches exactly.
    mixed_plan = plan["folders"][1]
    assert "rule_groups" in mixed_plan
    assert mixed_plan["rule_groups"] == [
        {"rules": 1, "action": 0, "status": 1},
        {"rules": 2, "action": 1, "status": 1},
    ]


def test_process_single_folder_uses_apply_intents(monkeypatch):
    intent = describe_apply_intents([_multi_folder("Mixed")])[0]
    pushes: list[tuple[str, RuleAction, list[str]]] = []

    monkeypatch.setattr(sync, "create_folder", lambda *_args: "new-id")

    def capture_push(ctx, name, folder_id, action, hostnames):
        pushes.append((name, action, list(hostnames)))
        return True

    monkeypatch.setattr(sync, "push_rules", capture_push)

    ctx = SyncContext(profile_id="p", client=MagicMock(), existing_rules=set())
    assert sync._process_single_folder(ctx, _multi_folder("Mixed"), intent) is True
    assert pushes == [
        ("Mixed", RuleAction(do=0, status=1), ["bad.example"]),
        ("Mixed", RuleAction(do=1, status=1), ["ok.example", "also-ok.example"]),
    ]


def test_recover_missing_folders_recreates_only_absent():
    snapshot = build_snapshot(
        "p",
        [_legacy_folder("Gone", ["a.example"]), _legacy_folder("Keep", ["b.example"])],
        [("Gone", "1"), ("Keep", "2")],
    )
    processed: list[str] = []

    def process(ctx, folder_data, intent=None):
        processed.append(folder_data["group"]["group"])
        return True

    ctx = SyncContext(profile_id="p", client=MagicMock(), existing_rules=set())
    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=process,
            list_folders=lambda *_args: {"Keep": "still-here"},
        ),
    )
    assert (recovered, attempted) == (1, 1)
    assert processed == ["Gone"]


def test_interrupt_between_delete_and_recreate_recovers(monkeypatch, tmp_path: Path):
    """Simulate crash after deletes: next apply restores from snapshot."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)

    planned = [
        _legacy_folder("Ads", ["ads.example"]),
        _legacy_folder("Malware", ["bad.example"]),
    ]
    snap = build_snapshot(
        "profile-x", planned, [("Ads", "id-a"), ("Malware", "id-m")]
    )
    write_snapshot(snap)

    # Interrupt window: folders deleted, recreate never ran.
    restored: list[str] = []

    def process(ctx, folder_data, intent=None):
        restored.append(folder_data["group"]["group"].strip())
        return True

    ctx = SyncContext(profile_id="profile-x", client=MagicMock(), existing_rules=set())
    snapshot = load_snapshot("profile-x")
    assert snapshot is not None
    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=process,
            list_folders=lambda *_args: {},
        ),
    )
    assert recovered == attempted == 2
    assert set(restored) == {"Ads", "Malware"}


def test_recover_entry_points_guard_missing_snapshot(monkeypatch, tmp_path: Path):
    """Production callers must no-op when load_snapshot returns None."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(sync.profile, "load_snapshot", lambda *_a, **_k: None)

    assert (
        sync.profile._maybe_recover_stale_snapshot(
            MagicMock(), "prof", set(), MagicMock()
        )
        is True
    )
    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())
    assert sync.profile._recover_after_failed_apply(ctx, 0, 1) is False


def test_recover_pending_skips_remote_list_when_no_snapshot(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)

    def fail_list(*_args, **_kwargs):
        raise AssertionError("folder list must not run without a recovery snapshot")

    monkeypatch.setattr(sync, "verify_access_and_get_folders", fail_list)
    monkeypatch.setattr(sync, "get_all_existing_rules", fail_list)

    options = SyncProfileOptions(
        token="tok",
        profile_id="prof",
        folder_urls=[],
        dry_run=False,
        no_delete=False,
        plan_accumulator=None,
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        assert (
            sync.profile._recover_pending_for_profile(
                options,
                client=MagicMock(),
                batch_executor=ex,
            )
            is True
        )


def test_apply_failure_after_delete_triggers_recovery(monkeypatch, tmp_path: Path):
    """Live apply that fails after deletions restores missing folders."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(sync, "countdown_timer", lambda *_a, **_k: None)

    planned = [_legacy_folder("Ads", ["ads.example"])]
    write_snapshot(build_snapshot("prof", planned, [("Ads", "old")]))

    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())
    monkeypatch.setattr(sync.profile, "_process_folders", lambda *_args: 0)
    monkeypatch.setattr(sync, "verify_access_and_get_folders", lambda *_a: {})

    restored: list[str] = []

    def process(_ctx, folder_data, intent=None):
        restored.append(folder_data["group"]["group"])
        return True

    monkeypatch.setattr(sync.profile, "process_single_folder", process)

    ok = sync.profile._apply_folders_with_recovery(
        ctx, planned, deletions_pending_recovery=True
    )
    assert ok is True
    assert restored == ["Ads"]
    assert load_snapshot("prof") is None


def test_apply_unexpected_exception_still_recovers(monkeypatch, tmp_path: Path):
    """Unexpected apply Exception must still reach snapshot recovery."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(sync, "countdown_timer", lambda *_a, **_k: None)
    planned = [_legacy_folder("Ads", ["ads.example"])]
    write_snapshot(build_snapshot("prof", planned, [("Ads", "old")]))
    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())

    def boom(*_a, **_k):
        raise AttributeError("unexpected apply failure")

    monkeypatch.setattr(sync.profile, "_process_folders", boom)
    monkeypatch.setattr(sync, "verify_access_and_get_folders", lambda *_a: {})
    monkeypatch.setattr(sync.profile, "process_single_folder", lambda *_a, **_k: True)

    ok = sync.profile._apply_folders_with_recovery(
        ctx, planned, deletions_pending_recovery=True
    )
    assert ok is True
    assert load_snapshot("prof") is None


def test_prepare_writes_snapshot_before_delete(monkeypatch, tmp_path: Path):
    order: list[str] = []

    class Immediate:
        def submit(self, fn, *args):
            order.append(fn.__name__)
            fut: Future = Future()
            try:
                fut.set_result(fn(*args))
            except Exception as exc:
                fut.set_exception(exc)
            return fut

    existing = {"Ads": "id-1"}
    monkeypatch.setattr(sync, "verify_access_and_get_folders", lambda *a: existing)
    monkeypatch.setattr(
        sync,
        "get_all_existing_rules",
        lambda *a: order.append("rules-body") or set(),
    )
    monkeypatch.setattr(
        sync,
        "delete_folder",
        lambda *a: order.append("delete-body") or True,
    )
    monkeypatch.setattr(sync, "countdown_timer", lambda *a: order.append("wait"))
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)

    def tracking_write(snapshot):
        order.append("snapshot")
        return write_snapshot(snapshot)

    monkeypatch.setattr(sync.profile, "write_snapshot", tracking_write)

    prep = sync._FolderPreparationContext(
        client=MagicMock(),
        profile_id="prof",
        shared_executor=Immediate(),  # type: ignore[arg-type]
        no_delete=False,
    )
    result = sync._prepare_folders_and_rules(prep, [_legacy_folder("Ads", ["x.example"])])
    assert result is not None
    assert result.deletion_occurred is True
    assert "snapshot" in order
    assert order.index("snapshot") < order.index("delete-body")
    assert load_snapshot("prof") is not None


def test_sync_profile_live_recovers_stale_snapshot_before_new_deletes(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)

    stale = build_snapshot(
        "prof",
        [_legacy_folder("OldGap", ["gap.example"])],
        [("OldGap", "gone")],
    )
    write_snapshot(stale)

    mock_client = MagicMock()
    mock_client_ctx = MagicMock(
        __enter__=lambda self: mock_client, __exit__=lambda *a: None
    )
    monkeypatch.setattr(sync, "create_client", lambda _token: mock_client_ctx)
    monkeypatch.setattr(
        sync.folders, "verify_access_and_get_folders", lambda *_a: {"Fresh": "f1"}
    )
    monkeypatch.setattr(
        sync, "verify_access_and_get_folders", lambda *_a: {"Fresh": "f1"}
    )
    monkeypatch.setattr(sync, "get_all_existing_rules", lambda *_a: set())
    monkeypatch.setattr(sync, "delete_folder", lambda *_a: True)
    monkeypatch.setattr(sync, "countdown_timer", lambda *_a: None)
    monkeypatch.setattr(sync, "create_folder", lambda *_a: "new")
    monkeypatch.setattr(sync, "push_rules", lambda *_a: True)

    recovered: list[str] = []
    real_process = sync.profile.process_single_folder

    def tracking_process(ctx, folder_data, intent=None):
        name = folder_data["group"]["group"].strip()
        recovered.append(name)
        return real_process(ctx, folder_data, intent)

    monkeypatch.setattr(sync.profile, "process_single_folder", tracking_process)
    monkeypatch.setattr(sync, "_process_single_folder", tracking_process)
    monkeypatch.setattr(sync, "process_single_folder", tracking_process)

    # Avoid re-writing/reading through unexpected cache paths during prepare.
    monkeypatch.setattr(
        sync.profile,
        "write_snapshot",
        lambda snap: write_snapshot(snap, path=tmp_path / "recovery-prof.json"),
    )
    monkeypatch.setattr(
        sync.profile,
        "load_snapshot",
        lambda profile_id: load_snapshot(
            profile_id, path=tmp_path / f"recovery-{profile_id}.json"
        ),
    )
    monkeypatch.setattr(
        sync.profile,
        "clear_snapshot",
        lambda profile_id: clear_snapshot(
            profile_id, path=tmp_path / f"recovery-{profile_id}.json"
        ),
    )

    ok = sync.profile._sync_profile_live(
        SyncProfileOptions(
            profile_id="prof",
            folder_urls=["https://example.com/fresh.json"],
            token="tok",
            no_delete=False,
        ),
        [_legacy_folder("Fresh", ["fresh.example"])],
    )
    assert ok is True
    assert "OldGap" in recovered
    assert "Fresh" in recovered


def _patch_snapshot_cache(monkeypatch, tmp_path: Path) -> None:
    """Route profile recovery I/O through tmp_path for isolated tests."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(sync, "countdown_timer", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sync.profile,
        "write_snapshot",
        lambda snap: write_snapshot(snap, path=tmp_path / "recovery-prof.json"),
    )
    monkeypatch.setattr(
        sync.profile,
        "load_snapshot",
        lambda profile_id: load_snapshot(
            profile_id, path=tmp_path / f"recovery-{profile_id}.json"
        ),
    )
    monkeypatch.setattr(
        sync.profile,
        "clear_snapshot",
        lambda profile_id: clear_snapshot(
            profile_id, path=tmp_path / f"recovery-{profile_id}.json"
        ),
    )


def _assert_incomplete_stale_recovery_aborts(
    monkeypatch,
    tmp_path: Path,
    *,
    no_delete: bool,
    existing_rules: set[str],
) -> None:
    """Shared fixture path: unresolved OldGap keeps the journal and skips prepare.

    Covers both delete-enabled and ``--no-delete`` live syncs so the abort
    contract stays identical without duplicating the arrange/act/assert body.
    """
    _patch_snapshot_cache(monkeypatch, tmp_path)

    stale = build_snapshot(
        "prof",
        [_legacy_folder("OldGap", ["gap.example"])],
        [("OldGap", "gone")],
    )
    write_snapshot(stale, path=tmp_path / "recovery-prof.json")

    mock_client = MagicMock()
    mock_client_ctx = MagicMock(
        __enter__=lambda self: mock_client, __exit__=lambda *a: None
    )
    monkeypatch.setattr(sync, "create_client", lambda _token: mock_client_ctx)
    monkeypatch.setattr(sync.folders, "verify_access_and_get_folders", lambda *_a: {})
    monkeypatch.setattr(sync, "verify_access_and_get_folders", lambda *_a: {})
    monkeypatch.setattr(
        sync, "get_all_existing_rules", lambda *_a: set(existing_rules)
    )
    monkeypatch.setattr(
        sync.profile, "process_single_folder", lambda *_a, **_k: False
    )

    prepare_calls: list[str] = []

    def boom_prepare(*_args, **_kwargs):
        prepare_calls.append("prepare")
        raise AssertionError("prepare must not run after incomplete stale recovery")

    monkeypatch.setattr(sync.profile, "_prepare_folders_and_rules", boom_prepare)

    ok = sync.profile._sync_profile_live(
        SyncProfileOptions(
            profile_id="prof",
            folder_urls=["https://example.com/fresh.json"],
            token="tok",
            no_delete=no_delete,
        ),
        [_legacy_folder("Fresh", ["fresh.example"])],
    )
    assert ok is False
    assert prepare_calls == []
    remaining = load_snapshot("prof", path=tmp_path / "recovery-prof.json")
    assert remaining is not None
    assert planned_folder_names(remaining) == {"OldGap"}


@pytest.mark.parametrize(
    ("no_delete", "existing_rules"),
    [
        (False, set()),
        (True, {"keep.example"}),
    ],
    ids=["with-delete", "no-delete"],
)
def test_incomplete_stale_recovery_aborts_before_prepare(
    monkeypatch,
    tmp_path: Path,
    no_delete: bool,
    existing_rules: set[str],
):
    """Failed OldGap restore keeps the snapshot and skips prepare (both delete modes)."""
    _assert_incomplete_stale_recovery_aborts(
        monkeypatch,
        tmp_path,
        no_delete=no_delete,
        existing_rules=existing_rules,
    )


def test_pending_delete_ids_wait_then_treat_as_present(monkeypatch, tmp_path: Path):
    """Old IDs still listed: wait for propagation, then treat as present (OCR H1)."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    waits: list[str] = []
    monkeypatch.setattr(sync, "countdown_timer", lambda *_a, **_k: waits.append("wait"))

    snapshot = build_snapshot(
        "prof",
        [_legacy_folder("Ads", ["ads.example"])],
        [("Ads", "old-id")],
    )
    write_snapshot(snapshot)
    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())
    process_calls: list[str] = []

    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=lambda *_a, **_k: process_calls.append("process") or True,
            list_folders=lambda *_a: {"Ads": "old-id"},
            wait_for_propagation=lambda: waits.append("propagate"),
        ),
    )
    assert waits == ["propagate"]
    assert process_calls == []
    assert (recovered, attempted) == (0, 0)


def test_pending_delete_does_not_block_restore_of_already_missing(
    monkeypatch, tmp_path: Path
):
    """Still-pending B must not skip restore of already-deleted A (OCR C1)."""
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    waits: list[str] = []
    restored: list[str] = []

    snapshot = build_snapshot(
        "prof",
        [
            _legacy_folder("A", ["a.example"]),
            _legacy_folder("B", ["b.example"]),
        ],
        [("A", "id-a"), ("B", "id-b")],
    )
    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())

    def process_folder(_ctx, folder_data, *_a, **_k):
        restored.append(folder_data["group"]["group"])
        return True

    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=process_folder,
            # A already gone; B still listed under the pre-delete ID.
            list_folders=lambda *_a: {"B": "id-b"},
            wait_for_propagation=lambda: waits.append("propagate"),
        ),
    )
    assert waits == ["propagate"]
    assert restored == ["A"]
    assert (recovered, attempted) == (1, 1)


def test_listing_failure_does_not_mass_recreate(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sync.recovery, "get_cache_dir", lambda: tmp_path)
    snapshot = build_snapshot(
        "prof", [_legacy_folder("Ads", ["ads.example"])], [("Ads", "old")]
    )
    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())
    calls: list[str] = []

    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=lambda *_a, **_k: calls.append("process") or True,
            list_folders=lambda *_a: None,
        ),
    )
    assert (recovered, attempted) == (0, -1)
    assert calls == []


def test_recover_legacy_snapshot_discards_empty_rule_group_with_invalid_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy snapshots with empty rule_groups containing do=9 must still restore."""
    mixed_legacy: FolderData = {
        "group": {"group": "MixedLegacy", "action": {"do": 0, "status": 1}},
        "rule_groups": [
            {"action": {"do": 9, "status": 1}, "rules": []},
            {"action": {"do": 1, "status": 1}, "rules": [{"PK": "ok.example"}]},
        ],
    }
    empty_only_legacy: FolderData = {
        "group": {"group": "EmptyOnly", "action": {"do": 0, "status": 1}},
        "rule_groups": [
            {"action": {"do": 9, "status": 1}, "rules": []},
        ],
    }
    snapshot = build_snapshot(
        "prof",
        [mixed_legacy, empty_only_legacy],
        [("MixedLegacy", "old-1"), ("EmptyOnly", "old-2")],
    )

    created: list[tuple[str, RuleAction]] = []
    pushes: list[tuple[str, RuleAction, list[str]]] = []

    def fake_create(_ctx: SyncContext, name: str, action: RuleAction) -> str:
        created.append((name, action))
        return f"id-{name}"

    def fake_push(
        _ctx: SyncContext,
        name: str,
        _folder_id: str,
        action: RuleAction,
        hostnames: list[str],
    ) -> bool:
        pushes.append((name, action, list(hostnames)))
        return True

    monkeypatch.setattr(sync, "create_folder", fake_create)
    monkeypatch.setattr(sync, "push_rules", fake_push)

    ctx = SyncContext(profile_id="prof", client=MagicMock(), existing_rules=set())
    recovered, attempted = recover_missing_folders(
        ctx,
        snapshot,
        RecoveryCallbacks(
            process_folder=sync.process_single_folder,
            list_folders=lambda *_args: {},
        ),
    )

    assert (recovered, attempted) == (2, 2)
    assert created == [
        ("MixedLegacy", RuleAction(do=0, status=1)),
        ("EmptyOnly", RuleAction(do=0, status=1)),
    ]
    assert pushes == [
        ("MixedLegacy", RuleAction(do=1, status=1), ["ok.example"]),
    ]

    # Fresh plans must stay strict and still reject invalid action values.
    with pytest.raises(ValueError, match=r"Invalid action\.do"):
        describe_apply_intents([empty_only_legacy])


def test_recover_legacy_snapshot_drops_deduplicated_unused_group_and_fails_on_malformed_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drop unused dedup/invalid legacy batches; fail closed on non-dict rule entries."""
    dedup_legacy: FolderData = {
        "group": {"group": "DedupLegacy", "action": {"do": 0, "status": 1}},
        "rule_groups": [
            {
                "action": {"do": 9, "status": 1},
                "rules": [{"PK": "already.example"}, {"PK": "bad host!"}],
            },
        ],
    }
    malformed_rules_snap: dict[str, object] = {
        "group": {"group": "MalformedRules", "action": {"do": 0, "status": 1}},
        "rule_groups": [
            {
                "action": {"do": 0, "status": 1},
                "rules": ["example.org"],
            },
        ],
    }

    created: list[tuple[str, RuleAction]] = []
    pushes: list[tuple[str, RuleAction, list[str]]] = []

    def fake_create(_ctx: SyncContext, name: str, action: RuleAction) -> str:
        created.append((name, action))
        return f"id-{name}"

    def fake_push(
        _ctx: SyncContext,
        name: str,
        _folder_id: str,
        action: RuleAction,
        hostnames: list[str],
    ) -> bool:
        pushes.append((name, action, list(hostnames)))
        return True

    monkeypatch.setattr(sync, "create_folder", fake_create)
    monkeypatch.setattr(sync, "push_rules", fake_push)

    snap_dedup = build_snapshot("prof", [dedup_legacy], [("DedupLegacy", "old-1")])
    ctx_dedup = SyncContext(
        profile_id="prof",
        client=MagicMock(),
        existing_rules={"already.example"},
    )
    assert recover_missing_folders(
        ctx_dedup,
        snap_dedup,
        RecoveryCallbacks(
            process_folder=sync.process_single_folder,
            list_folders=lambda *_args: {},
        ),
    ) == (1, 1)
    assert created == [("DedupLegacy", RuleAction(do=0, status=1))]
    assert pushes == []

    # Non-dict rule entry must fail closed without creating an empty folder.
    created.clear()
    snap_malformed = build_snapshot(
        "prof",
        [malformed_rules_snap],  # type: ignore[list-item]
        [("MalformedRules", "old-2")],
    )
    ctx_malformed = SyncContext(
        profile_id="prof", client=MagicMock(), existing_rules=set()
    )
    assert recover_missing_folders(
        ctx_malformed,
        snap_malformed,
        RecoveryCallbacks(
            process_folder=sync.process_single_folder,
            list_folders=lambda *_args: {},
        ),
    ) == (0, 1)
    assert created == []
