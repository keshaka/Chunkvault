"""Helpers for moving file data in small blocks."""

import hashlib
import os
from collections.abc import Iterator
from typing import BinaryIO

BLOCK_SIZE = 1024 * 1024


class StreamSlice:
    """A read-only window onto part of a seekable file.

    It is seekable so a backend can rewind and resume an interrupted upload.
    """

    def __init__(self, source: BinaryIO, offset: int, size: int) -> None:
        self._source = source
        self._offset = offset
        self._size = size
        self._position = 0

    def read(self, size: int = -1, /) -> bytes:
        left = self._size - self._position
        wanted = left if size < 0 else min(size, left)
        if wanted <= 0:
            return b""
        self._source.seek(self._offset + self._position)
        block = self._source.read(wanted)
        self._position += len(block)
        return block

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}[whence]
        self._position = max(0, base + offset)
        return self._position

    def tell(self) -> int:
        return self._position

    def blocks(self) -> Iterator[bytes]:
        while block := self.read(BLOCK_SIZE):
            yield block


def sha256_of(stream: StreamSlice) -> str:
    digest = hashlib.sha256()
    for block in stream.blocks():
        digest.update(block)
    return digest.hexdigest()
