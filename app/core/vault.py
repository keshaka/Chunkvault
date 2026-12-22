"""The virtual drive: stores files across accounts and reads them back verified."""

import hashlib
import io
import logging
import mimetypes
import os
import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO

from sqlalchemy import Engine, func, or_, select
from sqlalchemy.orm import sessionmaker

from app.backends.base import (
    BackendError,
    ObjectNotFoundError,
    Quota,
    ReadableStream,
    StorageBackend,
)
from app.core import metrics
from app.core.cache import DiskCache
from app.core.crypto import (
    DecryptionError,
    Decryptor,
    EncryptedStream,
    encrypted_size,
    plain_capacity,
)
from app.core.models import (
    THUMBNAIL_INDEX,
    Account,
    File,
    Segment,
    SegmentLocation,
    Thumbnail,
    new_id,
)
from app.core.placement import (
    InsufficientSpaceError,
    PlannedSegment,
    Strategy,
    best_fit,
    striped,
)
from app.core.reader import NoIntactCopyError, SegmentReader
from app.core.streams import StreamSlice, sha256_of

logger = logging.getLogger(__name__)

# Types that Python or the operating system may not know.
for _type, _extension in {
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/heic": ".heic",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
}.items():
    mimetypes.add_type(_type, _extension)

# Called with the bytes transferred so far and the total.
type Progress = Callable[[int, int], None]


def no_progress(_done: int, _total: int) -> None:
    pass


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
    files_needing_repair: int


def stored_size(size: int, encrypted: bool) -> int:
    return encrypted_size(size) if encrypted else size


def object_name(segment_id: str, file_name: str, encrypted: bool) -> str:
    """The name shown in Drive. Encrypted files do not reveal theirs."""
    return segment_id if encrypted else f"{segment_id}_{file_name}"


class _AccountFailedError(Exception):
    def __init__(self, account: str) -> None:
        self.account = account


