import io
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from PIL import Image
from sqlalchemy import create_engine, event, text

from app.core.backup import backup_metadata, restore_metadata
from app.core.database import MIGRATIONS, _enable_foreign_keys, connect
from app.core.repair import find_orphans, repair
from app.core.thumbnails import add_missing_thumbnail, add_thumbnail, render
from app.core.vault import Vault
from tests.conftest import Accounts


def picture(width: int = 800, height: int = 400, kind: str = "JPEG", **options: Any) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(output, kind, **options)
    return output.getvalue()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "file"


def test_image_is_shrunk_to_webp(path: Path) -> None:
    path.write_bytes(picture())
    preview = render(path, "image/jpeg")
    assert preview
    assert (preview.width, preview.height) == (300, 150)
    assert Image.open(io.BytesIO(preview.data)).format == "WEBP"


def test_rotated_photo_is_shown_upright_without_its_metadata(path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # turned by 90 degrees
    exif[0x010F] = "Camera"
    path.write_bytes(picture(exif=exif))
    preview = render(path, "image/jpeg")
    assert preview
    assert (preview.width, preview.height) == (150, 300)
    assert b"Camera" not in preview.data


@pytest.mark.parametrize("mode", ["P", "LA", "RGBA", "CMYK", "I;16", "1"])
def test_unusual_colour_modes(path: Path, mode: str) -> None:
    Image.new(mode, (10, 10)).save(path, "TIFF")
    assert render(path, "image/tiff")


def test_files_without_a_preview(path: Path) -> None:
    path.write_bytes(b"not a picture")
    assert render(path, "image/png") is None
    assert render(path, "text/plain") is None


def test_video_frame(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> SimpleNamespace:
        commands.append(command)
        # A video shorter than a second has no frame at 1s.
        return SimpleNamespace(stdout=picture(kind="PNG") if len(commands) > 1 else b"")

    monkeypatch.setattr(shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(subprocess, "run", run)
    preview = render(path, "video/mp4")
    assert preview
    assert preview.width == 300
    assert len(commands) == 2
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert render(path, "video/mp4") is None


@pytest.mark.parametrize("encrypt", [False, True])
def test_thumbnail_is_replicated_repaired_backed_up_and_deleted(
    vault: Vault, accounts: Accounts, path: Path, tmp_path: Path, encrypt: bool
) -> None:
    path.write_bytes(picture())
    with path.open("rb") as source:
        uploaded = vault.upload(source, "photo.jpg", 2, encrypt=encrypt)
    assert add_thumbnail(vault, uploaded, path)
    file = vault.get(uploaded.id)
    assert file.thumbnail
    assert len(file.thumbnail.segment.locations) == 2
    assert len(file.segments) == 1
    data = b"".join(vault.read_thumbnail(file))
    assert Image.open(io.BytesIO(data)).size == (300, 150)
    assert find_orphans(vault, timedelta(0)) == []

    backup_metadata(vault, copies=1, keep=1)
    restored = Vault(connect(f"sqlite:///{tmp_path.as_posix()}/new.db"), accounts, 0, key=bytes(32))
    restore_metadata(restored)
    assert b"".join(restored.read_thumbnail(restored.get(file.id))) == data

    accounts["small"].available = False
    assert repair(vault).copies_created == 2  # the photo and its thumbnail
    assert b"".join(vault.read_thumbnail(vault.get(file.id))) == data
    accounts["small"].available = True

    vault.delete(vault.get(file.id))
    names = [item.name for backend in accounts.values() for item in backend.list_objects()]
    left = [name for name in names if not name.startswith("chunkvault-metadata")]
    assert len(left) == 2  # the copies "small" held during its outage


def test_missing_thumbnail_is_made_from_the_stored_file(vault: Vault) -> None:
    file = vault.upload(io.BytesIO(picture()), "photo.jpg", 1)
    assert add_missing_thumbnail(vault, file)
    assert vault.get(file.id).thumbnail
    assert not add_missing_thumbnail(vault, vault.upload(io.BytesIO(b"x"), "a.txt", 1))


def test_thumbnail_problems_do_not_escape(vault: Vault, accounts: Accounts, path: Path) -> None:
    path.write_bytes(picture())
    file = vault.upload(io.BytesIO(picture()), "photo.jpg", 1)
    for account in accounts.values():
        account.available = False
    assert not add_thumbnail(vault, file, path)


def test_upgrade_keeps_existing_files(tmp_path: Path) -> None:
    """Databases from before thumbnails existed must survive the migration."""
    url = f"sqlite:///{tmp_path.as_posix()}/old.db"
    engine = create_engine(url)
    event.listen(engine, "connect", _enable_foreign_keys)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0001")
        for statement in (
            "INSERT INTO accounts VALUES ('a', NULL, NULL, 1, NULL, 0, 0)",
            "INSERT INTO files VALUES "
            "('f', 'n', 1, 't', 'h', 0, '2026-01-01 00:00:00.000000', 'best_fit', 1)",
            "INSERT INTO segments VALUES ('s', 'f', 0, 0, 1, 'h')",
            "INSERT INTO segment_locations VALUES ('s', 'a', 'd')",
        ):
            connection.execute(text(statement))
    engine.dispose()

    vault = Vault(connect(url), {}, 0)
    (file,) = vault.list_files()
    assert file.copies == 1
    assert file.thumbnail is None
