import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from google.oauth2.credentials import Credentials

from app.backends.base import (
    AuthError,
    BackendError,
    BackendUnavailableError,
    ByteRange,
    ObjectNotFoundError,
    QuotaExceededError,
    RateLimitError,
)
from app.backends.gdrive import CHUNK_SIZE, MIB, UNLIMITED, GoogleDriveBackend
from app.backends.google_auth import SCOPES, TokenStore
from tests.fakes.fake_drive_api import FakeDriveApi, Reply, api_error


def make_credentials(token: str = "good-token", expires_in: int = 3600) -> Credentials:
    return Credentials(  # type: ignore[no-untyped-call]
        token=token,
        refresh_token="refresh",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="client",
        client_secret="secret",
        scopes=SCOPES,
        expiry=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=expires_in),
    )


@pytest.fixture
def api() -> FakeDriveApi:
    return FakeDriveApi()


@pytest.fixture
def tokens(tmp_path: Path) -> TokenStore:
    store = TokenStore(tmp_path / "tokens")
    store.save("acc", make_credentials())
    return store


@pytest.fixture
def delays() -> list[float]:
    return []


@pytest.fixture
def drive(api: FakeDriveApi, tokens: TokenStore, delays: list[float]) -> GoogleDriveBackend:
    return GoogleDriveBackend(
        "acc", tokens, "chunkvault-data", http_factory=lambda: api, sleep=delays.append
    )


def put(drive: GoogleDriveBackend, data: bytes) -> str:
    return drive.put("object", io.BytesIO(data), len(data))


def read(drive: GoogleDriveBackend, remote_id: str, byte_range: ByteRange | None = None) -> bytes:
    return b"".join(drive.get(remote_id, byte_range))


@pytest.mark.parametrize("size", [0, 1, 1000, 5 * MIB, 5 * MIB + 1, CHUNK_SIZE, 2 * CHUNK_SIZE + 7])
def test_round_trip(drive: GoogleDriveBackend, api: FakeDriveApi, size: int) -> None:
    data = os.urandom(size)
    assert read(drive, put(drive, data)) == data
    resumable = any("uploadType=resumable" in uri for _, uri in api.requests)
    assert resumable == (size > 5 * MIB)


def test_put_takes_only_the_given_size_from_the_current_position(
    drive: GoogleDriveBackend,
) -> None:
    stream = io.BytesIO(b"skip-wanted-rest")
    stream.seek(5)
    assert read(drive, drive.put("object", stream, 6)) == b"wanted"


@pytest.mark.parametrize(
    ("start", "end"),
    [(0, 0), (10, 99), (CHUNK_SIZE - 1, CHUNK_SIZE), (5, 2 * CHUNK_SIZE), (CHUNK_SIZE, 10**9)],
)
def test_range_reads(drive: GoogleDriveBackend, start: int, end: int) -> None:
    data = os.urandom(2 * CHUNK_SIZE + 100)
    assert read(drive, put(drive, data), ByteRange(start, end)) == data[start : end + 1]


def test_objects_share_one_folder(drive: GoogleDriveBackend, api: FakeDriveApi) -> None:
    put(drive, b"a")
    put(drive, b"b")
    (folder,) = api.folders()
    assert folder.metadata["name"] == "chunkvault-data"
    parents = {tuple(file.metadata["parents"]) for file in api.objects()}
    assert len(parents) == 1


def test_existing_folder_with_quotes_is_reused(api: FakeDriveApi, tokens: TokenStore) -> None:
    for _ in range(2):
        put(GoogleDriveBackend("acc", tokens, r"it's \ mine", http_factory=lambda: api), b"a")
    assert len(api.folders()) == 1


def test_deleted_folder_is_recreated_on_the_next_upload(
    drive: GoogleDriveBackend, api: FakeDriveApi
) -> None:
    put(drive, b"a")
    api.files.clear()
    with pytest.raises(BackendUnavailableError):
        put(drive, b"b")
    assert read(drive, put(drive, b"c")) == b"c"


def test_upload_resumes_after_a_dropped_connection(
    drive: GoogleDriveBackend, api: FakeDriveApi
) -> None:
    data = os.urandom(CHUNK_SIZE + 1000)
    api.partial_chunk = 256 * 1024
    assert read(drive, put(drive, data)) == data
    starts = [uri for _, uri in api.requests if "uploadType=resumable" in uri]
    assert len(starts) == 1


def test_expired_upload_session(drive: GoogleDriveBackend, api: FakeDriveApi) -> None:
    api.fail("upload_id", api_error(404, "notFound"))
    with pytest.raises(BackendUnavailableError):
        put(drive, bytes(6 * MIB))


