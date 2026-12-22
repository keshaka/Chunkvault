import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.jobs import Maintenance
from app.api.main import Services, create_app
from app.api.streaming import parse_range
from app.backends.accounts import ConnectedAccounts
from app.backends.google_auth import TokenStore
from app.config import Settings
from app.core.backup import BACKUP_PREFIX
from app.core.crypto import generate_key
from app.core.vault import Vault
from app.observability import JsonFormatter, request_id
from tests.conftest import Accounts
from tests.fakes.fake_drive import FakeDriveBackend
from tests.unit.test_gdrive import make_credentials
from tests.unit.test_thumbnails import picture


@pytest.fixture
def accounts(tmp_path: Path) -> Accounts:
    limits = {"a": 400_000, "b": 500_000, "c": 600_000, "d": 900_000}
    return {name: FakeDriveBackend(tmp_path / name, limit) for name, limit in limits.items()}


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url,
        safety_margin=0,
        encryption_key=generate_key(),
        metadata_backup_hours=0,
    )


@pytest.fixture
def client(settings: Settings, accounts: Accounts) -> Iterator[TestClient]:
    app = create_app(settings, accounts)
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def upload(client: TestClient, data: bytes, name: str = "f.bin", **params: Any) -> dict[str, Any]:
    response = client.post("/files", params={"name": name, **params}, content=data)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


@pytest.mark.parametrize("encrypt", [False, True])
@pytest.mark.parametrize("size", [0, 100_000, 1_000_000])
def test_full_cycle(client: TestClient, accounts: Accounts, size: int, encrypt: bool) -> None:
    data = os.urandom(size)
    replicas = 1 if size > 500_000 else 2
    file = upload(client, data, "naïve file.mp4", encrypt=encrypt, replicas=replicas)
    assert (file["size"], file["copies"], file["encrypted"]) == (size, replicas, encrypt)
    assert file["created_at"].endswith("Z")
    assert (file["parts"] > 1) == (size > 500_000)
    assert sum(part["size"] for part in file["layout"]) == size

    url = f"/files/{file['id']}"
    assert client.get(url).json() == file
    view = client.get(f"{url}/view")
    assert view.content == data
    assert view.headers["content-type"] == "video/mp4"
    assert view.headers["content-length"] == str(size)
    assert view.headers["content-disposition"] == "inline; filename*=UTF-8''na%C3%AFve%20file.mp4"
    download = client.get(f"{url}/download")
    assert download.content == data
    assert download.headers["content-disposition"].startswith("attachment")

    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    assert all(account.object_ids() == [] for account in accounts.values())


def test_ranges(client: TestClient) -> None:
    data = os.urandom(1_000_000)
    url = f"/files/{upload(client, data, replicas=1)['id']}/view"

    def get(value: str, **headers: str) -> Any:
        return client.get(url, headers={"Range": value, **headers})

    middle = get("bytes=100-849999")
    assert middle.status_code == 206
    assert middle.content == data[100:850_000]
    assert middle.headers["content-range"] == "bytes 100-849999/1000000"
    assert get("bytes=999990-").content == data[-10:]
    assert get("bytes=-5").content == data[-5:]
    outside = get("bytes=1000000-")
    assert outside.status_code == 416
    assert outside.headers["content-range"] == "bytes */1000000"

    etag = middle.headers["etag"]
    assert get("bytes=0-0", **{"If-Range": etag}).status_code == 206
    assert get("bytes=0-0", **{"If-Range": '"old"'}).status_code == 200
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("bytes=0-", (0, 10)),
        ("bytes=2-5", (2, 6)),
        ("bytes=5-99", (5, 10)),
        ("bytes=-3", (7, 10)),
        ("bytes=-99", (0, 10)),
        ("bytes=5-2", None),
        ("bytes=0-1,4-5", None),
        ("bytes=-", None),
        ("items=0-1", None),
    ],
)
def test_parse_range(header: str | None, expected: tuple[int, int] | None) -> None:
    assert parse_range(header, 10) == expected


def test_list_search_and_filter(client: TestClient) -> None:
    for name in ("cat.jpg", "Cats.mp4", "100%.txt"):
        upload(client, b"x", name)

    def names(**params: Any) -> list[str]:
        return [item["name"] for item in client.get("/files", params=params).json()["items"]]

    assert names() == ["100%.txt", "Cats.mp4", "cat.jpg"]
    assert names(search="CAT") == ["Cats.mp4", "cat.jpg"]
    assert names(search="%") == ["100%.txt"]
    assert names(type="image") == ["cat.jpg"]
    assert names(type="video", search="dog") == []
    assert names(type=["image", "video"]) == ["Cats.mp4", "cat.jpg"]
    page = client.get("/files", params={"limit": 1, "offset": 1}).json()
    assert (page["total"], page["items"][0]["name"]) == (3, "Cats.mp4")


