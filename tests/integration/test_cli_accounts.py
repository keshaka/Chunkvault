import os
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import bootstrap
from app.backends.base import StorageBackend
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import TokenStore
from app.cli import main
from app.config import Settings
from tests.fakes.fake_drive_api import FakeDriveApi
from tests.unit.test_gdrive import make_credentials

runner = CliRunner()


def run(*args: str, code: int = 0) -> str:
    result = runner.invoke(main.app, list(args), env={"COLUMNS": "200"})
    assert result.exit_code == code, result.output
    return result.output


@pytest.fixture(autouse=True)
def google(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeDriveApi]:
    """Simulated Google accounts by name. Signing in as a name uses its account."""
    monkeypatch.chdir(tmp_path)
    Path("credentials.json").write_text("{}")
    monkeypatch.setenv("CHUNKVAULT_SAFETY_MARGIN", "0")
    apis = {name: FakeDriveApi(f"{name}@example.com", 1_000_000) for name in ("a", "b", "c")}

    def backend(name: str, tokens: TokenStore, folder: str, **options: object) -> StorageBackend:
        factory: Callable[[], FakeDriveApi] = lambda: apis[name]  # noqa: E731
        return GoogleDriveBackend(
            name, tokens, folder, http_factory=factory, sleep=lambda _: None, **options  # type: ignore[arg-type]
        )

    monkeypatch.setattr(main, "GoogleDriveBackend", backend)
    monkeypatch.setattr(bootstrap, "GoogleDriveBackend", backend)
    monkeypatch.setattr(main, "sign_in", lambda *_args, **_options: make_credentials())
    return apis


def upload(size: int, *options: str) -> bytes:
    data = os.urandom(size)
    Path("file.bin").write_bytes(data)
    run("upload", "file.bin", *options)
    return data


def test_connect_and_use_accounts(google: dict[str, FakeDriveApi]) -> None:
    assert "Connected a@example.com as a" in run("connect-gdrive", "a")
    run("connect-gdrive", "b")
    data = upload(500_000)
    assert [len(api.objects()) for api in google.values()] == [1, 1, 0]
    run("download", "file.bin", "-o", "copy.bin")
    assert Path("copy.bin").read_bytes() == data
    assert "b@example.com" in run("accounts")


def test_failed_account_falls_back_to_another(google: dict[str, FakeDriveApi]) -> None:
    for name in google:
        run("connect-gdrive", name)
    google["a"].fail("/upload/", OSError("offline"), times=10)
    upload(1000)
    assert [len(api.objects()) for api in google.values()] == [0, 1, 1]


def test_same_google_account_cannot_be_connected_twice(google: dict[str, FakeDriveApi]) -> None:
    run("connect-gdrive", "a")
    google["b"].email = "a@example.com"
    assert "already connected as a" in run("connect-gdrive", "b", code=1)
    assert TokenStore(Path("tokens")).names() == ["a"]


def test_name_cannot_be_reused_for_another_account(google: dict[str, FakeDriveApi]) -> None:
    run("connect-gdrive", "a")
    google["a"].email = "other@example.com"
    assert "belongs to a@example.com" in run("connect-gdrive", "a", code=1)


def test_connect_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "account names" in run("connect-gdrive", "../x", code=1)

    def refuse(*_args: object, **_options: object) -> None:
        raise RuntimeError("access_denied")

    monkeypatch.setattr(main, "sign_in", refuse)
    assert "access_denied" in run("connect-gdrive", "a", code=1)
    Path("credentials.json").unlink()
    assert "Google Cloud setup" in run("connect-gdrive", "a", code=1)


def test_expired_sign_in_is_reported(google: dict[str, FakeDriveApi]) -> None:
    run("connect-gdrive", "a")
    TokenStore(Path("tokens")).save("a", make_credentials("old", expires_in=-10))
    google["a"].refresh_works = False
    assert "unavailable" in run("accounts")


def test_disconnect_protects_the_only_copy(google: dict[str, FakeDriveApi]) -> None:
    for name in ("a", "b"):
        run("connect-gdrive", name)
    google["b"].limit = 0
    data = upload(1000, "--replicas", "1")
    assert "Use --force" in run("disconnect-gdrive", "a", code=1)
    run("disconnect-gdrive", "b")
    assert "b@example.com" not in run("accounts")

    run("disconnect-gdrive", "a", "--force")
    assert "not connected" in run("accounts")
    run("connect-gdrive", "a")
    run("download", "file.bin", "-o", "copy.bin")
    assert Path("copy.bin").read_bytes() == data


def test_disconnect_moves_files_to_another_account() -> None:
    for name in ("a", "b"):
        run("connect-gdrive", name)
    data = upload(1000, "--replicas", "1")
    assert "Copies created: 1" in run("disconnect-gdrive", "a")
    assert "a@example.com" not in run("accounts")
    run("download", "file.bin", "-o", "copy.bin")
    assert Path("copy.bin").read_bytes() == data


def test_disconnect_with_a_replica_elsewhere() -> None:
    for name in ("a", "b"):
        run("connect-gdrive", name)
    data = upload(1000)
    run("disconnect-gdrive", "a")
    run("download", "file.bin", "-o", "copy.bin")
    assert Path("copy.bin").read_bytes() == data
    assert "is not connected" in run("disconnect-gdrive", "a", code=1)


def test_production_only_offers_google_accounts() -> None:
    run("connect-gdrive", "a")
    assert list(bootstrap.load_backends(Settings())) == ["a"]
