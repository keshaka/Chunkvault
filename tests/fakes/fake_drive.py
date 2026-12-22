"""Directory-backed stand-in for a Google Drive account. Tests and demos only."""

import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.backends.base import (
    BackendError,
    BackendUnavailableError,
    ByteRange,
    ObjectNotFoundError,
    Quota,
    QuotaExceededError,
    ReadableStream,
    StorageBackend,
    StoredObject,
)

BLOCK_SIZE = 64 * 1024


class FakeDriveBackend(StorageBackend):
    def __init__(self, root: Path, limit: int) -> None:
        self.root = root
        self.limit = limit
        self.available = True
        self.largest_read = 0
        self._queued_errors: list[BackendError] = []
        self._put_error: BackendError | None = None
        self._lock = threading.Lock()  # guards the folder listing and the names file
        root.mkdir(parents=True, exist_ok=True)
        self._names_file = root.with_name(f"{root.name}-names.json")

    # Failure injection

    def fail_next(self, error: BackendError, times: int = 1) -> None:
        """Make the next `times` put/get/delete calls raise `error`."""
        self._queued_errors.extend([error] * times)

    def fail_puts_with(self, error: BackendError) -> None:
        """Make every upload fail from now on."""
        self._put_error = error

    def corrupt(self, remote_id: str) -> None:
        path = self.root / remote_id
        data = bytearray(path.read_bytes())
        data[0] ^= 0xFF
        path.write_bytes(data)

    def age(self, remote_id: str, by: timedelta) -> None:
        created = (datetime.now() - by).timestamp()
        os.utime(self.root / remote_id, (created, created))

    def _names(self) -> dict[str, str]:
        if not self._names_file.exists():
            return {}
        names: dict[str, str] = json.loads(self._names_file.read_text(encoding="utf-8"))
        return names

    def object_ids(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir())

    # StorageBackend

    def put(self, object_id: str, stream: ReadableStream, size: int) -> str:
        self._check()
        if self._put_error:
            raise self._put_error
        if size > self.quota().free:
            raise QuotaExceededError("storageQuotaExceeded")
        remote_id = uuid.uuid4().hex
        path = self.root / remote_id
        remaining = size
        with path.open("wb") as out:
            while remaining:
                block = stream.read(min(BLOCK_SIZE, remaining))
                if not block:
                    break
                self.largest_read = max(self.largest_read, len(block))
                out.write(block)
                remaining -= len(block)
        if remaining:
            path.unlink()
            raise BackendError(f"stream ended {remaining} bytes early")
        with self._lock:
            names = self._names() | {remote_id: object_id}
            self._names_file.write_text(json.dumps(names), encoding="utf-8")
        return remote_id

    def get(self, remote_id: str, byte_range: ByteRange | None = None) -> Iterator[bytes]:
        self._check()
        path = self._existing(remote_id)
        start = byte_range.start if byte_range else 0
        end = byte_range.end if byte_range else path.stat().st_size - 1
        return self._read(path, start, end - start + 1)

    def delete(self, remote_id: str) -> None:
        self._check()
        with self._lock:
            self._existing(remote_id).unlink()

    def list_objects(self) -> Iterator[StoredObject]:
        self._check()
        with self._lock:
            names = self._names()
            stats = {path.name: path.stat() for path in sorted(self.root.iterdir())}
        for remote_id, stat in stats.items():
            created = datetime.fromtimestamp(stat.st_mtime, UTC)
            yield StoredObject(remote_id, names.get(remote_id, ""), stat.st_size, created)

    def quota(self) -> Quota:
        self._check_available()
        with self._lock:
            return Quota(self.limit, sum(p.stat().st_size for p in self.root.iterdir()))

    def health_check(self) -> bool:
        return self.available

    def _read(self, path: Path, start: int, remaining: int) -> Iterator[bytes]:
        with path.open("rb") as source:
            source.seek(start)
            while remaining > 0:
                self._check_available()  # an outage can start mid-download
                block = source.read(min(BLOCK_SIZE, remaining))
                if not block:
                    return
                remaining -= len(block)
                yield block

    def _existing(self, remote_id: str) -> Path:
        path = self.root / remote_id
        if not path.is_file():
            raise ObjectNotFoundError(remote_id)
        return path

    def _check(self) -> None:
        self._check_available()
        if self._queued_errors:
            raise self._queued_errors.pop(0)

    def _check_available(self) -> None:
        if not self.available:
            raise BackendUnavailableError("simulated outage")
