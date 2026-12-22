"""Builds the application's parts from its settings."""

from collections.abc import Mapping

from sqlalchemy import Engine

from app.backends.accounts import ConnectedAccounts
from app.backends.base import StorageBackend
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import TokenStore
from app.config import Settings
from app.core.cache import DiskCache
from app.core.vault import Vault


def load_backends(settings: Settings) -> Mapping[str, StorageBackend]:
    """Every Google account with a saved token."""
    tokens = TokenStore(settings.token_dir)
    return ConnectedAccounts(
        tokens, lambda name: GoogleDriveBackend(name, tokens, settings.drive_folder)
    )


def build_vault(
    settings: Settings,
    engine: Engine,
    backends: Mapping[str, StorageBackend],
    cache: DiskCache | None = None,
) -> Vault:
    return Vault(
        engine,
        backends,
        settings.safety_margin,
        chunk_size=settings.chunk_size,
        key=settings.key(),
        cache=cache,
    )
