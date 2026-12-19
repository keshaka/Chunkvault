# chunkvault

Pools several Google Drive accounts into one virtual drive. Files are stored whole in one
account whenever possible and split only when no single account has room.

**Status: phase 1 of 9.** The storage core and CLI work and are tested against simulated
accounts. Connecting real Google accounts arrives in phase 2.

## Try it

Needs Python 3.12 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

The demo runs the real CLI on four small simulated accounts stored in `data/demo`:

```powershell
python -m tests.demo status
python -m tests.demo upload photo.jpg
python -m tests.demo list
python -m tests.demo download photo.jpg -o copy.jpg
python -m tests.demo delete photo.jpg
```

`upload` asks whether to replicate the file. If the copies do not fit in different accounts,
it says how many do and asks before storing fewer. In scripts, pass `--replicas N`, and
`--accept-fewer` to allow fewer copies without a question.

## Configuration

Copy `config.example.yaml` to `config.yaml`. Any setting can be overridden with an environment
variable such as `CHUNKVAULT_REPLICATION_FACTOR=3`.

## How placement works (`best_fit`)

1. Ask every account for its real free space and set the safety margin aside.
2. If enough accounts can hold the whole file, use the ones with the *least* free space that
   still fit. This saves the roomiest accounts for large files.
3. Otherwise split the file, filling the roomiest accounts first. Every part still has each of
   its copies in a different account.
4. If the copies cannot fit, reject the upload before storing anything.

With one copy this gives the fewest possible parts. With several copies it picks the better of
two methods: a greedy fill, and a wrap-around layout that always works when the copies fit. The
result is not guaranteed to be the minimum number of parts.

## Design decisions

- **Metadata is written last.** A crash during an upload leaves unused objects in Drive, never a
  listed file with missing data. Phase 3 adds a command to clean these up.
- **A failed account restarts the upload without it.** This repeats some work, but keeps the
  placement correct.
- **Every read is verified.** A corrupt or unreachable copy falls back to a replica, and a
  download appears under its real name only after it passes verification.
- **The wanted number of copies is remembered** even when fewer were stored, so repair can add
  the missing ones later.
- **The simulated backend lives in `tests/`** and cannot be selected through configuration.

## Development

```powershell
pytest
ruff check .
black --check .
mypy
```

After changing `app/core/models.py`, create a migration with
`alembic revision --autogenerate -m "message"`. The app upgrades its database on start.
