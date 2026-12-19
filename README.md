# chunkvault

Pools several Google Drive accounts into one virtual drive. Files are stored whole in one
account whenever possible and split only when no single account has room.

**Status: phase 2 of 9.** The CLI stores files in real Google Drive accounts. Repair,
encryption, the web interface and deployment come in later phases.

## Install

Needs Python 3.12 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Google Cloud setup

Do this once. It is free and needs no billing account. The app only asks for the `drive.file`
permission, so it can see files it created itself and nothing else in your Drive.

1. Create a project in the [Google Cloud console](https://console.cloud.google.com/projectcreate).
2. Enable the [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
3. Open [Google Auth Platform](https://console.cloud.google.com/auth/overview) and configure the
   app: any name, your email address, and audience **External**.
4. Under **Audience**, add every Google account you want to connect as a **test user**.
5. Under **Clients**, create a client of type **Desktop app**, download its JSON file and save it
   as `credentials.json` in the project folder.

## Connect accounts

```powershell
chunkvault connect-gdrive personal
chunkvault connect-gdrive backup
chunkvault accounts
```

The names are your own labels. Each command opens a browser to sign in. Google warns that the
app is not verified, because it is your own private app; choose **Continue**. Connect at least
two accounts to keep two copies of each file.

To check that everything works, run `python scripts/smoke_test_real_drive.py`. It uploads, reads
and deletes two small files (about 6 MB in total) in each account.

`chunkvault disconnect-gdrive <name>` removes an account but leaves its objects in Drive. It
refuses if files would become unreadable, unless you pass `--force`.

On a machine without a browser, fix the port and open the printed link elsewhere. The link
redirects to `http://localhost:8765`, so that port must reach the machine running the command,
for example through a published container port or an SSH tunnel:

```powershell
chunkvault connect-gdrive personal --no-browser --port 8765 --bind 0.0.0.0
```

## Use it

```powershell
chunkvault upload photo.jpg
chunkvault list
chunkvault download photo.jpg -o copy.jpg
chunkvault status
chunkvault delete photo.jpg
```

## Demo without Google accounts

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

## Known limits

- **Sign-ins expire after 7 days** while the Google app is in "Testing" status. The account then
  shows as unavailable; run `connect-gdrive` with the same name to renew it.
- **Space is shared.** A free account has 15 GB for Drive, Gmail and Google Photos together.
- **Drive limits request rates and daily uploads.** Throttled requests are retried with growing
  delays. If that does not help, the upload moves to another account.
- **Tokens give access to the stored objects.** `tokens/` and `credentials.json` are ignored by
  git, but a folder synced by OneDrive or similar still uploads them.

## Design decisions

- **Uploads above 5 MB are resumable.** After a dropped connection, Drive reports how much
  arrived and the upload continues from there.
- **Downloads are fetched in 8 MB ranges.** Memory use stays flat and a failure repeats only one
  range.
- **One Google account cannot be connected under two names**, because replicas in "different"
  accounts would then share the same fate.

- **Metadata is written last.** A crash during an upload leaves unused objects in Drive, never a
  listed file with missing data. Phase 3 adds a command to clean these up.
- **A failed account restarts the upload without it.** This repeats some work, but keeps the
  placement correct.
- **Every read is verified.** A corrupt or unreachable copy falls back to a replica, and a
  download appears under its real name only after it passes verification.
- **The wanted number of copies is remembered** even when fewer were stored, so repair can add
  the missing ones later.
- **Tests run the real Drive code** and Google's client library against a simulated Drive API, so
  CI needs no Google account.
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
