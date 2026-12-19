"""Check every connected Google account with real uploads. Run by hand, never in CI.

python scripts/smoke_test_real_drive.py

Each account gets a small file and one large enough for a resumable upload (6 MB).
Both are read back, compared and deleted.
"""

import io
import os
import sys

from app.backends.base import BackendError, ByteRange
from app.backends.gdrive import RESUMABLE_THRESHOLD, GoogleDriveBackend
from app.backends.google_auth import TokenStore
from app.cli.main import human
from app.config import MIB, Settings


def check(backend: GoogleDriveBackend, size: int) -> None:
    data = os.urandom(size)
    remote_id = backend.put(f"chunkvault-smoke-test-{size}", io.BytesIO(data), size)
    try:
        if b"".join(backend.get(remote_id)) != data:
            raise BackendError("the downloaded file differs")
        if b"".join(backend.get(remote_id, ByteRange(100, 299))) != data[100:300]:
            raise BackendError("the range read returned the wrong bytes")
    finally:
        backend.delete(remote_id)


def main() -> int:
    settings = Settings()
    tokens = TokenStore(settings.token_dir)
    names = tokens.names()
    if not names:
        print("No accounts connected. Run: chunkvault connect-gdrive <name>")
        return 1
    failures = 0
    for name in names:
        backend = GoogleDriveBackend(name, tokens, settings.drive_folder)
        try:
            print(f"{name}: {backend.email()}, {human(backend.free_space())} free")
            for size in (1000, RESUMABLE_THRESHOLD + MIB):
                check(backend, size)
                print(f"  {human(size)}: upload, download, range read and delete OK")
        except BackendError as error:
            failures += 1
            print(f"  FAILED: {error}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
