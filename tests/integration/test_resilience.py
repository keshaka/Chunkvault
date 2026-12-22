"""Failure injection: accounts break in different ways and no data may be lost."""

import io
import os
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from app.backends.base import BackendUnavailableError, QuotaExceededError
from app.core.backup import BACKUP_PREFIX, backup_metadata, restore_metadata
from app.core.database import connect
from app.core.models import File
from app.core.repair import delete_orphans, find_orphans, repair
from app.core.vault import UnreadableFileError, Vault, VaultError
from tests.conftest import Accounts, downloaded
from tests.fakes.fake_drive import FakeDriveBackend

DAY = timedelta(days=1)


def held_by(vault: Vault, name: str) -> list[set[str]]:
    return [{loc.account_name for loc in seg.locations} for seg in vault.find(name).segments]


@pytest.fixture
def accounts(tmp_path: Path) -> Accounts:
    limits = {"a": 400_000, "b": 500_000, "c": 600_000, "d": 900_000}
    return {name: FakeDriveBackend(tmp_path / name, limit) for name, limit in limits.items()}


@pytest.mark.parametrize("broken", ["a", "b", "c", "d"])
def test_outage_then_repair(vault: Vault, accounts: Accounts, broken: str) -> None:
    contents = {
        "whole": os.urandom(100_000),
        "secret": os.urandom(150_000),
        "striped": os.urandom(130_000),
        "empty": b"",
    }
    for name, data in contents.items():
        vault.upload(
            io.BytesIO(data),
            name,
            replicas=2,
            encrypt=name == "secret",
            strategy="striped" if name == "striped" else "best_fit",
        )

    accounts[broken].available = False
    for name, data in contents.items():
        assert downloaded(vault, name) == data

    report = repair(vault)
    assert (report.incomplete, report.unreadable) == ([], [])
    assert vault.status().files_needing_repair == 0
    for name, data in contents.items():
        assert all(len(held) == 2 and broken not in held for held in held_by(vault, name))
        assert downloaded(vault, name) == data
    assert repair(vault).copies_created == 0

    # Copies left behind in the broken account become orphans once it is back.
    accounts[broken].available = True
    left_behind = find_orphans(vault, timedelta(0))
    assert {orphan.account for orphan in left_behind} <= {broken}
    assert delete_orphans(vault, left_behind) == report.copies_created
    for name, data in contents.items():
        assert downloaded(vault, name) == data


def test_repair_replaces_deleted_and_corrupt_copies(vault: Vault, accounts: Accounts) -> None:
    data = os.urandom(100_000)
    file = vault.upload(io.BytesIO(data), "f", replicas=3)
    deleted, _, corrupt = file.segments[0].locations
    accounts[deleted.account_name].delete(deleted.drive_file_id)
    accounts[corrupt.account_name].corrupt(corrupt.drive_file_id)

    assert repair(vault).copies_created == 1  # corruption is only seen when verifying
    assert repair(vault, verify=True).copies_created == 1
    assert repair(vault, verify=True).copies_created == 0
    assert corrupt.drive_file_id not in accounts[corrupt.account_name].object_ids()
    assert sum(len(account.object_ids()) for account in accounts.values()) == 3
    assert downloaded(vault, "f") == data


def test_repair_reuses_an_account_whose_copy_is_corrupt(
    engine: Engine, vault: Vault, accounts: Accounts
) -> None:
    vault = Vault(engine, {name: accounts[name] for name in ("a", "b")}, 0)
    data = os.urandom(1000)
    file = vault.upload(io.BytesIO(data), "f", replicas=2)
    location = file.segments[0].locations[0]
    accounts[location.account_name].corrupt(location.drive_file_id)
    assert repair(vault, verify=True).copies_created == 1
    assert held_by(vault, "f") == [{"a", "b"}]
    assert repair(vault, verify=True).copies_created == 0


