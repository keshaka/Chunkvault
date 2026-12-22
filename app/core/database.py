"""Database connection and schema migrations."""

from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event, make_url, text

MIGRATIONS = Path(__file__).parent.parent / "migrations"
MIGRATION_LOCK = 7_233_401  # any number that identifies the lock


def connect(url: str) -> Engine:
    """Open the database, creating or upgrading its schema if needed."""
    parsed = make_url(url)
    is_sqlite = parsed.get_backend_name() == "sqlite"
    if is_sqlite and parsed.database and parsed.database != ":memory:":
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url, pool_pre_ping=not is_sqlite)  # survives a database restart
    if is_sqlite:
        event.listen(engine, "connect", _enable_foreign_keys)
    with engine.begin() as connection:
        if parsed.get_backend_name() == "postgresql":
            # The server and a CLI command may start at the same time.
            connection.execute(text(f"SELECT pg_advisory_xact_lock({MIGRATION_LOCK})"))
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    return engine


def _enable_foreign_keys(connection: Any, _record: object) -> None:
    connection.execute("PRAGMA foreign_keys=ON")
