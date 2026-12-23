"""Connecting accounts through the API, with Google's sign-in and Drive simulated."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient

from app import bootstrap
from app.api import sign_in
from app.api.main import create_app
from app.backends.base import StorageBackend
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import SCOPES, TokenStore
from app.config import Settings
from tests.fakes.fake_drive_api import FakeDriveApi

ORIGIN = "http://localhost:8088"
CLIENT = {
    "installed": {
        "client_id": "client",
        "client_secret": "not-a-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
}


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeDriveApi]:
    """Simulated Google accounts by the name they are connected under."""
    apis = {name: FakeDriveApi(f"{name}@example.com", 1_000_000) for name in ("a", "b")}

    def backend(name: str, tokens: TokenStore, folder: str, **options: object) -> StorageBackend:
        factory: Callable[[], FakeDriveApi] = lambda: apis[name]  # noqa: E731
        return GoogleDriveBackend(
            name, tokens, folder, http_factory=factory, sleep=lambda _: None, **options  # type: ignore[arg-type]
        )

    monkeypatch.setattr(bootstrap, "GoogleDriveBackend", backend)
    return apis


@pytest.fixture
def exchanges(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, list[str]]]:
    """What was sent to Google to turn a code into tokens. The code "bad" is refused."""
    sent: list[dict[str, list[str]]] = []

    def send(_: object, request: requests.PreparedRequest, **_options: object) -> requests.Response:
        assert request.url == CLIENT["installed"]["token_uri"]
        form = parse_qs(str(request.body))
        sent.append(form)
        tokens = {"access_token": "good-token", "refresh_token": "refresh", "expires_in": 3600}
        good = form["code"] == ["good"]
        response = requests.Response()
        response.status_code = 200 if good else 400
        body = {**tokens, "scope": SCOPES[0]} if good else {"error": "invalid_grant"}
        response._content = json.dumps(body).encode()
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return sent


@pytest.fixture
def client(
    database_url: str, google: dict[str, FakeDriveApi], exchanges: list[dict[str, list[str]]]
) -> Iterator[TestClient]:
    Path("credentials.json").write_text(json.dumps(CLIENT))
    settings = Settings(database_url=database_url, safety_margin=0)
    app = create_app(settings, bootstrap.load_backends(settings))
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def start(client: TestClient, name: str, origin: str = ORIGIN) -> dict[str, list[str]]:
    response = client.post(f"/accounts/{name}/sign-in", params={"origin": origin})
    assert response.status_code == 200, response.text
    address = urlsplit(response.json()["url"])
    assert address.netloc == "accounts.google.com"
    return parse_qs(address.query)


def connect(client: TestClient, name: str) -> str:
    query = start(client, name)
    response = client.get("/sign-in", params={"state": query["state"][0], "code": "good"})
    return response.text


def test_connects_an_account(
    client: TestClient, exchanges: list[dict[str, list[str]]], google: dict[str, FakeDriveApi]
) -> None:
    query = start(client, "a")
    assert query["redirect_uri"] == [f"{ORIGIN}/api/sign-in"]
    assert query["scope"] == SCOPES
    assert query["access_type"] == ["offline"]

    params = {"state": query["state"][0], "code": "good"}
    # The browser comes from Google's site, which must not be mistaken for an attack.
    response = client.get("/sign-in", params=params, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 200
    assert "a@example.com is now connected as a" in response.text
    assert exchanges[0]["code_verifier"]
    assert exchanges[0]["redirect_uri"] == query["redirect_uri"]

    [account] = client.get("/accounts").json()
    assert (account["name"], account["email"]) == ("a", "a@example.com")
    assert account["connected"] and account["healthy"]
    upload = client.post("/files", params={"name": "f", "replicas": 1}, content=b"data")
    assert upload.status_code == 201
    assert len(google["a"].objects()) == 1

    assert client.get("/sign-in", params=params).status_code == 400  # works only once


def test_renews_an_expired_sign_in(client: TestClient, google: dict[str, FakeDriveApi]) -> None:
    connect(client, "a")
    google["a"].access_token = "newer"
    google["a"].refresh_works = False
    [account] = client.get("/accounts", params={"refresh": True}).json()
    assert not account["healthy"]

    google["a"].access_token = "good-token"
    google["a"].refresh_works = True
    assert "is now connected" in connect(client, "a")
    [account] = client.get("/accounts").json()
    assert account["healthy"]


def test_a_renewed_account_gets_a_new_backend(client: TestClient) -> None:
    connect(client, "a")
    connect(client, "b")
    backends = client.app.state.services.vault.backends  # type: ignore[attr-defined]
    old = dict(backends)
    connect(client, "a")
    assert backends["a"] is not old["a"]
    assert backends["b"] is old["b"]


def test_one_google_account_has_one_name(
    client: TestClient, google: dict[str, FakeDriveApi]
) -> None:
    connect(client, "a")
    google["b"].email = "a@example.com"
    assert "already connected as a. You can" in connect(client, "b")
    google["a"].email = "other@example.com"
    assert "belongs to a@example.com" in connect(client, "a")
    assert TokenStore(Path("tokens")).names() == ["a"]


def test_answers_that_do_not_fit_are_refused(
    client: TestClient, exchanges: list[dict[str, list[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    made_up = client.get("/sign-in", params={"state": "made-up", "code": "good"})
    assert made_up.status_code == 400
    assert "expired or was already used" in made_up.text

    state = start(client, "a")["state"][0]
    refused = client.get("/sign-in", params={"state": state, "error": "<b>access_denied"})
    assert refused.status_code == 400
    assert "&lt;b&gt;access_denied" in refused.text
    assert not exchanges

    state = start(client, "a")["state"][0]
    failed = client.get("/sign-in", params={"state": state, "code": "bad"})
    assert "the sign-in failed" in failed.text

    state = start(client, "a")["state"][0]
    monkeypatch.setattr(sign_in, "SIGN_IN_SECONDS", 0)
    assert "expired" in client.get("/sign-in", params={"state": state, "code": "good"}).text
    assert client.get("/accounts").json() == []


def test_only_a_few_sign_ins_can_wait(client: TestClient) -> None:
    first = start(client, "a")["state"][0]
    for _ in range(sign_in.MAX_PENDING):
        start(client, "a")
    assert client.get("/sign-in", params={"state": first, "code": "good"}).status_code == 400


@pytest.mark.parametrize(
    ("name", "origin", "message"),
    [
        ("..a", ORIGIN, "account names"),
        ("a", "https://evil.example", "http://localhost"),
        ("a", "http://localhost.evil.example", "http://localhost"),
        ("a", "http://localhost:80@evil.example", "http://localhost"),
    ],
)
def test_unsuitable_requests(client: TestClient, name: str, origin: str, message: str) -> None:
    response = client.post(f"/accounts/{name}/sign-in", params={"origin": origin})
    assert response.status_code == 409
    assert message in response.json()["detail"]


def test_needs_a_google_client(client: TestClient) -> None:
    url = f"/accounts/a/sign-in?origin={ORIGIN}"
    Path("credentials.json").write_text("{}")
    assert "not a Google client file" in client.post(url).json()["detail"]
    Path("credentials.json").unlink()
    assert "missing on the server" in client.post(url).json()["detail"]


def test_other_websites_cannot_start_a_sign_in(client: TestClient) -> None:
    headers = {"Sec-Fetch-Site": "cross-site"}
    response = client.post(f"/accounts/a/sign-in?origin={ORIGIN}", headers=headers)
    assert response.status_code == 403


def test_simulated_accounts_cannot_be_extended(database_url: str) -> None:
    Path("credentials.json").write_text(json.dumps(CLIENT))
    app = create_app(Settings(database_url=database_url), {})
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post(f"/accounts/a/sign-in?origin={ORIGIN}")
    assert "simulated accounts" in response.json()["detail"]
