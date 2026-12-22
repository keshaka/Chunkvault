"""Client-side encryption with AES-256-GCM.

Data is encrypted in independent 64 KiB blocks, so any part of a file can be decrypted
without reading what comes before it. Every segment has its own key, derived from the
master key and the segment's random ID. Block numbers are therefore safe as nonces: a
key and nonce pair is only ever used for one block of one segment. Swapped, reordered or
altered blocks fail authentication.
"""

import base64
import binascii
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.backends.base import ReadableStream

BLOCK_SIZE = 64 * 1024
TAG_SIZE = 16
SEALED_BLOCK_SIZE = BLOCK_SIZE + TAG_SIZE


class DecryptionError(Exception):
    """The key is wrong or the data was altered."""


def generate_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def parse_key(text: str) -> bytes:
    try:
        key = base64.b64decode(text, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != 32:
        raise ValueError("the encryption key must be 32 bytes in base64; use generate-key")
    return key


def encrypted_size(size: int) -> int:
    blocks = -(-size // BLOCK_SIZE)
    return size + blocks * TAG_SIZE


def plain_capacity(space: int) -> int:
    """How much data surely fits in `space` once encrypted, even in many segments."""
    return max(0, space - space // 2048 - 1024)


def _cipher(master_key: bytes, context: str) -> AESGCM:
    info = b"chunkvault " + context.encode()
    return AESGCM(HKDF(SHA256(), length=32, salt=None, info=info).derive(master_key))


def _nonce(block: int) -> bytes:
    return block.to_bytes(12, "big")


class EncryptedStream:
    """Presents a seekable plain stream as a seekable encrypted one."""

    def __init__(self, source: ReadableStream, size: int, master_key: bytes, context: str) -> None:
        self.size = encrypted_size(size)
        self._source = source
        self._cipher = _cipher(master_key, context)
        self._position = 0
        self._block = (-1, b"")

    def read(self, size: int = -1, /) -> bytes:
        left = max(0, self.size - self._position)
        wanted = left if size < 0 else min(size, left)
        parts = []
        while wanted:
            index, skip = divmod(self._position, SEALED_BLOCK_SIZE)
            part = self._sealed(index)[skip : skip + wanted]
            if not part:  # the source is shorter than announced
                break
            parts.append(part)
            self._position += len(part)
            wanted -= len(part)
        return b"".join(parts)

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self.size}[whence]
        self._position = max(0, base + offset)
        return self._position

    def tell(self) -> int:
        return self._position

    def _sealed(self, index: int) -> bytes:
        if self._block[0] != index:
            self._source.seek(index * BLOCK_SIZE)
            plain = self._source.read(BLOCK_SIZE)
            self._block = (index, self._cipher.encrypt(_nonce(index), plain, None))
        return self._block[1]


class Decryptor:
    """Decrypts data fed in pieces of any size, starting at a block boundary."""

    def __init__(self, master_key: bytes, context: str, first_block: int = 0) -> None:
        self._cipher = _cipher(master_key, context)
        self._index = first_block
        self._buffer = bytearray()

    def feed(self, data: bytes) -> bytes:
        self._buffer += data
        end = len(self._buffer) // SEALED_BLOCK_SIZE * SEALED_BLOCK_SIZE
        parts = [
            self._open(bytes(self._buffer[start : start + SEALED_BLOCK_SIZE]))
            for start in range(0, end, SEALED_BLOCK_SIZE)
        ]
        del self._buffer[:end]
        return b"".join(parts)

    def finish(self) -> bytes:
        return self._open(bytes(self._buffer)) if self._buffer else b""

    def _open(self, sealed: bytes) -> bytes:
        try:
            plain = self._cipher.decrypt(_nonce(self._index), sealed, None)
        except (InvalidTag, ValueError) as error:
            raise DecryptionError("wrong key or altered data") from error
        self._index += 1
        return plain