class Vault:
    def __init__(
        self,
        engine: Engine,
        backends: Mapping[str, StorageBackend],
        safety_margin: int,
        *,
        chunk_size: int = 8 * 1024 * 1024,
        key: bytes | None = None,
        cache: DiskCache | None = None,
    ) -> None:
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.backends = backends
        self.safety_margin = safety_margin
        self._chunk_size = chunk_size
        self._key = key
        self._cache = cache
        self._reader = SegmentReader(backends, self.require_key, cache)
        self._refresh_lock = threading.Lock()

    @property
    def can_encrypt(self) -> bool:
        return self._key is not None

    def require_key(self) -> bytes:
        if self._key is None:
            raise VaultError("no encryption key is set. Create one with: chunkvault generate-key")
        return self._key

    def upload(
        self,
        source: BinaryIO,
        name: str,
        replicas: int,
        desired_replicas: int | None = None,
        *,
        encrypt: bool = False,
        strategy: Strategy = "best_fit",
        progress: Progress = no_progress,
    ) -> File:
        """Store a seekable file, keeping `replicas` copies in different accounts.

        `desired_replicas` records a higher target when the user accepted fewer copies
        for now, so a later repair can add the missing ones.

        If an account fails part-way, the upload restarts without that account.
        """
        with metrics.UPLOAD_SECONDS.time():
            segments = self._place(source, name, replicas, encrypt, strategy, progress)
        size = source.seek(0, os.SEEK_END)

        file = File(
            name=name,
            size=size,
            mime_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
            sha256=(
                segments[0].sha256
                if len(segments) == 1 and not encrypt
                else sha256_of(StreamSlice(source, 0, size))
            ),
            encrypted=encrypt,
            placement_strategy=strategy,
            replication_factor=desired_replicas or replicas,
            segments=segments,
        )
        try:
            with self.sessions.begin() as session:
                session.add(file)
        except BaseException:
            self._delete_objects(segments)
            raise
        return file

    def plan_upload(
        self, size: int, replicas: int, encrypt: bool, strategy: Strategy
    ) -> list[PlannedSegment]:
        """Show where a file would go now. Raises InsufficientSpaceError if it does not fit."""
        return self._plan(size, self._free_space(), replicas, encrypt, strategy)

    def store_thumbnail(self, file: File, data: bytes, width: int, height: int) -> None:
        """Keep a preview next to the file, encrypted if the file is."""

        def place(replicas: int) -> list[Segment]:
            return self._place(
                io.BytesIO(data),
                "thumbnail.webp",
                replicas,
                file.encrypted,
                "best_fit",
                no_progress,
            )

        try:
            segments = place(file.replication_factor)
        except InsufficientSpaceError as error:
            if not error.possible_replicas:
                raise
            segments = place(error.possible_replicas)
        try:
            if len(segments) != 1:
                raise VaultError("no account has room for the whole thumbnail")
            segment = segments[0]
            segment.file_id = file.id
            segment.index = THUMBNAIL_INDEX
            with self.sessions.begin() as session:
                stored = session.get(File, file.id)
                if stored is None or stored.thumbnail:
                    raise VaultError("the file was deleted or already has a thumbnail")
                stored.thumbnail = Thumbnail(width=width, height=height, segment=segment)
        except BaseException:
            self._delete_objects(segments)
            raise

    def read_thumbnail(self, file: File) -> Iterator[bytes]:
        if file.thumbnail is None:
            raise FileNotInVaultError(f"{file.name} has no thumbnail")
        segment = file.thumbnail.segment
        try:
            yield from self._reader.read(segment, file.encrypted, 0, segment.size)
        except NoIntactCopyError as error:
            raise UnreadableFileError(f"the thumbnail of {file.name} is unreadable") from error

    def read(self, file: File, start: int = 0, stop: int | None = None) -> Iterator[bytes]:
        """Yield the file from `start` up to, but not including, `stop`."""
        stop = file.size if stop is None else stop
        with metrics.DOWNLOAD_SECONDS.time():
            for segment in file.segments:
                first = max(start, segment.byte_offset) - segment.byte_offset
                last = min(stop, segment.byte_offset + segment.size) - segment.byte_offset
                try:
                    yield from self._reader.read(segment, file.encrypted, first, last)
                except NoIntactCopyError as error:
                    raise UnreadableFileError(
                        f"{file.name}: no intact copy of part {segment.index + 1} "
                        f"of {len(file.segments)}"
                    ) from error

    def download(self, file: File, destination: BinaryIO, progress: Progress = no_progress) -> None:
        """Write the file to a seekable destination, verifying every hash."""
        file_digest = hashlib.sha256()
        for segment in file.segments:
            self._read_segment(file, segment, destination, progress)
            # Reading back what was written also catches local write errors.
            for block in StreamSlice(destination, segment.byte_offset, segment.size).blocks():
                file_digest.update(block)
        if file_digest.hexdigest() != file.sha256:
            raise UnreadableFileError(f"{file.name}: the assembled file failed verification")

    def delete(self, file: File) -> list[str]:
        """Forget the file and delete its objects.

        Returns the accounts whose objects could not be deleted and are now orphans.
        """
        with self.sessions.begin() as session:
            stored = session.get(File, file.id)
            if stored is None:
                raise FileNotInVaultError(f"no such file: {file.id}")
            segments = stored.all_segments
            session.delete(stored)
        for segment in segments:
            if self._cache:
                self._cache.discard(segment.id)
        return self._delete_objects(segments)

    def list_files(self) -> list[File]:
        with self.sessions() as session:
            return list(session.scalars(select(File).order_by(File.created_at.desc())))

    def get(self, file_id: str) -> File:
        with self.sessions() as session:
            file = session.get(File, file_id)
        if file is None:
            raise FileNotInVaultError(f"no such file: {file_id}")
        return file

    def search(
        self, text: str = "", kinds: Collection[str] = (), offset: int = 0, limit: int = 50
    ) -> tuple[list[File], int]:
        """Return one page of files, newest first, and the number of all matches.

        `kinds` are first halves of MIME types, such as "image" or "video". None means all.
        """
        query = select(File)
        if text:
            query = query.where(File.name.icontains(text, autoescape=True))
        if kinds:
            matches = [File.mime_type.startswith(f"{kind}/", autoescape=True) for kind in kinds]
            query = query.where(or_(*matches))
        page = query.order_by(File.created_at.desc(), File.id).offset(offset).limit(limit)
        with self.sessions() as session:
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            return list(session.scalars(page)), total

    def find(self, reference: str) -> File:
        """Look a file up by exact name, full ID or unique start of an ID."""
        with self.sessions() as session:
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
        healthy = {account.name for account in accounts if account.healthy}
        files = self.list_files()
        split = sum(len(file.segments) > 1 for file in files)
        needing_repair = sum(
            any(
                len({loc.account_name for loc in segment.locations} & healthy)
                < file.replication_factor
                for segment in file.segments
            )
            for file in files
        )
        return VaultStatus(accounts, len(files) - split, split, needing_repair)

    def refresh_accounts(self) -> list[Account]:
        """Query every account and record its health and quota."""
        # The lock stops two threads from adding the same new account.
        with self._refresh_lock:
            quotas = self._quotas()
            return self._record_quotas(quotas)

    def known_accounts(self) -> list[Account]:
        """Accounts as of the last refresh, without asking Google."""
        with self.sessions() as session:
            return list(session.scalars(select(Account).order_by(Account.name)))

    def _record_quotas(self, quotas: Mapping[str, Quota]) -> list[Account]:
        with self.sessions.begin() as session:
            known = {account.name: account for account in session.scalars(select(Account))}
            for name in set(self.backends) - known.keys():
                known[name] = Account(name=name, quota_limit=0, quota_used=0)
                session.add(known[name])
            for name, account in known.items():
                quota = quotas.get(name)
                account.last_checked = datetime.now(UTC)
                account.healthy = quota is not None
                if quota:
                    account.quota_limit = quota.limit
                    account.quota_used = quota.used
        return sorted(known.values(), key=lambda account: account.name)

    def is_connected(self, account: str) -> bool:
        return account in self.backends

    def register_account(self, name: str, email: str, token_path: str) -> None:
        """Record a newly connected account, or an existing one that signed in again."""
        with self.sessions.begin() as session:
            account = session.get(Account, name)
            if account is None:
                account = Account(name=name, quota_limit=0, quota_used=0)
                session.add(account)
            elif account.email and account.email != email:
                raise VaultError(
                    f"{name} belongs to {account.email}, but you signed in as {email}; "
                    "use a different account name"
                )
            account.email = email
            account.token_path = token_path

    def files_lost_without(self, name: str) -> list[File]:
        """Files that could not be read any more if the account were removed."""
        others = {a.name for a in self.refresh_accounts() if a.healthy and a.name != name}
        return [
            file
            for file in self.list_files()
            if any(
                name in (held := {loc.account_name for loc in segment.locations})
                and not held & others
                for segment in file.segments
            )
        ]

    def forget_account(self, name: str) -> None:
        """Drop the account's record, unless files still refer to it.

        Keeping those references lets the same account be connected again later.
        """
        with self.sessions.begin() as session:
            used = select(SegmentLocation).where(SegmentLocation.account_name == name).limit(1)
            account = session.get(Account, name)
            if account and session.scalar(used) is None:
                session.delete(account)

    def _quotas(self) -> dict[str, Quota]:
        """Ask all accounts at once; unreachable ones are left out."""

        def ask(name: str) -> Quota | None:
            try:
                return self.backends[name].quota()
            except (BackendError, KeyError) as error:
                logger.warning("%s", error)
                return None

        names = list(self.backends)
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = zip(names, pool.map(ask, names), strict=True)
            return {name: quota for name, quota in answers if quota}

    def _free_space(self) -> dict[str, int]:
        return {
            account.name: account.quota_limit - account.quota_used
            for account in self.refresh_accounts()
            if account.healthy
        }

    def _place(
        self,
        source: BinaryIO,
        name: str,
        replicas: int,
        encrypt: bool,
        strategy: Strategy,
        progress: Progress,
    ) -> list[Segment]:
        """Plan and store the source, starting over without any account that fails."""
        key = self.require_key() if encrypt else None
        size = source.seek(0, os.SEEK_END)
        free_space = self._free_space()
        while True:
            plan = self._plan(size, free_space, replicas, encrypt, strategy)
            try:
                return self._store(source, name, plan, key, progress)
            except _AccountFailedError as failure:
                logger.warning("account %s failed, trying others", failure.account)
                del free_space[failure.account]

    def _plan(
        self,
        size: int,
        free_space: Mapping[str, int],
        replicas: int,
        encrypt: bool,
        strategy: Strategy,
    ) -> list[PlannedSegment]:
        margin = self.safety_margin
        if encrypt:
            # Plans are made in plain bytes, so shrink the accounts by the overhead.
            free_space = {n: plain_capacity(free - margin) for n, free in free_space.items()}
            margin = 0
        if strategy == "striped":
            return striped(size, free_space, replicas, margin, self._chunk_size)
        return best_fit(size, free_space, replicas, margin)

    def _store(
        self,
        source: BinaryIO,
        name: str,
        plan: list[PlannedSegment],
        key: bytes | None,
        progress: Progress,
    ) -> list[Segment]:
        segments: list[Segment] = []
        finished = 0
        total = sum(
            stored_size(planned.size, key is not None) * len(planned.accounts) for planned in plan
        )

        def report(position: int) -> None:
            progress(finished + position, total)

        try:
            for index, planned in enumerate(plan):
                segment_id = new_id()
                size = stored_size(planned.size, key is not None)
                data: ReadableStream = StreamSlice(source, planned.offset, planned.size)
                if key:
                    data = EncryptedStream(data, planned.size, key, segment_id)
                segment = Segment(
                    id=segment_id,
                    index=index,
                    byte_offset=planned.offset,
                    size=planned.size,
                    sha256=sha256_of(StreamSlice(data, 0, size)),
                    locations=[],
                )
                segments.append(segment)
                for account in planned.accounts:
                    body = StreamSlice(data, 0, size, on_read=report)
                    try:
                        remote_id = self.backends[account].put(
                            object_name(segment.id, name, key is not None), body, size
                        )
                    except BackendError as error:
                        logger.warning("upload to %s failed: %s", account, error)
                        raise _AccountFailedError(account) from error
                    finished += size
                    segment.locations.append(
                        SegmentLocation(account_name=account, drive_file_id=remote_id)
                    )
        except BaseException:
            self._delete_objects(segments)
            raise
        return segments

    def _read_segment(
        self, file: File, segment: Segment, destination: BinaryIO, progress: Progress
    ) -> None:
        for location in segment.locations:
            backend = self.backends.get(location.account_name)
            if backend is None:
                continue
            destination.seek(segment.byte_offset)
            destination.truncate()
            digest = hashlib.sha256()
            decryptor = Decryptor(self.require_key(), segment.id) if file.encrypted else None
            undecryptable = False
            try:
                for block in backend.get(location.drive_file_id):
                    digest.update(block)
                    if undecryptable:
                        continue
                    try:
                        destination.write(decryptor.feed(block) if decryptor else block)
                    except DecryptionError:
                        # Keep hashing, to tell a wrong key from a corrupt copy.
                        undecryptable = True
                    progress(destination.tell(), file.size)
            except BackendError as error:
                logger.warning("read from %s failed: %s", location.account_name, error)
                continue
            if digest.hexdigest() == segment.sha256:
                try:
                    if decryptor and not undecryptable:
                        destination.write(decryptor.finish())
                except DecryptionError:
                    undecryptable = True
                if undecryptable:
                    raise UnreadableFileError(
                        f"{file.name} was encrypted with a different key than the current one"
                    )
                return
            logger.warning("copy in %s is corrupt", location.account_name)
        raise UnreadableFileError(
            f"{file.name}: no intact copy of part {segment.index + 1} of {len(file.segments)}"
        )

    def _delete_objects(self, segments: list[Segment]) -> list[str]:
        failed = set()
        for location in (loc for segment in segments for loc in segment.locations):
            backend = self.backends.get(location.account_name)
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
