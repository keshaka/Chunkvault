"""Restores missing copies, and finds objects that no longer belong to any file."""

import hashlib
import logging
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import IO

from sqlalchemy import select

from app.backends.base import BackendError, ObjectNotFoundError, StoredObject
from app.core.backup import BACKUP_PREFIX
from app.core.models import File, Segment, SegmentLocation
from app.core.streams import StreamSlice
from app.core.vault import Progress, Vault, VaultError, no_progress, object_name, stored_size

logger = logging.getLogger(__name__)


@dataclass
class RepairReport:
    copies_created: int = 0
    # Readable files that still have too few copies, for lack of space or accounts.
    incomplete: list[str] = field(default_factory=list)
    # Files with a part that has no good copy in any reachable account.
    unreadable: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Orphan:
    account: str
    object: StoredObject


def repair(
    vault: Vault,
    *,
    verify: bool = False,
    without: str | None = None,
    progress: Progress = no_progress,
) -> RepairReport:
    """Bring every file back to its wanted number of copies.

    Missing and truncated objects are always noticed. With `verify`, every copy is also
    downloaded and checked. Copies in the account `without` are used as a source but not
    counted, which moves data off an account before it is disconnected.
    """
    return _Repair(vault, verify, without).run(progress)


class _DeletedMeanwhileError(Exception):
    pass


class _Repair:
    def __init__(self, vault: Vault, verify: bool, without: str | None) -> None:
        self._vault = vault
        self._verify = verify
        self._without = without
        self._report = RepairReport()
        self._free: dict[str, int] = {}
        self._inventory: dict[str, dict[str, int]] = {}  # object sizes by account and ID
        for account in vault.refresh_accounts():
            if not account.healthy:
                continue
            try:
                objects = vault.backends[account.name].list_objects()
                self._inventory[account.name] = {item.id: item.size for item in objects}
            except BackendError as error:
                logger.warning("skipping %s: %s", account.name, error)
                continue
            if account.name != without:
                free = account.quota_limit - account.quota_used - vault.safety_margin
                self._free[account.name] = free

    def run(self, progress: Progress) -> RepairReport:
        files = self._vault.list_files()
        total = sum(file.size for file in files)
        done = 0
        for file in files:
            try:
                missing = [self._repair_segment(file, segment) for segment in file.segments]
                if file.thumbnail and self._repair_segment(file, file.thumbnail.segment) is None:
                    logger.warning("the thumbnail of %s has no good copy", file.id)
            except _DeletedMeanwhileError:
                missing = []
            if None in missing:
                self._report.unreadable.append(file.name)
            elif any(missing):
                self._report.incomplete.append(file.name)
            done += file.size
            progress(done, total)
        return self._report

    def _repair_segment(self, file: File, segment: Segment) -> int | None:
        """Return how many copies are still missing, or None if no good copy exists."""
        size = stored_size(segment.size, file.encrypted)
        good, damaged = self._inspect(segment, size)

        created: dict[str, str] = {}
        if self._count(good) < file.replication_factor:
            with tempfile.TemporaryFile() as content:
                while good:
                    intact = self._fetch(segment, good[0], content)
                    if intact:
                        self._copy(file, segment, size, content, good, created)
                        break
                    broken = good.pop(0)
                    if intact is False:
                        damaged.append(broken)
        if not good:
            return None

        missing = file.replication_factor - self._count(good) - len(created)
        self._record(segment, good, damaged, created, complete=missing <= 0)
        self._report.copies_created += len(created)
        return max(0, missing)

    def _inspect(
        self, segment: Segment, size: int
    ) -> tuple[list[SegmentLocation], list[SegmentLocation]]:
        """Sort the copies into good and damaged. Unreachable copies are neither."""
        good: list[SegmentLocation] = []
        damaged: list[SegmentLocation] = []
        for location in segment.locations:
            objects = self._inventory.get(location.account_name)
            if objects is None:
                continue
            intact: bool | None = objects.get(location.drive_file_id) == size
            if intact and self._verify:
                intact = self._fetch(segment, location, None)
            if intact is not None:
                (good if intact else damaged).append(location)
        return good, damaged

    def _count(self, good: list[SegmentLocation]) -> int:
        return sum(location.account_name != self._without for location in good)

    def _copy(
        self,
        file: File,
        segment: Segment,
        size: int,
        content: IO[bytes],
        good: list[SegmentLocation],
        created: dict[str, str],
    ) -> None:
        """Upload until there are enough copies, recording the new ones in `created`."""
        holding = {location.account_name for location in good}
        while self._count(good) + len(created) < file.replication_factor:
            fitting = [
                (free, name)
                for name, free in self._free.items()
                if free >= size and name not in holding and name not in created
            ]
            if not fitting:
                return
            _, target = min(fitting)
            label = "thumbnail.webp" if segment.index < 0 else file.name
            name = object_name(segment.id, label, file.encrypted)
            try:
                created[target] = self._vault.backends[target].put(
                    name, StreamSlice(content, 0, size), size
                )
                self._free[target] -= size
            except BackendError as error:
                logger.warning("cannot copy to %s: %s", target, error)
                del self._free[target]

    def _fetch(
        self, segment: Segment, location: SegmentLocation, target: IO[bytes] | None
    ) -> bool | None:
        """Check a copy and optionally keep it in `target`. None means unreachable."""
        digest = hashlib.sha256()
        if target:
            target.seek(0)
            target.truncate()
        try:
            for block in self._vault.backends[location.account_name].get(location.drive_file_id):
                digest.update(block)
                if target:
                    target.write(block)
        except ObjectNotFoundError:
            return False
        except BackendError as error:
            logger.warning("read from %s failed: %s", location.account_name, error)
            return None
        return digest.hexdigest() == segment.sha256

    def _record(
        self,
        segment: Segment,
        good: list[SegmentLocation],
        damaged: list[SegmentLocation],
        created: dict[str, str],
        complete: bool,
    ) -> None:
        counted = {loc.account_name for loc in good if loc.account_name != self._without}
        broken = {loc.account_name for loc in damaged}
        try:
            with self._vault.sessions.begin() as session:
                stored = session.get(Segment, segment.id)
                if stored is None:
                    raise _DeletedMeanwhileError
                present = {location.account_name: location for location in stored.locations}
                for name, location in present.items():
                    # Unreachable copies are only given up once enough others exist.
                    given_up = name in broken or (complete and name not in counted)
                    if given_up and name not in created:
                        stored.locations.remove(location)
                for name, remote_id in created.items():
                    if name in present:
                        present[name].drive_file_id = remote_id
                    else:
                        stored.locations.append(
                            SegmentLocation(account_name=name, drive_file_id=remote_id)
                        )
        except BaseException:
            for name, remote_id in created.items():
                self._discard(name, remote_id)
            raise
        for location in damaged:
            self._discard(location.account_name, location.drive_file_id)

    def _discard(self, account: str, remote_id: str) -> None:
        try:
            self._vault.backends[account].delete(remote_id)
        except ObjectNotFoundError:
            pass
        except BackendError as error:
            logger.warning("cannot delete a leftover in %s: %s", account, error)


