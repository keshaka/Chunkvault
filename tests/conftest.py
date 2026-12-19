import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from app.core.database import connect
from app.core.vault import Vault
from tests.fakes.fake_drive import FakeDriveBackend

Accounts = dict[str, FakeDriveBackend]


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
    return Vault(engine, accounts, safety_margin=0)


def downloaded(vault: Vault, reference: str) -> bytes:
    buffer = io.BytesIO()
    vault.download(vault.find(reference), buffer)
    return buffer.getvalue()
