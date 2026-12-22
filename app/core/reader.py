"""Reads any part of a stored segment, switching to another copy when one fails."""

import hashlib
import logging
import tempfile
from collections.abc import Callable, Iterator, Mapping
from typing import IO

from app.backends.base import BackendError, ByteRange, StorageBackend
from app.core.cache import DiskCache
from app.core.crypto import (
    BLOCK_SIZE,
    SEALED_BLOCK_SIZE,
    DecryptionError,
    Decryptor,
    encrypted_size,
)
from app.core.models import Segment, SegmentLocation
from app.core.streams import StreamSlice

logger = logging.getLogger(__name__)

# Segments up to this size are fetched whole, so they can be verified before use and cached.
WHOLE_FETCH_LIMIT = 16 * 1024 * 1024

# Yields the stored bytes from the first position up to, but not including, the second.
type RawRead = Callable[[int, int], Iterator[bytes]]


class NoIntactCopyError(Exception):
    """No reachable account has a good copy of the segment."""


class SegmentReader:
    def __init__(
        self,
        backends: Mapping[str, StorageBackend],
        key: Callable[[], bytes],
        cache: DiskCache | None,
    ) -> None:
        self._backends = backends
        self._key = key
        self._cache = cache
        self._corrupt: set[str] = set()  # copies seen to be bad, tried last from then on

    def read(self, segment: Segment, encrypted: bool, start: int, stop: int) -> Iterator[bytes]:
        """Yield the segment's original bytes from `start` up to, but not including, `stop`."""
        if start >= stop:
            return
        size = encrypted_size(segment.size) if encrypted else segment.size
        if size <= WHOLE_FETCH_LIMIT:
            with self._whole(segment, size) as file:
                raw = _file_reader(file)
                yield from self._decode(raw, segment, encrypted, start, stop)
        else:
            yield from self._stream(segment, encrypted, start, stop)

    def _whole(self, segment: Segment, size: int) -> IO[bytes]:
        cached = self._cache.open(segment.id, size) if self._cache else None
        if cached:
            return cached
        for location, backend in self._copies(segment):
            file = tempfile.TemporaryFile()  # noqa: SIM115 - closed by the caller
            digest = hashlib.sha256()
            try:
                for block in backend.get(location.drive_file_id):
                    digest.update(block)
                    file.write(block)
            except BackendError as error:
                file.close()
                logger.warning("read from %s failed: %s", location.account_name, error)
                continue
            except BaseException:
                file.close()
                raise
            if digest.hexdigest() == segment.sha256:
                file.seek(0)
                if self._cache:
                    self._cache.store(segment.id, file, size)
                return file
            file.close()
            self._mark_corrupt(location)
        raise NoIntactCopyError

    def _stream(self, segment: Segment, encrypted: bool, start: int, stop: int) -> Iterator[bytes]:
        """Pass data through while it arrives, resuming from another copy after a failure.

        Encrypted blocks prove their integrity one by one. Plain data can only be checked
        once the whole segment has been read, so its last block is held back until then.
        """
        check_hash = not encrypted and start == 0 and stop == segment.size
        digest = hashlib.sha256()
        held = b""
        position = start
        used = []
        for location, backend in self._copies(segment):
            used.append(location)
            try:
                raw = _backend_reader(backend, location.drive_file_id)
                for block in self._decode(raw, segment, encrypted, position, stop):
                    position += len(block)
                    if check_hash:
                        digest.update(block)
                        held, block = block, held
                    if block:
                        yield block
            except BackendError as error:
                logger.warning("read from %s failed: %s", location.account_name, error)
            except DecryptionError:
                self._mark_corrupt(location)
            if position == stop:
                break
        else:
            raise NoIntactCopyError
        if check_hash and digest.hexdigest() != segment.sha256:
            # Too late to switch, but the next attempt will prefer other copies.
            for location in used:
                self._mark_corrupt(location)
            raise NoIntactCopyError
        if held:
            yield held

    def _decode(
        self, raw: RawRead, segment: Segment, encrypted: bool, start: int, stop: int
    ) -> Iterator[bytes]:
        if not encrypted:
            yield from raw(start, stop)
            return
        first_block = start // BLOCK_SIZE
        last_block = (stop - 1) // BLOCK_SIZE
        raw_stop = min((last_block + 1) * SEALED_BLOCK_SIZE, encrypted_size(segment.size))
        decryptor = Decryptor(self._key(), segment.id, first_block)
        position = first_block * BLOCK_SIZE

        def plain() -> Iterator[bytes]:
            for sealed in raw(first_block * SEALED_BLOCK_SIZE, raw_stop):
                yield decryptor.feed(sealed)
            yield decryptor.finish()

        for data in plain():
            wanted = data[max(0, start - position) : max(0, stop - position)]
            position += len(data)
            if wanted:
                yield wanted

    def _copies(self, segment: Segment) -> list[tuple[SegmentLocation, StorageBackend]]:
        found = [
            (location, backend)
            for location in segment.locations
            if (backend := self._backends.get(location.account_name))
        ]
        return sorted(found, key=lambda copy: copy[0].drive_file_id in self._corrupt)

    def _mark_corrupt(self, location: SegmentLocation) -> None:
        self._corrupt.add(location.drive_file_id)
        logger.warning(
            "a copy in %s is corrupt; repair --verify replaces it", location.account_name
        )


def _file_reader(file: IO[bytes]) -> RawRead:
    return lambda start, stop: StreamSlice(file, start, stop - start).blocks()


def _backend_reader(backend: StorageBackend, remote_id: str) -> RawRead:
    return lambda start, stop: backend.get(remote_id, ByteRange(start, stop - 1))