def find_orphans(vault: Vault, min_age: timedelta) -> list[Orphan]:
    """Objects in the app folders that no file refers to.

    An upload writes its metadata last, so young objects may belong to one in progress.
    A `min_age` of zero includes everything, whatever the clocks say.
    """
    newest = datetime.now(UTC) - min_age
    orphans: list[Orphan] = []
    for name, backend in vault.backends.items():
        try:
            objects = list(backend.list_objects())
        except BackendError as error:
            logger.warning("skipping %s: %s", name, error)
            continue
        # Read after listing, so an upload finishing in between is not taken for an orphan.
        with vault.sessions() as session:
            known = set(session.scalars(select(SegmentLocation.drive_file_id)))
        orphans += [
            Orphan(name, item)
            for item in objects
            if item.id not in known
            and (not min_age or item.created <= newest)
            and not item.name.startswith(BACKUP_PREFIX)
        ]
    if orphans and not vault.list_files():
        raise VaultError(
            f"the file index is empty but {len(orphans)} stored objects exist. Deleting them "
            "would destroy your files if the index was lost. Try restore-metadata first."
        )
    return orphans


def delete_orphans(vault: Vault, orphans: list[Orphan]) -> int:
    """Delete the given orphans and return how many are gone."""
    deleted = 0
    for orphan in orphans:
        try:
            vault.backends[orphan.account].delete(orphan.object.id)
        except ObjectNotFoundError:
            pass
        except BackendError as error:
            logger.warning("cannot delete %s: %s", orphan.object.name, error)
            continue
        deleted += 1
    return deleted
