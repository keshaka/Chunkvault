from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import MIB, Settings
from app.core.crypto import generate_key


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    monkeypatch.setenv("CHUNKVAULT_CONFIG", str(path))
    return path


def test_environment_overrides_yaml_overrides_defaults(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Settings().replication_factor == 2
    config.write_text("replication_factor: 3\nsafety_margin: 5MiB\n")
    assert Settings().replication_factor == 3
    assert Settings().safety_margin == 5 * MIB
    monkeypatch.setenv("CHUNKVAULT_REPLICATION_FACTOR", "4")
    assert Settings().replication_factor == 4


@pytest.mark.parametrize("text", ["replication_factor: 0", "unknown: 1", "safety_margin: -5"])
def test_rejects_invalid_config(config: Path, text: str) -> None:
    config.write_text(text)
    with pytest.raises(ValidationError):
        Settings()


def test_dotenv_file_is_read_and_may_hold_other_settings(config: Path) -> None:
    config.write_text("replication_factor: 3")
    Path(".env").write_text("POSTGRES_PASSWORD=x\nCHUNKVAULT_REPLICATION_FACTOR=5\n")
    assert Settings().replication_factor == 5


def test_encryption_key_is_checked_and_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    key = generate_key()
    monkeypatch.setenv("CHUNKVAULT_ENCRYPTION_KEY", key)
    assert len(Settings().key() or b"") == 32
    assert key not in repr(Settings())
    monkeypatch.setenv("CHUNKVAULT_ENCRYPTION_KEY", "my-bad-secret")
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert "my-bad-secret" not in str(caught.value)


def test_example_config_is_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHUNKVAULT_CONFIG", str(Path(__file__).parents[2] / "config.example.yaml"))
    assert Settings() == Settings(safety_margin=200 * MIB)