def test_upload_that_does_not_fit(client: TestClient) -> None:
    data = bytes(1_500_000)
    plan = client.get("/upload-plan", params={"size": len(data)}).json()
    assert plan == {"fits": False, "possible_replicas": 1, "parts": 0}
    refused = client.post("/files", params={"name": "f"}, content=data)
    assert refused.status_code == 507
    assert refused.json()["possible_replicas"] == 1
    assert client.get("/files").json()["total"] == 0
    file = upload(client, data, accept_fewer=True)
    assert (file["copies"], file["wanted_copies"]) == (1, 2)
    fits = client.get("/upload-plan", params={"size": 10}).json()
    assert fits == {"fits": True, "possible_replicas": 2, "parts": 1}


def test_invalid_uploads(client: TestClient) -> None:
    assert client.post("/files", content=b"x").status_code == 422
    for bad in ("", "a\nb", "/"):
        assert client.post("/files", params={"name": bad}, content=b"x").status_code == 422
    assert upload(client, b"x", "C:\\dir\\pic.png")["name"] == "pic.png"


def test_encryption_needs_a_key(settings: Settings, accounts: Accounts) -> None:
    settings.encryption_key = None
    with TestClient(create_app(settings, accounts), base_url="http://localhost") as client:
        assert client.get("/upload-defaults").json()["can_encrypt"] is False
        refused = client.post("/files", params={"name": "f", "encrypt": True}, content=b"x")
        assert refused.status_code == 400
        assert "generate-key" in refused.json()["detail"]


def test_upload_progress(client: TestClient, accounts: Accounts) -> None:
    reached, release = threading.Event(), threading.Event()
    original = accounts["b"].put

    def slow_put(*args: Any) -> str:
        reached.set()
        assert release.wait(10)
        return original(*args)

    accounts["b"].put = slow_put  # type: ignore[method-assign, assignment]
    params = {"upload_id": "upload-0001"}
    worker = threading.Thread(target=upload, args=(client, bytes(1000)), kwargs=params)
    worker.start()
    assert reached.wait(10)
    progress = client.get("/uploads/upload-0001").json()
    release.set()
    worker.join()
    assert (progress["state"], progress["done"], progress["total"]) == ("storing", 1000, 2000)
    assert client.get("/uploads/upload-0001").json()["state"] == "done"
    assert client.get("/uploads/upload-0002").status_code == 404


def test_background_upload(client: TestClient) -> None:
    def send(upload_id: str, data: bytes) -> dict[str, Any]:
        params: dict[str, Any] = {"name": "photo.jpg", "upload_id": upload_id, "background": True}
        response = client.post("/files", params=params, content=data)
        assert (response.status_code, response.json()["state"]) == (202, "storing")
        url = f"/uploads/{upload_id}"
        wait_for(lambda: client.get(url).json()["state"] != "storing")
        result: dict[str, Any] = client.get(url).json()
        return result

    done = send("background-1", picture())
    assert done["state"] == "done"
    assert client.get(f"/files/{done['file_id']}").json()["has_thumbnail"]

    failed = send("background-2", bytes(1_500_000))
    assert (failed["state"], failed["possible_replicas"]) == ("failed", 1)
    assert "possible" in failed["error"] or "space" in failed["error"]

    params: dict[str, Any] = {"name": "f", "background": True}
    assert client.post("/files", params=params, content=b"x").status_code == 422


def test_parallel_requests(client: TestClient, accounts: Accounts) -> None:
    contents = {f"{i}.bin": os.urandom(5_000 + i) for i in range(16)}

    def round_trip(name: str) -> bool:
        file = upload(client, contents[name], name)
        return client.get(f"/files/{file['id']}/view").content == contents[name]

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(round_trip, contents))
    assert client.get("/files").json()["total"] == 16
    assert sum(len(account.object_ids()) for account in accounts.values()) == 32


def test_crash_is_reported_with_the_request_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(Vault, "search", lambda *_: 1 / 0)
    response = client.get("/files", headers={"X-Request-ID": "crash-1"})
    assert response.status_code == 500
    assert response.headers["x-request-id"] == "crash-1"
    assert response.json() == {"detail": "internal error"}
    assert any(record.exc_info for record in caplog.records if record.message == "request failed")


def test_thumbnails(client: TestClient) -> None:
    file = upload(client, picture(), "photo.jpg")
    assert file["has_thumbnail"]
    thumb = client.get(f"/files/{file['id']}/thumb")
    assert thumb.headers["content-type"] == "image/webp"
    assert thumb.content[8:12] == b"WEBP"

    broken = upload(client, b"not a picture", "broken.jpg")
    assert not broken["has_thumbnail"]
    assert client.get(f"/files/{broken['id']}/thumb").status_code == 404


def test_unreadable_file_is_an_error_not_a_broken_reply(
    client: TestClient, accounts: Accounts
) -> None:
    file = upload(client, b"data")
    for account in accounts.values():
        account.available = False
    response = client.get(f"/files/{file['id']}/view")
    assert response.status_code == 502
    assert "no intact copy" in response.json()["detail"]
    assert client.get("/health").status_code == 200