def test_repair_ignores_a_corrupt_source(vault: Vault, accounts: Accounts) -> None:
    data = os.urandom(1000)
    file = vault.upload(io.BytesIO(data), "f", replicas=2, desired_replicas=3)
    first = file.segments[0].locations[0]
    accounts[first.account_name].corrupt(first.drive_file_id)
    assert repair(vault).copies_created == 2
    assert repair(vault, verify=True).copies_created == 0


def test_repair_adds_copies_declined_at_upload(vault: Vault) -> None:
    vault.upload(io.BytesIO(b"x"), "f", replicas=1, desired_replicas=2)
    assert vault.status().files_needing_repair == 1
    assert repair(vault).copies_created == 1
    assert vault.find("f").copies == 2


def test_repair_reports_what_it_cannot_fix(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(bytes(1000)), "short", replicas=4)
    lost = vault.upload(io.BytesIO(bytes(1000)), "lost", replicas=1)
    location = lost.segments[0].locations[0]
    accounts[location.account_name].corrupt(location.drive_file_id)
    accounts["d"].available = False
    report = repair(vault, verify=True)
    assert report.incomplete == ["short"]
    assert report.unreadable == ["lost"]
    assert held_by(vault, "short") == [{"a", "b", "c", "d"}]  # "d" may come back
    assert len(held_by(vault, "lost")[0]) == 1


def test_repair_tries_another_target_when_one_fails(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(bytes(1000)), "f", replicas=1, desired_replicas=2)
    accounts["b"].fail_puts_with(QuotaExceededError("full"))
    assert repair(vault).copies_created == 1
    assert held_by(vault, "f") == [{"a", "c"}]


def test_moving_data_off_an_account(vault: Vault) -> None:
    data = os.urandom(1000)
    vault.upload(io.BytesIO(data), "f", replicas=1)
    assert held_by(vault, "f") == [{"a"}]
    assert repair(vault, without="a").copies_created == 1
    assert held_by(vault, "f") == [{"b"}]
    assert vault.files_lost_without("a") == []
    assert downloaded(vault, "f") == data


def test_orphans_respect_age_and_backups(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(b"keep"), "f", replicas=1)
    backup_metadata(vault, copies=4, keep=5)
    old = accounts["a"].put("old", io.BytesIO(b"1"), 1)
    accounts["a"].put("new", io.BytesIO(b"2"), 1)
    accounts["a"].age(old, 2 * DAY)
    orphans = find_orphans(vault, DAY)
    assert [orphan.object.name for orphan in orphans] == ["old"]
    assert delete_orphans(vault, orphans) == 1
    assert old not in accounts["a"].object_ids()
    assert downloaded(vault, "f") == b"keep"


def test_orphan_cleanup_refuses_when_the_index_was_lost(vault: Vault, accounts: Accounts) -> None:
    accounts["a"].put("object", io.BytesIO(b"1"), 1)
    with pytest.raises(VaultError, match="restore-metadata"):
        find_orphans(vault, timedelta(0))


def fresh_vault(tmp_path: Path, accounts: Accounts, key: bytes | None = bytes(32)) -> Vault:
    return Vault(connect(f"sqlite:///{tmp_path.as_posix()}/fresh.db"), accounts, 0, key=key)


def describe(files: list[File]) -> list[tuple[object, ...]]:
    return [
        (f.id, f.name, f.size, f.sha256, f.encrypted, f.created_at.replace(tzinfo=None), f.copies)
        for f in files
    ]


def test_backup_and_restore_on_a_new_machine(
    vault: Vault, accounts: Accounts, tmp_path: Path
) -> None:
    secret, split = os.urandom(5000), os.urandom(1_000_000)
    vault.upload(io.BytesIO(secret), "secret", replicas=2, encrypt=True)
    vault.upload(io.BytesIO(split), "split", replicas=1)
    assert len(backup_metadata(vault, copies=2, keep=3)) == 2

    restored = fresh_vault(tmp_path, accounts)
    _, count = restore_metadata(restored)
    assert count == 2
    assert describe(restored.list_files()) == describe(vault.list_files())
    assert downloaded(restored, "secret") == secret
    assert downloaded(restored, "split") == split
    with pytest.raises(VaultError, match="--force"):
        restore_metadata(restored)
    restore_metadata(restored, overwrite=True)
    assert len(restored.list_files()) == 2


