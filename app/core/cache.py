"""A size-limited cache on local disk that drops the least recently used items first."""

import logging
import shutil
import threading
from collections import OrderedDict
from pathlib import Path
from typing import IO

from app.core import metrics

logger = logging.getLogger(__name__)


class DiskCache:
    """Problems with the cache are logged and never fail the caller."""

    def __init__(self, directory: Path, max_bytes: int) -> None:
        self._directory = directory
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._sizes: OrderedDict[str, int] = OrderedDict()  # least recently used first
        directory.mkdir(parents=True, exist_ok=True)
        for leftover in directory.glob("*.tmp"):
            leftover.unlink(missing_ok=True)
        items = [(path.stat(), path.stem) for path in directory.glob("*.bin")]
        for stat, key in sorted(items, key=lambda item: item[0].st_mtime):
            self._sizes[key] = stat.st_size
        with self._lock:
            self._evict()

    def open(self, key: str, size: int) -> IO[bytes] | None:
        """Return the item, or None if it is missing or not of the expected size."""
        with self._lock:
            file = self._open(key, size) if key in self._sizes else None
        metrics.CACHE_REQUESTS.labels("hit" if file else "miss").inc()
        return file

    def store(self, key: str, source: IO[bytes], size: int) -> None:
        if size > self._max_bytes:
            return
        with self._lock:
            temporary = self._directory / f"{key}.tmp"
            try:
                with temporary.open("wb") as target:
                    shutil.copyfileobj(source, target)
                temporary.replace(self._path(key))
            except OSError as error:
                logger.warning("cannot cache an item: %s", error)
                return
            self._sizes[key] = size
            self._sizes.move_to_end(key)
            self._evict()

    def discard(self, key: str) -> None:
        with self._lock:
            if key in self._sizes:
                self._remove(key)

    def _path(self, key: str) -> Path:
        return self._directory / f"{key}.bin"

    def _open(self, key: str, size: int) -> IO[bytes] | None:
        path = self._path(key)
        try:
            if path.stat().st_size != size:
                self._remove(key)
                return None
            path.touch()  # remembers the order across restarts
            file = path.open("rb")
        except OSError:
            self._remove(key)
            return None
        self._sizes.move_to_end(key)
        return file

    def _evict(self) -> None:
        total = sum(self._sizes.values())
        for key, size in list(self._sizes.items()):
            if total <= self._max_bytes:
                return
            if self._remove(key):
                total -= size

    def _remove(self, key: str) -> bool:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError:  # Windows cannot delete a file that is being read
            return False
        del self._sizes[key]
        return True