def test_outage_and_repair(client: TestClient, accounts: Accounts) -> None:
    data = os.urandom(50_000)
    file = upload(client, data)
    accounts[file["accounts"][0]].available = False
    assert client.get(f"/files/{file['id']}/view").content == data
    assert client.get("/repair").json()["state"] == "idle"
    assert client.post("/repair").status_code == 202
    wait_for(lambda: client.get("/repair").json()["state"] != "running")
    result = client.get("/repair").json()
    assert (result["state"], result["copies_created"]) == ("done", 1)
    assert file["accounts"][0] not in client.get(f"/files/{file['id']}").json()["accounts"]


def test_accounts_and_metrics(client: TestClient, accounts: Accounts) -> None:
    upload(client, bytes(1000), encrypt=False)
    accounts["a"].available = False
    listed = {item["name"]: item for item in client.get("/accounts?refresh=true").json()}
    assert not listed["a"]["healthy"]
    assert (listed["b"]["used_bytes"], listed["b"]["free_bytes"]) == (1000, 499_000)
    assert client.get("/health").json() == {"status": "ok", "healthy_accounts": 3}

    client.get("/nothing")
    metrics = client.get("/metrics").text
    for line in (
        'chunkvault_account_healthy{account="a"} 0.0',
        'chunkvault_account_free_bytes{account="b"} 499000.0',
        'chunkvault_account_stored_bytes{account="b"} 1000.0',
        'chunkvault_files{layout="whole"} 1.0',
        "chunkvault_under_replicated_segments 1.0",
        'route="/files",status="201"',
        'route="unmatched",status="404"',
        "chunkvault_upload_seconds_count",
    ):
        assert line in metrics


def test_other_websites_are_kept_out(client: TestClient) -> None:
    cross_site = {"Sec-Fetch-Site": "cross-site"}
    assert client.post("/repair", headers=cross_site).status_code == 403
    refused = client.post("/files", params={"name": "f"}, content=b"x", headers=cross_site)
    assert refused.status_code == 403
    assert client.get("/files", headers={"Host": "evil.example"}).status_code == 400

    page = upload(client, b"<script>", "page.html")
    view = client.get(f"/files/{page['id']}/view")
    assert view.headers["content-security-policy"] == "sandbox"
    assert view.headers["x-content-type-options"] == "nosniff"


def test_request_ids_and_json_logs(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    given = client.get("/files?search=private", headers={"X-Request-ID": "abc-1"})
    assert given.headers["x-request-id"] == "abc-1"
    replaced = client.get("/files", headers={"X-Request-ID": "bad id"})
    assert len(replaced.headers["x-request-id"]) == 32

    record = next(r for r in caplog.records if r.name == "app.observability")
    token = request_id.set("abc-1")
    entry = json.loads(JsonFormatter().format(record))
    request_id.reset(token)
    assert entry["request_id"] == "abc-1"
    assert (entry["path"], entry["status"], entry["level"]) == ("/files", 200, "info")
    assert "private" not in json.dumps(entry)


def test_scheduled_backup(settings: Settings, accounts: Accounts, tmp_path: Path) -> None:
    settings.metadata_backup_hours = 24
    services = Services(settings, accounts)
    maintenance = services.maintenance

    def backups() -> int:
        objects = [item for backend in accounts.values() for item in backend.list_objects()]
        return sum(item.name.startswith(BACKUP_PREFIX) for item in objects)

    now = datetime.now(UTC)
    maintenance.run_once(now)
    assert backups() == 0  # an empty index is never backed up

    path = tmp_path / "f"
    path.write_bytes(b"x")
    with path.open("rb") as source:
        services.vault.upload(source, "f", 1)
    maintenance.run_once(now + timedelta(hours=25))
    assert backups() == 2
    maintenance.run_once(now + timedelta(hours=26))
    assert backups() == 2
    maintenance.run_once(now + timedelta(hours=51))
    assert backups() == 2  # nothing changed

    # After a restart the time of the last backup is found in Drive.
    restarted = Maintenance(services.vault, settings)
    restarted.run_once(now + timedelta(hours=1))
    assert backups() == 2
    restarted.run_once(now + timedelta(hours=25))
    assert backups() == 4
    services.engine.dispose()


def test_accounts_connected_later_are_noticed(tmp_path: Path) -> None:
    tokens = TokenStore(tmp_path / "tokens")
    connected = ConnectedAccounts(tokens, lambda name: FakeDriveBackend(tmp_path / name, 10))
    assert len(connected) == 0
    tokens.save("a", make_credentials())
    connected.refresh()
    first = connected["a"]
    connected.refresh()
    assert connected["a"] is first
    tokens.remove("a")
    connected.refresh()
    assert list(connected) == []
