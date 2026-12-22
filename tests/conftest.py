import io
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from app.core.database import connect
from app.core.vault import Vault
from tests.fakes.fake_drive import FakeDriveBackend

Accounts = dict[str, FakeDriveBackend]


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own .env, config, tokens and database out of the tests."""
    for name in list(os.environ):
        if name.startswith("CHUNKVAULT_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = connect(f"sqlite:///{tmp_path.as_posix()}/test.db")
    yield engine
    engine.dispose()


@pytest.fixture
def accounts(tmp_path: Path) -> Accounts:
    """Three accounts with 100, 200 and 300 KB."""
    limits = {"small": 100_000, "medium": 200_000, "large": 300_000}
    return {name: FakeDriveBackend(tmp_path / name, limit) for name, limit in limits.items()}


@pytest.fixture
def vault(engine: Engine, accounts: Accounts) -> Vault:
    return Vault(engine, accounts, safety_margin=0, chunk_size=50_000, key=bytes(32))


def downloaded(vault: Vault, reference: str) -> bytes:
    buffer = io.BytesIO()
    vault.download(vault.find(reference), buffer)
    return buffer.getvalue()
