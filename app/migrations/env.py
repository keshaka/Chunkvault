"""Alembic entry point. The app passes its connection; the alembic CLI uses Settings."""

from alembic import context
from sqlalchemy import Connection, create_engine

from app.config import Settings
from app.core.models import Base


def run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


existing = context.config.attributes.get("connection")
if existing is not None:
    run(existing)
else:
    with create_engine(Settings().database_url).begin() as new_connection:
        run(new_connection)
