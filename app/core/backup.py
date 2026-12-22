"""Encrypted backups of the file index, stored next to the files.

Without the index the objects in Drive cannot be put back together, so a lost server
would otherwise mean lost files.
"""

import gzip
import hashlib
import io
import json
import logging
import zlib
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import DateTime, Table, delete, insert, select

from app.backends.base import BackendError, StorageBackend, StoredObject
from app.core.crypto import DecryptionError, Decryptor, EncryptedStream
from app.core.models import Account, Base, File, SegmentLocation
from app.core.vault import Vault, VaultError

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "chunkvault-metadata-"
MAGIC = b"CVBACKUP1"
CONTEXT_SIZE = 32


def backup_metadata(vault: Vault, copies: int, keep: int) -> list[str]:
    """Store the index in up to `copies` accounts and return their names.

    Only the newest `keep` backups stay in each of those accounts.
    """
    data = _seal(_dump(vault), vault.require_key())
    healthy = [account for account in vault.refresh_accounts() if account.healthy]
    healthy.sort(key=lambda account: account.quota_used - account.quota_limit)
    name = f"{BACKUP_PREFIX}{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
    stored: list[str] = []
    for account in healthy:
        if len(stored) == copies:
            break
        backend = vault.backends[account.name]
        try:
            backend.put(name, io.BytesIO(data), len(data))
        except BackendError as error:
            logger.warning("backup to %s failed: %s", account.name, error)
            continue
        stored.append(account.name)
        _prune(account.name, backend, keep)
    if not stored:
        raise VaultError("the backup could not be stored in any account")
    return stored


def restore_metadata(vault: Vault, overwrite: bool = False) -> tuple[datetime, int]:
    """Replace the index with the newest readable backup.

    Returns when the backup was made and how many files it lists.
    """
    key = vault.require_key()
    if vault.list_files() and not overwrite:
        raise VaultError("the index already lists files; use --force to replace it")
    vault.refresh_accounts()

    backups: list[tuple[StoredObject, StorageBackend]] = []
    for account, backend in vault.backends.items():
        try:
            backups += [(item, backend) for item in _backups(backend)]
        except BackendError as error:
            logger.warning("cannot search %s: %s", account, error)
    if not backups:
        raise VaultError("no metadata backup found in the connected accounts")

    problems: list[Exception] = []
    for item, backend in sorted(backups, key=lambda backup: backup[0].name, reverse=True):
        try:
            dump = _open(b"".join(backend.get(item.id)), key)
        except (BackendError, DecryptionError, ValueError, OSError, EOFError, zlib.error) as error:
            logger.warning("backup %s is not usable: %s", item.name, error)
            problems.append(error)
            continue
        _load(vault, dump)
        return datetime.fromisoformat(dump["created"]), len(dump["tables"]["files"])
    if all(isinstance(problem, DecryptionError) for problem in problems):
        raise VaultError("the encryption key does not match the backups")
    raise VaultError("no backup could be read")


def latest_backup(vault: Vault) -> datetime | None:
    """When the newest backup in any reachable account was made."""
    names = []
    for account, backend in vault.backends.items():
        try:
            names += [item.name for item in _backups(backend)[:1]]
        except BackendError as error:
            logger.warning("cannot search %s: %s", account, error)
    if not names:
        return None
    stamp = max(names).removeprefix(BACKUP_PREFIX)
    return datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)


def index_fingerprint(vault: Vault) -> str | None:
    """Changes whenever the stored files do. None if there are no files."""
    with vault.sessions() as session:
        ids = [
            *session.scalars(select(File.id).order_by(File.id)),
            *session.scalars(
                select(SegmentLocation.drive_file_id).order_by(SegmentLocation.drive_file_id)
            ),
        ]
    return hashlib.sha256("\n".join(ids).encode()).hexdigest() if ids else None


def _backups(backend: StorageBackend) -> list[StoredObject]:
    """Newest first; the names contain the time and sort accordingly."""
    found = [item for item in backend.list_objects() if item.name.startswith(BACKUP_PREFIX)]
    return sorted(found, key=lambda item: item.name, reverse=True)


def _prune(account: str, backend: StorageBackend, keep: int) -> None:
    try:
        for old in _backups(backend)[keep:]:
            backend.delete(old.id)
    except BackendError as error:
        logger.warning("cannot remove old backups from %s: %s", account, error)


def _seal(data: bytes, key: bytes) -> bytes:
    context = uuid4().hex
    sealed = EncryptedStream(io.BytesIO(data), len(data), key, context).read()
    return MAGIC + context.encode() + sealed


def _open(data: bytes, key: bytes) -> dict[str, Any]:
    if not data.startswith(MAGIC):
        raise ValueError("unknown format")
    header = len(MAGIC) + CONTEXT_SIZE
    decryptor = Decryptor(key, data[len(MAGIC) : header].decode())
    # gzip has a checksum, so a backup that was cut short is rejected here.
    plain = gzip.decompress(decryptor.feed(data[header:]) + decryptor.finish())
    dump: dict[str, Any] = json.loads(plain)
    return dump


def _dump(vault: Vault) -> bytes:
    with vault.sessions() as session:
        tables = {
            table.name: [dict(row) for row in session.execute(select(table)).mappings()]
            for table in Base.metadata.sorted_tables
        }
    dump = {"created": datetime.now(UTC).isoformat(), "tables": tables}
    return gzip.compress(json.dumps(dump, default=datetime.isoformat).encode())


def _load(vault: Vault, dump: dict[str, Any]) -> None:
    tables: dict[str, list[dict[str, Any]]] = dump["tables"]
    with vault.sessions.begin() as session:
        current = {account.name: account for account in session.scalars(select(Account))}
        names = _match_accounts(tables["accounts"], current)
        accounts = [
            {**row, "name": names[row["name"]], "healthy": False}
            for row in tables["accounts"]
            if names[row["name"]] not in current
        ]
        locations = [
            {**row, "account_name": names[row["account_name"]]}
            for row in tables["segment_locations"]
        ]
        rows = {**tables, "accounts": accounts, "segment_locations": locations}

        session.execute(delete(File))  # segments and locations go with it
        for table in Base.metadata.sorted_tables:
            if rows.get(table.name):
                session.execute(insert(table), [_parse(table, row) for row in rows[table.name]])


def _match_accounts(backed_up: list[dict[str, Any]], current: dict[str, Account]) -> dict[str, str]:
    """Map account names in the backup to the names used now.

    Google accounts are recognised by email, as they may be connected under new names.
    """
    by_email = {account.email: name for name, account in current.items() if account.email}
    names = {}
    for row in backed_up:
        name, email = row["name"], row["email"]
        clash = current.get(name)
        if email in by_email:
            name = by_email[email]
        elif clash and clash.email and email:
            raise VaultError(
                f"the backup uses the name {name} for {email}, but {clash.email} is connected "
                f"as {name}. Connect {email} under any other name and try again."
            )
        names[row["name"]] = name
    return names


def _parse(table: Table, row: dict[str, Any]) -> dict[str, Any]:
    dates = {column.name for column in table.columns if isinstance(column.type, DateTime)}
    return {
        key: datetime.fromisoformat(value) if key in dates and value else value
        for key, value in row.items()
    }
