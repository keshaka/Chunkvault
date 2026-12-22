"""Work the server does in the background."""

import logging
import threading
from datetime import UTC, datetime, timedelta

from app.api.schemas import RepairStatus, TransferProgress
from app.backends.accounts import ConnectedAccounts
from app.config import Settings
from app.core.backup import backup_metadata, index_fingerprint, latest_backup
from app.core.repair import repair
from app.core.vault import Vault, VaultError

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 60
BACKUP_RETRY = timedelta(minutes=10)


class UploadProgress:
    """Bytes sent to Drive for uploads in progress, by an ID the client chose."""

    def __init__(self) -> None:
        self._uploads: dict[str, TransferProgress] = {}

    def update(self, upload_id: str | None, done: int, total: int) -> None:
        if upload_id:
            self._uploads[upload_id] = TransferProgress(done=done, total=total)

    def get(self, upload_id: str) -> TransferProgress | None:
        return self._uploads.get(upload_id)

    def finish(self, upload_id: str | None) -> None:
        if upload_id:
            self._uploads.pop(upload_id, None)


class RepairJob:
    """Runs one repair at a time and remembers the result of the last one."""

    def __init__(self, vault: Vault) -> None:
        self._vault = vault
        self._lock = threading.Lock()
        self.status = RepairStatus(state="idle")

    def start(self, verify: bool) -> bool:
        """Return False if a repair is already running."""
        with self._lock:
            if self.status.state == "running":
                return False
            self.status = RepairStatus(state="running")
        threading.Thread(target=self._run, args=(verify,), name="repair", daemon=True).start()
        return True

    def _run(self, verify: bool) -> None:
        def report(done: int, total: int) -> None:
            progress = TransferProgress(done=done, total=total)
            self.status = RepairStatus(state="running", progress=progress)

        try:
            result = repair(self._vault, verify=verify, progress=report)
        except Exception:
            logger.exception("repair failed")
            self.status = RepairStatus(state="failed")
            return
        self.status = RepairStatus(
            state="done",
            copies_created=result.copies_created,
            incomplete=result.incomplete,
            unreadable=result.unreadable,
        )


class Maintenance:
    """Keeps account figures fresh and backs up the index on schedule."""

    def __init__(self, vault: Vault, settings: Settings) -> None:
        self._vault = vault
        self._settings = settings
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="maintenance", daemon=True)
        self._next_backup: datetime | None = None
        self._backed_up: str | None = None  # fingerprint of the index in the last backup

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                self.run_once(datetime.now(UTC))
            except Exception:
                logger.exception("maintenance failed")
            self._stopping.wait(REFRESH_SECONDS)

    def run_once(self, now: datetime) -> None:
        if isinstance(self._vault.backends, ConnectedAccounts):
            self._vault.backends.refresh()
        accounts = self._vault.refresh_accounts()
        hours = self._settings.metadata_backup_hours
        if hours and self._vault.can_encrypt and any(account.healthy for account in accounts):
            self._back_up(now, timedelta(hours=hours))

    def _back_up(self, now: datetime, interval: timedelta) -> None:
        if self._next_backup is None:
            newest = latest_backup(self._vault)
            self._next_backup = newest + interval if newest else now
            if newest and not self._vault.list_files():
                logger.warning("the file index is empty but a backup exists; see restore-metadata")
        if now < self._next_backup:
            return
        fingerprint = index_fingerprint(self._vault)
        # Backing up an empty index would push out the backups that are worth keeping.
        if fingerprint is not None and fingerprint != self._backed_up:
            self._next_backup = now + BACKUP_RETRY
            try:
                stored = backup_metadata(
                    self._vault,
                    self._settings.replication_factor,
                    self._settings.metadata_backups_to_keep,
                )
            except VaultError as error:
                logger.warning("scheduled backup failed: %s", error)
                return
            logger.info("backed up the file index to %s", ", ".join(stored))
            self._backed_up = fingerprint
        self._next_backup = now + interval