def test_list_objects_follows_pages(drive: GoogleDriveBackend, api: FakeDriveApi) -> None:
    assert list(drive.list_objects()) == []
    api.page_size = 2
    ids = {put(drive, bytes(size)) for size in range(5)}
    objects = list(drive.list_objects())
    assert {item.id for item in objects} == ids
    assert sorted(item.size for item in objects) == [0, 1, 2, 3, 4]
    assert objects[0].name == "object"
    assert objects[0].created == datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=UTC)


def test_quota_and_email(drive: GoogleDriveBackend, api: FakeDriveApi) -> None:
    api.limit = 1000
    put(drive, bytes(300))
    assert drive.free_space() == 700
    assert drive.email() == "me@example.com"
    api.limit = None
    assert drive.quota().limit == UNLIMITED


def test_delete_and_missing_objects(drive: GoogleDriveBackend, api: FakeDriveApi) -> None:
    remote_id = put(drive, b"a")
    drive.delete(remote_id)
    assert api.objects() == []
    with pytest.raises(ObjectNotFoundError):
        drive.delete(remote_id)
    with pytest.raises(ObjectNotFoundError):
        read(drive, remote_id)


@pytest.mark.parametrize(
    "failure",
    [
        api_error(429),
        api_error(403, "rateLimitExceeded"),
        api_error(403, "userRateLimitExceeded"),
        api_error(503, "backendError"),
        ConnectionResetError("reset"),
        TimeoutError("timed out"),
    ],
)
def test_temporary_failures_are_retried_with_growing_delays(
    drive: GoogleDriveBackend, api: FakeDriveApi, delays: list[float], failure: Reply | Exception
) -> None:
    api.fail("/about", failure, times=3)
    assert drive.health_check()
    assert len(delays) == 3
    for attempt, delay in enumerate(delays):
        assert 2**attempt / 2 <= delay <= 2**attempt


@pytest.mark.parametrize(
    ("failure", "expected", "retries"),
    [
        (api_error(429), RateLimitError, 4),
        (api_error(500), BackendUnavailableError, 4),
        (OSError("no network"), BackendUnavailableError, 4),
        (api_error(403, "storageQuotaExceeded"), QuotaExceededError, 0),
        (api_error(403, "dailyLimitExceeded"), QuotaExceededError, 0),
        (api_error(400, "badRequest"), BackendError, 0),
    ],
)
def test_lasting_failures_are_classified(
    drive: GoogleDriveBackend,
    api: FakeDriveApi,
    delays: list[float],
    failure: Reply | Exception,
    expected: type[BackendError],
    retries: int,
) -> None:
    api.fail("/about", failure, times=10)
    with pytest.raises(BackendError) as caught:
        drive.quota()
    assert type(caught.value) is expected
    assert len(delays) == retries
    assert not drive.health_check()


def test_expired_token_is_refreshed_and_saved(
    drive: GoogleDriveBackend, api: FakeDriveApi, tokens: TokenStore
) -> None:
    tokens.save("acc", make_credentials("old-token", expires_in=-10))
    api.access_token = "new-token"
    assert drive.health_check()
    assert tokens.load("acc").token == "new-token"


def test_revoked_access_asks_the_user_to_reconnect(
    drive: GoogleDriveBackend, api: FakeDriveApi, tokens: TokenStore, delays: list[float]
) -> None:
    tokens.save("acc", make_credentials("old-token", expires_in=-10))
    api.refresh_works = False
    with pytest.raises(AuthError, match="chunkvault connect-gdrive acc"):
        drive.quota()
    assert delays == []


@pytest.mark.parametrize("content", [None, "", "not json", "{}", "[]"])
def test_damaged_token_file(
    drive: GoogleDriveBackend, tokens: TokenStore, content: str | None
) -> None:
    tokens.remove("acc")
    if content is not None:
        tokens.path("acc").write_text(content)
    assert tokens.email("acc") is None
    with pytest.raises(AuthError):
        drive.quota()


def test_token_store(tokens: TokenStore) -> None:
    tokens.save("b", make_credentials().with_account("b@example.com"))  # type: ignore[no-untyped-call]
    assert tokens.names() == ["acc", "b"]
    assert tokens.email("b") == "b@example.com"
    assert json.loads(tokens.path("b").read_text())["refresh_token"] == "refresh"
    for bad in ("../evil", "", "a b", "a.b"):
        with pytest.raises(ValueError, match="account names"):
            tokens.path(bad)