def test_restore_recognises_renamed_accounts(
    vault: Vault, accounts: Accounts, tmp_path: Path
) -> None:
    for name in accounts:
        vault.register_account(name, f"{name}@example.com", "")
    vault.upload(io.BytesIO(b"data"), "f", replicas=2)
    backup_metadata(vault, copies=1, keep=1)

    swapped = dict(zip(accounts, reversed(accounts.values()), strict=True))
    restored = fresh_vault(tmp_path, swapped)
    for name, email in zip(swapped, reversed(accounts), strict=True):
        restored.register_account(name, f"{email}@example.com", "")
    restore_metadata(restored)
    assert held_by(restored, "f") == [{"c", "d"}]
    assert downloaded(restored, "f") == b"data"


def test_restore_refuses_a_name_used_by_another_account(
    vault: Vault, accounts: Accounts, tmp_path: Path
) -> None:
    vault.register_account("a", "a@example.com", "")
    backup_metadata(vault, copies=1, keep=1)
    restored = fresh_vault(tmp_path, accounts)
    restored.register_account("a", "other@example.com", "")
    with pytest.raises(VaultError, match="under any other name"):
        restore_metadata(restored)


def test_old_backups_are_pruned_and_damaged_ones_skipped(
    vault: Vault, accounts: Accounts, tmp_path: Path
) -> None:
    only = Vault(vault.sessions.kw["bind"], {"a": accounts["a"]}, 0, key=bytes(32))
    for number in range(4):
        only.upload(io.BytesIO(b"x"), f"f{number}", replicas=1)
        backup_metadata(only, copies=1, keep=2)
    backups = [o for o in accounts["a"].list_objects() if o.name.startswith(BACKUP_PREFIX)]
    assert len(backups) == 2
    accounts["a"].corrupt(max(backups, key=lambda item: item.name).id)
    _, count = restore_metadata(fresh_vault(tmp_path, {"a": accounts["a"]}))
    assert count == 3


def test_restore_needs_the_right_key(vault: Vault, accounts: Accounts, tmp_path: Path) -> None:
    with pytest.raises(VaultError, match="no metadata backup"):
        restore_metadata(vault)
    backup_metadata(vault, copies=1, keep=1)
    with pytest.raises(VaultError, match="key does not match"):
        restore_metadata(fresh_vault(tmp_path, accounts, key=bytes([1]) * 32))
    with pytest.raises(VaultError, match="generate-key"):
        restore_metadata(fresh_vault(tmp_path, accounts, key=None))


def test_encrypted_files_need_the_right_key(engine: Engine, vault: Vault) -> None:
    vault.upload(io.BytesIO(os.urandom(200_000)), "secret.txt", replicas=1, encrypt=True)
    stored = [item.name for backend in vault.backends.values() for item in backend.list_objects()]
    assert all("secret" not in name for name in stored)
    other = Vault(engine, vault.backends, 0, key=bytes([1]) * 32)
    with pytest.raises(UnreadableFileError, match="different key"):
        downloaded(other, "secret.txt")
    with pytest.raises(VaultError, match="generate-key"):
        Vault(engine, vault.backends, 0).upload(io.BytesIO(b"x"), "f", 1, encrypt=True)


def test_backup_fails_clearly_without_accounts(vault: Vault, accounts: Accounts) -> None:
    for account in accounts.values():
        account.fail_puts_with(BackendUnavailableError("down"))
    with pytest.raises(VaultError, match="any account"):
        backup_metadata(vault, copies=2, keep=1)
