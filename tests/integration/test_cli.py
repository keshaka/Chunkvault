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
@pytest.mark.parametrize(("answer", "copies"), [("y\nn\n", "2 of 2"), ("n\nn\n", "1 of 1")])
def test_asks_whether_to_replicate(tmp_path: Path, answer: str, copies: str) -> None:
    output = run("upload", str(make_file(tmp_path, 100)), answers=answer)
    assert "Replicate this file" in output
    assert f"{copies} copies" in output


@pytest.mark.usefixtures("interactive")
def test_asks_before_storing_fewer_copies(tmp_path: Path) -> None:
    path = str(make_file(tmp_path, 400_000))
    declined = run("upload", path, answers="y\nn\nn\n", code=1)
    assert "not enough space for 2 copies" in declined
    assert "0 whole, 0 split" in run("status")
    assert "1 of 2 copies" in run("upload", path, answers="y\nn\ny\n")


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


@pytest.mark.usefixtures("interactive")
def test_encryption_question_key_setup_and_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_file(tmp_path, 1000)
    Path(".env").write_text("CHUNKVAULT_REPLICATION_FACTOR=1")  # no newline at the end
    assert "generate-key" in run("upload", str(path), answers="y\n", code=1)
    run("generate-key")
    assert "already set" in run("generate-key", code=1)

    assert "encrypted, 1 of 1" in run("upload", str(path), answers="y\n")
    run("download", "file.bin", "-o", "copy.bin")
    assert Path("copy.bin").read_bytes() == path.read_bytes()

    assert "encrypted," not in run("upload", str(path), answers="\n")
    monkeypatch.setenv("CHUNKVAULT_ENCRYPT_BY_DEFAULT", "true")
    assert "encrypted," in run("upload", str(path), answers="\n")


def test_repair_cleanup_and_backup_commands(tmp_path: Path, accounts: Accounts) -> None:
    run("generate-key")
    run("upload", str(make_file(tmp_path, 1000)))
    run("backup-metadata")

    accounts["small"].available = False
    assert "1 file(s) have too few" in run("status")
    assert "Copies created: 1" in run("repair")
    accounts["small"].available = True
    assert "No orphans" in run("cleanup-orphans")
    assert "Aborted" in run("cleanup-orphans", "--min-age-hours", "0", answers="n\n", code=1)
    assert "Deleted 1 of 1" in run("cleanup-orphans", "--min-age-hours", "0", "--yes")

    assert "--force" in run("restore-metadata", code=1)
    (tmp_path / "cli.db").unlink()
    assert "Restored 1 file(s)" in run("restore-metadata")
    # The restored index predates the repair, but repairing again brings it up to date.
    run("repair")
    run("download", "file.bin", "-o", "copy.bin")


def test_repair_exits_with_an_error_when_incomplete(tmp_path: Path, accounts: Accounts) -> None:
    run("upload", str(make_file(tmp_path, 1000)), "--replicas", "3")
    accounts["small"].available = False
    assert "Still short of copies" in run("repair", code=1)


def test_striped_upload(tmp_path: Path) -> None:
    output = run("upload", str(make_file(tmp_path, 100)), "--strategy", "striped")
    assert "whole" in output


def test_file_changing_during_upload_is_rejected(tmp_path: Path, accounts: Accounts) -> None:
    path = make_file(tmp_path, 1000)
    original = accounts["small"].put

    def put_and_touch(*args: object) -> str:
        os.utime(path, (1, 1))
        return original(*args)  # type: ignore[arg-type]

    accounts["small"].put = put_and_touch  # type: ignore[method-assign, assignment]
    assert "changed while" in run("upload", str(path), code=1)
    assert "0 whole" in run("status")


def test_invalid_configuration_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHUNKVAULT_REPLICATION_FACTOR", "zero")
    assert "replication_factor" in run("list", code=1)
