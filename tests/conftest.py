import io
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, make_url, text

from app.core.database import connect
from app.core.vault import Vault
from tests.fakes.fake_drive import FakeDriveBackend

Accounts = dict[str, FakeDriveBackend]

# Set this to a PostgreSQL server to run the database tests there instead of on SQLite.
POSTGRES = os.environ.get("CHUNKVAULT_TEST_POSTGRES")


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own .env, config, tokens and database out of the tests."""
    for name in list(os.environ):
        if name.startswith("CHUNKVAULT_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def database_url(tmp_path: Path) -> Iterator[str]:
    """An empty database."""
    if not POSTGRES:
        yield f"sqlite:///{tmp_path.as_posix()}/test.db"
        return
    name = f"test_{uuid.uuid4().hex}"
    server = create_engine(POSTGRES, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
        yield make_url(POSTGRES).set(database=name).render_as_string(hide_password=False)
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    server.dispose()


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = connect(database_url)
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
