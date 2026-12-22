import io
import os

import pytest

from app.core.crypto import (
    BLOCK_SIZE,
    SEALED_BLOCK_SIZE,
    DecryptionError,
    Decryptor,
    EncryptedStream,
    encrypted_size,
    generate_key,
    parse_key,
    plain_capacity,
)

KEY = bytes(range(32))


def seal(data: bytes, context: str = "a") -> bytes:
    return EncryptedStream(io.BytesIO(data), len(data), KEY, context).read()


def unseal(data: bytes, key: bytes = KEY, context: str = "a") -> bytes:
    decryptor = Decryptor(key, context)
    return decryptor.feed(data) + decryptor.finish()


@pytest.mark.parametrize("size", [0, 1, BLOCK_SIZE - 1, BLOCK_SIZE, BLOCK_SIZE + 1, 200_000])
def test_round_trip(size: int) -> None:
    data = os.urandom(size)
    sealed = seal(data)
    assert len(sealed) == encrypted_size(size)
    assert unseal(sealed) == data
    if size > 100:
        assert data[:50] not in sealed


def test_stream_can_be_rewound_and_read_in_pieces() -> None:
    data = os.urandom(150_000)
    expected = seal(data)
    stream = EncryptedStream(io.BytesIO(data), len(data), KEY, "a")
    assert stream.seek(0, os.SEEK_END) == len(expected)
    stream.seek(70_000)
    assert stream.read(100) == expected[70_000:70_100]
    stream.seek(0)
    assert b"".join(iter(lambda: stream.read(7777), b"")) == expected


def test_blocks_can_be_decrypted_on_their_own() -> None:
    data = os.urandom(3 * BLOCK_SIZE)
    middle = seal(data)[SEALED_BLOCK_SIZE : 2 * SEALED_BLOCK_SIZE]
    assert Decryptor(KEY, "a", first_block=1).feed(middle) == data[BLOCK_SIZE : 2 * BLOCK_SIZE]


def test_wrong_key_context_order_and_tampering_are_detected() -> None:
    sealed = seal(os.urandom(2 * BLOCK_SIZE))
    swapped = sealed[SEALED_BLOCK_SIZE:] + sealed[:SEALED_BLOCK_SIZE]
    tampered = bytes([sealed[0] ^ 1]) + sealed[1:]
    with pytest.raises(DecryptionError):
        unseal(sealed, key=bytes(32))
    with pytest.raises(DecryptionError):
        unseal(sealed, context="b")
    for altered in (swapped, tampered, sealed[:-1], sealed[:5]):
        with pytest.raises(DecryptionError):
            unseal(altered)


def test_same_data_looks_different_in_each_segment() -> None:
    assert seal(b"same", "a") != seal(b"same", "b")


@pytest.mark.parametrize("space", [0, 1000, 10**5, 10**7, 10**10])
def test_plain_capacity_leaves_room_for_the_overhead(space: int) -> None:
    capacity = plain_capacity(space)
    assert capacity == 0 or encrypted_size(capacity) + 16 * 50 <= space


def test_keys() -> None:
    assert len(parse_key(generate_key())) == 32
    assert generate_key() != generate_key()
    for bad in ("", "short", "!" * 44, generate_key()[:-4]):
        with pytest.raises(ValueError, match="32 bytes"):
            parse_key(bad)
