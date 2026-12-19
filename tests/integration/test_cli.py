import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import main
from tests.conftest import Accounts

runner = CliRunner()


@pytest.fixture(autouse=True)
def cli_environment(tmp_path: Path, accounts: Accounts, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHUNKVAULT_CONFIG", str(tmp_path / "none.yaml"))
    monkeypatch.setenv("CHUNKVAULT_DATABASE_URL", f"sqlite:///{tmp_path.as_posix()}/cli.db")
    monkeypatch.setenv("CHUNKVAULT_SAFETY_MARGIN", "0")
    monkeypatch.setattr(main, "load_backends", lambda _settings: accounts)


@pytest.fixture
def interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "is_interactive", lambda: True)


def run(*args: str, answers: str = "", code: int = 0) -> str:
    result = runner.invoke(main.app, list(args), input=answers)
    assert result.exit_code == code, result.output
    return result.output


def make_file(tmp_path: Path, size: int) -> Path:
    path = tmp_path / "file.bin"
    path.write_bytes(os.urandom(size))
    return path


def test_full_cycle(tmp_path: Path) -> None:
    path = make_file(tmp_path, 50_000)
    assert "whole, 2 of 2 copies" in run("upload", str(path))
    assert "file.bin" in run("list")
    assert "1 whole, 0 split" in run("status")

    target = tmp_path / "copy.bin"
    run("download", "file.bin", "-o", str(target))
    assert target.read_bytes() == path.read_bytes()
    assert "already exists" in run("download", "file.bin", "-o", str(target), code=1)

    run("delete", "file.bin", "--yes")
    assert "no such file" in run("download", "file.bin", code=1)


@pytest.mark.usefixtures("interactive")
@pytest.mark.parametrize(("answer", "copies"), [("y\n", "2 of 2"), ("n\n", "1 of 1")])
def test_asks_whether_to_replicate(tmp_path: Path, answer: str, copies: str) -> None:
    output = run("upload", str(make_file(tmp_path, 100)), answers=answer)
    assert "Replicate this file" in output
    assert f"{copies} copies" in output


@pytest.mark.usefixtures("interactive")
def test_asks_before_storing_fewer_copies(tmp_path: Path) -> None:
    path = str(make_file(tmp_path, 400_000))
    declined = run("upload", path, answers="y\nn\n", code=1)
    assert "not enough space for 2 copies" in declined
    assert "0 whole, 0 split" in run("status")
    assert "1 of 2 copies" in run("upload", path, answers="y\ny\n")


def test_scripts_must_opt_in_to_fewer_copies(tmp_path: Path) -> None:
    path = str(make_file(tmp_path, 400_000))
    assert "nothing was stored" in run("upload", path, code=1)
    assert "1 of 2 copies" in run("upload", path, "--accept-fewer")


def test_upload_larger_than_the_pool(tmp_path: Path) -> None:
    path = str(make_file(tmp_path, 700_000))
    assert "does not fit" in run("upload", path, "--accept-fewer", code=1)


def test_failed_download_leaves_no_file(tmp_path: Path, accounts: Accounts) -> None:
    run("upload", str(make_file(tmp_path, 100)))
    for account in accounts.values():
        account.available = False
    folder = tmp_path / "out"
    folder.mkdir()
    assert "no intact copy" in run("download", "file.bin", "-o", str(folder), code=1)
    assert list(folder.iterdir()) == []
