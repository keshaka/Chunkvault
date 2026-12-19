import hashlib
import io
import os

import pytest
from sqlalchemy import Engine

from app.backends.base import QuotaExceededError, RateLimitError
from app.core.placement import InsufficientSpaceError
from app.core.vault import (
    AmbiguousFileError,
    FileNotInVaultError,
    UnreadableFileError,
    Vault,
)
from tests.conftest import Accounts, downloaded


def test_whole_file_round_trip(vault: Vault, accounts: Accounts) -> None:
    data = os.urandom(90_000)
    file = vault.upload(io.BytesIO(data), "photo.jpg", replicas=2)
    assert file.mime_type == "image/jpeg"
    assert file.sha256 == hashlib.sha256(data).hexdigest()
    assert len(file.segments) == 1
    assert {loc.account_name for loc in file.segments[0].locations} == {"small", "medium"}
    assert downloaded(vault, "photo.jpg") == data


def test_split_file_round_trip(vault: Vault) -> None:
    data = os.urandom(550_000)
    file = vault.upload(io.BytesIO(data), "big.bin", replicas=1)
    assert [segment.size for segment in file.segments] == [300_000, 200_000, 50_000]
    assert file.sha256 == hashlib.sha256(data).hexdigest()
    assert downloaded(vault, "big.bin") == data


def test_empty_file_round_trip(vault: Vault) -> None:
    vault.upload(io.BytesIO(), "empty", replicas=2)
    assert downloaded(vault, "empty") == b""


def test_uploads_are_streamed_in_blocks(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(bytes(280_000)), "f", replicas=1)
    assert 0 < accounts["large"].largest_read <= 64 * 1024


def test_rejected_upload_stores_nothing(vault: Vault, accounts: Accounts) -> None:
    with pytest.raises(InsufficientSpaceError):
        vault.upload(io.BytesIO(bytes(400_000)), "f", replicas=2)
    assert vault.list_files() == []
    assert all(account.object_ids() == [] for account in accounts.values())


def test_records_wanted_copies_when_fewer_are_stored(vault: Vault) -> None:
    vault.upload(io.BytesIO(bytes(400_000)), "f", replicas=1, desired_replicas=2)
    file = vault.find("f")
    assert (file.copies, file.replication_factor) == (1, 2)


@pytest.mark.parametrize("error", [QuotaExceededError("full"), RateLimitError("slow down")])
def test_failed_account_is_replaced_and_cleaned_up(
    vault: Vault, accounts: Accounts, error: Exception
) -> None:
    assert isinstance(error, QuotaExceededError | RateLimitError)
    accounts["medium"].fail_next(error)  # second replica; "small" is already written
    file = vault.upload(io.BytesIO(bytes(90_000)), "f", replicas=2)
    assert {loc.account_name for loc in file.segments[0].locations} == {"small", "large"}
    assert [len(accounts[n].object_ids()) for n in ("small", "medium", "large")] == [1, 0, 1]


def test_unhealthy_account_is_skipped_on_upload(vault: Vault, accounts: Accounts) -> None:
    accounts["small"].available = False
    file = vault.upload(io.BytesIO(b"hi"), "f", replicas=1)
    assert file.segments[0].locations[0].account_name == "medium"


def test_download_falls_back_to_replica(vault: Vault, accounts: Accounts) -> None:
    data = os.urandom(90_000)
    file = vault.upload(io.BytesIO(data), "f", replicas=3)
    first, second, _ = file.segments[0].locations
    accounts[first.account_name].available = False
    accounts[second.account_name].corrupt(second.drive_file_id)
    assert downloaded(vault, "f") == data


def test_download_fails_when_every_copy_is_corrupt(vault: Vault, accounts: Accounts) -> None:
    file = vault.upload(io.BytesIO(b"hello"), "f", replicas=2)
    for location in file.segments[0].locations:
        accounts[location.account_name].corrupt(location.drive_file_id)
    with pytest.raises(UnreadableFileError):
        downloaded(vault, "f")


def test_delete(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(bytes(90_000)), "f", replicas=2)
    assert vault.delete(vault.find("f")) == []
    assert vault.list_files() == []
    assert all(account.object_ids() == [] for account in accounts.values())


def test_delete_reports_unreachable_copies(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(b"x"), "f", replicas=2)
    accounts["small"].available = False
    assert vault.delete(vault.find("f")) == ["small"]
    assert vault.list_files() == []


def test_find(vault: Vault) -> None:
    first = vault.upload(io.BytesIO(b"1"), "same", replicas=1)
    vault.upload(io.BytesIO(b"2"), "same", replicas=1)
    assert vault.find(first.id).id == first.id
    assert vault.find(first.id[:12]).id == first.id
    with pytest.raises(AmbiguousFileError):
        vault.find("same")
    for missing in ("nope", "", "%"):
        with pytest.raises(FileNotInVaultError):
            vault.find(missing)


def test_status(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(bytes(1000)), "whole", replicas=1)
    vault.upload(io.BytesIO(bytes(400_000)), "split", replicas=1)
    accounts["large"].available = False
    status = vault.status()
    assert (status.whole_files, status.split_files) == (1, 1)
    assert {a.name: a.healthy for a in status.accounts} == {
        "small": True,
        "medium": True,
        "large": False,
    }


def test_disconnected_account_is_unhealthy(engine: Engine, vault: Vault) -> None:
    vault.refresh_accounts()
    assert not any(a.healthy for a in Vault(engine, {}, 0).refresh_accounts())


def test_reports_progress(vault: Vault) -> None:
    uploaded: list[tuple[int, int]] = []
    received: list[tuple[int, int]] = []
    file = vault.upload(
        io.BytesIO(bytes(90_000)), "f", 2, progress=lambda *args: uploaded.append(args)
    )
    vault.download(file, io.BytesIO(), progress=lambda *args: received.append(args))
    assert uploaded == sorted(uploaded)
    assert uploaded[-1] == (180_000, 180_000)
    assert received[-1] == (90_000, 90_000)
