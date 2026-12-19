import io
from pathlib import Path

import pytest

from app.backends.base import (
    BackendError,
    BackendUnavailableError,
    ByteRange,
    ObjectNotFoundError,
    QuotaExceededError,
    RateLimitError,
)
from tests.fakes.fake_drive import FakeDriveBackend


@pytest.fixture
def drive(tmp_path: Path) -> FakeDriveBackend:
    return FakeDriveBackend(tmp_path / "drive", limit=100)


def test_round_trip_range_and_quota(drive: FakeDriveBackend) -> None:
    remote_id = drive.put("x", io.BytesIO(b"0123456789"), 10)
    assert b"".join(drive.get(remote_id)) == b"0123456789"
    assert b"".join(drive.get(remote_id, ByteRange(2, 4))) == b"234"
    assert drive.free_space() == 90
    drive.delete(remote_id)
    assert drive.free_space() == 100
    with pytest.raises(ObjectNotFoundError):
        drive.get(remote_id)


def test_quota_exceeded(drive: FakeDriveBackend) -> None:
    with pytest.raises(QuotaExceededError):
        drive.put("x", io.BytesIO(bytes(101)), 101)


def test_short_stream_leaves_nothing_behind(drive: FakeDriveBackend) -> None:
    with pytest.raises(BackendError):
        drive.put("x", io.BytesIO(b"abc"), 10)
    assert drive.object_ids() == []


def test_injected_failures(drive: FakeDriveBackend) -> None:
    drive.fail_next(RateLimitError("429"))
    with pytest.raises(RateLimitError):
        drive.put("x", io.BytesIO(b"a"), 1)
    drive.put("x", io.BytesIO(b"a"), 1)
    drive.available = False
    assert not drive.health_check()
    with pytest.raises(BackendUnavailableError):
        drive.free_space()


@pytest.mark.parametrize(("start", "end"), [(-1, 2), (3, 2)])
def test_invalid_range(start: int, end: int) -> None:
    with pytest.raises(ValueError):
        ByteRange(start, end)
