import io
import os
import random
from pathlib import Path

import pytest
from sqlalchemy import Engine

from app.backends.base import BackendUnavailableError
from app.core import reader
from app.core.cache import DiskCache
from app.core.crypto import BLOCK_SIZE
from app.core.vault import UnreadableFileError, Vault
from tests.conftest import Accounts


@pytest.fixture(params=["whole", "streamed"])
def mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run a test for small segments, and for ones too large to fetch in one go."""
    if request.param == "streamed":
        monkeypatch.setattr(reader, "WHOLE_FETCH_LIMIT", 0)
    return str(request.param)


def read(vault: Vault, start: int = 0, stop: int | None = None) -> bytes:
    return b"".join(vault.read(vault.find("f"), start, stop))


@pytest.mark.usefixtures("mode")
@pytest.mark.parametrize("encrypt", [False, True])
@pytest.mark.parametrize("strategy", ["best_fit", "striped"])
def test_any_range_of_split_files(vault: Vault, encrypt: bool, strategy: str) -> None:
    data = os.urandom(450_000)
    vault.upload(io.BytesIO(data), "f", 1, encrypt=encrypt, strategy=strategy)  # type: ignore[arg-type]
    assert len(vault.find("f").segments) > 1
    assert read(vault) == data
    edges = [0, 1, BLOCK_SIZE - 1, BLOCK_SIZE, BLOCK_SIZE + 1, 50_000, 300_000, 449_999]
    ranges = [(a, b) for a in edges for b in [*edges, 450_000] if a < b]
    rng = random.Random(1)
    for _ in range(30):
        start, stop = sorted(rng.sample(range(450_001), 2))
        ranges.append((start, stop))
    for start, stop in ranges:
        assert read(vault, start, stop) == data[start:stop], (start, stop)


@pytest.mark.usefixtures("mode")
def test_empty_file(vault: Vault) -> None:
    vault.upload(io.BytesIO(), "f", 1, encrypt=True)
    assert read(vault) == b""


@pytest.mark.usefixtures("mode")
@pytest.mark.parametrize("encrypt", [False, True])
def test_outage_in_the_middle_of_a_read(vault: Vault, accounts: Accounts, encrypt: bool) -> None:
    data = os.urandom(280_000)
    accounts["small"].limit = accounts["medium"].limit = 300_000
    file = vault.upload(io.BytesIO(data), "f", 2, encrypt=encrypt)
    first = accounts[file.segments[0].locations[0].account_name]
    blocks = vault.read(file)
    received = next(blocks)
    first.available = False
    assert received + b"".join(blocks) == data


@pytest.mark.usefixtures("mode")
def test_corrupt_encrypted_copy_is_replaced_unnoticed(vault: Vault, accounts: Accounts) -> None:
    data = os.urandom(90_000)
    file = vault.upload(io.BytesIO(data), "f", 2, encrypt=True)
    location = file.segments[0].locations[0]
    accounts[location.account_name].corrupt(location.drive_file_id)
    assert read(vault, 10, 80_000) == data[10:80_000]


def test_corrupt_plain_copy(vault: Vault, accounts: Accounts, mode: str) -> None:
    data = os.urandom(90_000)
    file = vault.upload(io.BytesIO(data), "f", 2)
    location = file.segments[0].locations[0]
    accounts[location.account_name].corrupt(location.drive_file_id)
    if mode == "streamed":
        # Data already sent cannot be taken back, but the read must not look complete.
        received = bytearray()
        with pytest.raises(UnreadableFileError):
            for block in vault.read(file):
                received += block
        assert len(received) < len(data)
    assert read(vault) == data  # the bad copy is avoided from now on


@pytest.mark.usefixtures("mode")
def test_no_copy_left(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(b"x" * 1000), "f", 2)
    for account in accounts.values():
        account.available = False
    with pytest.raises(UnreadableFileError, match="part 1 of 1"):
        read(vault)


@pytest.fixture
def cached(engine: Engine, accounts: Accounts, tmp_path: Path) -> Vault:
    cache = DiskCache(tmp_path / "cache", 250_000)
    return Vault(engine, accounts, 0, key=bytes(32), cache=cache)


def test_cache_serves_repeated_reads(cached: Vault, accounts: Accounts, tmp_path: Path) -> None:
    data = os.urandom(90_000)
    file = cached.upload(io.BytesIO(data), "f", 1, encrypt=True)
    assert read(cached) == data
    (item,) = (tmp_path / "cache").iterdir()
    assert data[:100] not in item.read_bytes()  # still encrypted on disk
    for account in accounts.values():
        account.available = False
    assert read(cached, 5, 70_000) == data[5:70_000]

    cached.delete(file)
    assert list((tmp_path / "cache").iterdir()) == []


def test_cache_evicts_the_least_recently_used(tmp_path: Path) -> None:
    def add(cache: DiskCache, key: str) -> None:
        cache.store(key, io.BytesIO(bytes(100)), 100)

    def has(cache: DiskCache, key: str) -> bool:
        file = cache.open(key, 100)
        if file:
            file.close()
        return file is not None

    cache = DiskCache(tmp_path / "c", 250)
    add(cache, "a")
    add(cache, "b")
    assert has(cache, "a")
    add(cache, "c")
    assert [has(cache, key) for key in "abc"] == [True, False, True]
    cache.store("huge", io.BytesIO(bytes(300)), 300)
    assert has(cache, "a")

    (tmp_path / "c" / "x.tmp").write_bytes(b"leftover")
    reopened = DiskCache(tmp_path / "c", 250)
    assert [has(reopened, key) for key in "abc"] == [True, False, True]
    assert not (tmp_path / "c" / "x.tmp").exists()
    (tmp_path / "c" / "a.bin").write_bytes(b"cut")
    assert not has(reopened, "a")
    assert DiskCache(tmp_path / "c", 0).open("c", 100) is None


def test_failing_account_does_not_break_the_reader(vault: Vault, accounts: Accounts) -> None:
    vault.upload(io.BytesIO(b"abc"), "f", 2)
    accounts["small"].fail_next(BackendUnavailableError("down"))
    assert read(vault) == b"abc"
