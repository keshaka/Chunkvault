"""The virtual drive: stores files across accounts and reads them back verified."""

import hashlib
import logging
import mimetypes
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO

from sqlalchemy import Engine, func, or_, select
from sqlalchemy.orm import sessionmaker

from app.backends.base import BackendError, ObjectNotFoundError, StorageBackend
from app.core.models import Account, File, Segment, SegmentLocation, new_id
from app.core.placement import PlannedSegment, best_fit
from app.core.streams import StreamSlice, sha256_of

logger = logging.getLogger(__name__)


class VaultError(Exception):
    """An operation failed; the message is suitable for showing to the user."""


class FileNotInVaultError(VaultError):
    pass


class AmbiguousFileError(VaultError):
    pass


class UnreadableFileError(VaultError):
    """No intact copy of some part of the file could be read."""


@dataclass(frozen=True)
class VaultStatus:
    accounts: list[Account]
    whole_files: int
    split_files: int


class _AccountFailedError(Exception):
    def __init__(self, account: str) -> None:
        self.account = account


class Vault:
    def __init__(
        self, engine: Engine, backends: Mapping[str, StorageBackend], safety_margin: int
    ) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self._backends = backends
        self._safety_margin = safety_margin

    def upload(
        self, source: BinaryIO, name: str, replicas: int, desired_replicas: int | None = None
    ) -> File:
        """Store a seekable file, keeping `replicas` copies in different accounts.

        `desired_replicas` records a higher target when the user accepted fewer copies
        for now, so a later repair can add the missing ones.

        If an account fails part-way, the upload restarts without that account.
        """
        size = source.seek(0, os.SEEK_END)
        free_space = {
            account.name: account.quota_limit - account.quota_used
            for account in self.refresh_accounts()
            if account.healthy
        }
        while True:
            plan = best_fit(size, free_space, replicas, self._safety_margin)
            try:
                segments = self._store(source, name, plan)
                break
            except _AccountFailedError as failure:
                logger.warning("account %s failed, trying others", failure.account)
                del free_space[failure.account]

        file = File(
            name=name,
            size=size,
            mime_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
            sha256=(
                segments[0].sha256
                if len(segments) == 1
                else sha256_of(StreamSlice(source, 0, size))
            ),
            encrypted=False,
            placement_strategy="best_fit",
            replication_factor=desired_replicas or replicas,
            segments=segments,
        )
        try:
            with self._sessions.begin() as session:
                session.add(file)
        except BaseException:
            self._delete_objects(segments)
            raise
        return file

    def download(self, file: File, destination: BinaryIO) -> None:
        """Write the file to a seekable destination, verifying every hash."""
        file_digest = hashlib.sha256()
        for segment in file.segments:
            self._read_segment(file, segment, destination)
            # Reading back what was written also catches local write errors.
            for block in StreamSlice(destination, segment.byte_offset, segment.size).blocks():
                file_digest.update(block)
        if file_digest.hexdigest() != file.sha256:
            raise UnreadableFileError(f"{file.name}: the assembled file failed verification")

    def delete(self, file: File) -> list[str]:
        """Forget the file and delete its objects.

        Returns the accounts whose objects could not be deleted and are now orphans.
        """
        with self._sessions.begin() as session:
            stored = session.get(File, file.id)
            if stored is None:
                raise FileNotInVaultError(f"no such file: {file.id}")
            session.delete(stored)
        return self._delete_objects(file.segments)

    def list_files(self) -> list[File]:
        with self._sessions() as session:
            return list(session.scalars(select(File).order_by(File.created_at.desc())))

    def find(self, reference: str) -> File:
        """Look a file up by exact name, full ID or unique start of an ID."""
        with self._sessions() as session:
            by_id = session.get(File, reference)
            if by_id:
                return by_id
            matches = or_(File.name == reference, File.id.startswith(reference, autoescape=True))
            files = session.scalars(select(File).where(matches).limit(2)).all() if reference else []
        if not files:
            raise FileNotInVaultError(f"no such file: {reference}")
        if len(files) > 1:
            raise AmbiguousFileError(f"several files match {reference!r}; use the file ID")
        return files[0]

    def status(self) -> VaultStatus:
        accounts = self.refresh_accounts()
        with self._sessions() as session:
            per_file = (
                select(func.count(Segment.id).label("n")).group_by(Segment.file_id).subquery()
            )
            total = session.scalar(select(func.count()).select_from(per_file)) or 0
            split = (
                session.scalar(select(func.count()).select_from(per_file).where(per_file.c.n > 1))
                or 0
            )
        return VaultStatus(accounts, total - split, split)

    def refresh_accounts(self) -> list[Account]:
        """Query every account and record its health and quota."""
        with self._sessions.begin() as session:
            known = {account.name: account for account in session.scalars(select(Account))}
            for name in self._backends.keys() - known.keys():
                known[name] = Account(name=name, quota_limit=0, quota_used=0)
                session.add(known[name])
            for name, account in known.items():
                self._refresh(account, self._backends.get(name))
        return sorted(known.values(), key=lambda account: account.name)

    @staticmethod
    def _refresh(account: Account, backend: StorageBackend | None) -> None:
        account.last_checked = datetime.now(UTC)
        account.healthy = False
        if backend is None:
            return
        try:
            quota = backend.quota()
        except BackendError as error:
            logger.warning("account %s is unhealthy: %s", account.name, error)
            return
        account.healthy = True
        account.quota_limit = quota.limit
        account.quota_used = quota.used

    def _store(self, source: BinaryIO, name: str, plan: list[PlannedSegment]) -> list[Segment]:
        segments: list[Segment] = []
        try:
            for index, planned in enumerate(plan):
                data = StreamSlice(source, planned.offset, planned.size)
                segment = Segment(
                    id=new_id(),
                    index=index,
                    byte_offset=planned.offset,
                    size=planned.size,
                    sha256=sha256_of(data),
                    locations=[],
                )
                segments.append(segment)
                for account in planned.accounts:
                    data.seek(0)
                    try:
                        remote_id = self._backends[account].put(
                            f"{segment.id}_{name}", data, planned.size
                        )
                    except BackendError as error:
                        logger.warning("upload to %s failed: %s", account, error)
                        raise _AccountFailedError(account) from error
                    segment.locations.append(
                        SegmentLocation(account_name=account, drive_file_id=remote_id)
                    )
        except BaseException:
            self._delete_objects(segments)
            raise
        return segments

    def _read_segment(self, file: File, segment: Segment, destination: BinaryIO) -> None:
        for location in segment.locations:
            backend = self._backends.get(location.account_name)
            if backend is None:
                continue
            destination.seek(segment.byte_offset)
            destination.truncate()
            digest = hashlib.sha256()
            try:
                for block in backend.get(location.drive_file_id):
                    digest.update(block)
                    destination.write(block)
            except BackendError as error:
                logger.warning("read from %s failed: %s", location.account_name, error)
                continue
            if digest.hexdigest() == segment.sha256:
                return
            logger.warning("copy in %s is corrupt", location.account_name)
        raise UnreadableFileError(
            f"{file.name}: no intact copy of part {segment.index + 1} of {len(file.segments)}"
        )

    def _delete_objects(self, segments: list[Segment]) -> list[str]:
        failed = set()
        for location in (loc for segment in segments for loc in segment.locations):
            backend = self._backends.get(location.account_name)
            try:
                if backend is None:
                    raise BackendError("account is not connected")
                backend.delete(location.drive_file_id)
            except ObjectNotFoundError:
                pass
            except BackendError as error:
                logger.warning("delete in %s failed: %s", location.account_name, error)
                failed.add(location.account_name)
        return sorted(failed)
