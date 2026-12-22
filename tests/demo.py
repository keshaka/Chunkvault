"""Try the real CLI against four small fake accounts kept in data/demo.

python -m tests.demo status
python -m tests.demo upload some-file.jpg
"""

import os
from pathlib import Path

from app.backends.base import StorageBackend
from app.cli import main
from app.config import MIB, Settings
from tests.fakes.fake_drive import FakeDriveBackend

DEMO = Path("data/demo")
LIMITS = {"alice": 20 * MIB, "bob": 40 * MIB, "carol": 60 * MIB, "dave": 100 * MIB}


def fake_accounts(settings: Settings) -> dict[str, StorageBackend]:
    return {name: FakeDriveBackend(DEMO / name, limit) for name, limit in LIMITS.items()}


if __name__ == "__main__":
    os.environ.setdefault("CHUNKVAULT_DATABASE_URL", f"sqlite:///{DEMO.as_posix()}/demo.db")
    os.environ["CHUNKVAULT_SAFETY_MARGIN"] = "1MiB"
    os.environ.setdefault("CHUNKVAULT_CACHE_DIR", str(DEMO / "cache"))
    main.load_backends = fake_accounts
    main.app()
