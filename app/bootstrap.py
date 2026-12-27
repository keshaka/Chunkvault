"""Builds the application's parts from its settings."""

from collections.abc import Mapping

from google.oauth2.credentials import Credentials
from sqlalchemy import Engine

from app.backends.accounts import ConnectedAccounts
from app.backends.base import StorageBackend
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import TokenStore
from app.config import Settings
from app.core.cache import DiskCache
from app.core.vault import Vault, VaultError


def load_backends(settings: Settings) -> Mapping[str, StorageBackend]:
    """Every Google account with a saved token."""
    tokens = TokenStore(settings.token_dir)
    return ConnectedAccounts(
        tokens, lambda name: GoogleDriveBackend(name, tokens, settings.drive_folder)
    )


def connect_account(settings: Settings, vault: Vault, name: str, credentials: Credentials) -> str:
    """Save a finished sign-in under this account name and return its email address."""
    tokens = TokenStore(settings.token_dir)
    email = GoogleDriveBackend(name, tokens, settings.drive_folder, credentials=credentials).email()
    # Two names for one account would put "separate" replicas in the same place.
    duplicate = next((n for n in tokens.names() if n != name and tokens.email(n) == email), None)
    if duplicate:
        raise VaultError(f"{email} is already connected as {duplicate}")
    vault.register_account(name, email, str(tokens.path(name)))
    tokens.save(name, credentials.with_account(email))  # type: ignore[no-untyped-call]
    return email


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
