from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import connect
from app.core.models import Base, SegmentLocation


def test_migrations_match_the_models(engine: Engine) -> None:
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_connect_creates_folders_and_can_run_again(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path.as_posix()}/new/folder/x.db"
    connect(url).dispose()
    connect(url).dispose()


def test_foreign_keys_are_enforced(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(SegmentLocation(segment_id="no", account_name="no", drive_file_id="no"))
        with pytest.raises(IntegrityError):
            session.commit()
