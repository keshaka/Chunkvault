# chunkvault

Pools several Google Drive accounts into one virtual drive. Files are stored whole in one
account whenever possible and split only when no single account has room.

**Status: phase 4 of 9.** A CLI and a web API store files in real Google Drive accounts, with
replicas, repair, encryption, thumbnails and video seeking. The web interface and deployment come
in later phases.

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

`chunkvault disconnect-gdrive <name>` first copies files to your other accounts where needed,
then removes the account. Its objects stay in Drive. It refuses if files would become unreadable,
unless you pass `--force`, which also skips the copying.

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

`upload` asks whether to replicate and whether to encrypt. Set the default answers with
`replication_factor` and `encrypt_by_default` in `config.yaml`, or answer up front with
`--replicas N` and `--encrypt` or `--no-encrypt`.

## Encryption

```powershell
chunkvault generate-key
```

This saves a random key in `.env`. **Keep a copy in a password manager.** Without the key,
encrypted files and index backups cannot be recovered by anyone.

Files are encrypted with AES-256-GCM before they leave your computer. Drive then sees only random
object names and unreadable data. Files that are not encrypted keep their name in Drive.

## Repair and maintenance

| Command | What it does |
| --- | --- |
| `chunkvault repair` | Replaces copies that are missing or in unreachable accounts. |
| `chunkvault repair --verify` | Also downloads every copy and checks it for corruption. |
| `chunkvault cleanup-orphans` | Lists leftovers, such as failed uploads, and deletes them if you agree. |
| `chunkvault backup-metadata` | Stores an encrypted copy of the file index in Drive. |
| `chunkvault restore-metadata` | Rebuilds the index from the newest backup. |

If an account only shows as unavailable because its sign-in expired, reconnect it before running
`repair`. Otherwise its files are copied again for nothing.

**Back up the index.** It records which objects make up which file, so without it your files cannot
be put back together. While `chunkvault serve` runs, it does this every 24 hours if anything
changed and an encryption key is set. Otherwise run `backup-metadata` yourself.

To move to a new computer: install chunkvault, copy your `.env` and `credentials.json`, connect the
same Google accounts, then run `restore-metadata`. Account names may differ, as accounts are
recognised by email address.

## Web API

```powershell
chunkvault serve
```

Interactive documentation is at <http://localhost:8000/docs>.

| Request | What it does |
| --- | --- |
| `POST /files?name=...` | Stores the request body. Optional: `replicas`, `encrypt`, `strategy`, `accept_fewer`, `upload_id`. |
| `GET /uploads/{upload_id}` | How much of a running upload has reached Drive. |
| `GET /upload-plan?size=...` | Whether a file would fit, and with how many copies. |
| `GET /upload-defaults` | Default answers for the upload questions. |
| `GET /files` | Lists files. Optional: `search`, `type` (such as `image` or `video`), `offset`, `limit`. |
| `GET /files/{id}` | Details, including which accounts hold each part. |
| `GET /files/{id}/view`, `/download` | The content, with `Range` support for video seeking. |
| `GET /files/{id}/thumb` | A WebP preview, at most 300 pixels wide or high. |
| `DELETE /files/{id}` | Deletes a file. |
| `GET /accounts` | Space and health of each account. Add `?refresh=true` to check now. |
| `POST /repair`, `GET /repair` | Starts a repair in the background, and shows its progress. |
| `GET /health`, `GET /metrics` | Health check and Prometheus metrics. |

Files are sent as the plain request body, not as a form:

```powershell
curl.exe -X POST -T photo.jpg "http://localhost:8000/files?name=photo.jpg&replicas=2"
```

If the copies do not fit, the answer is status 507 with `possible_replicas`. Ask the user, then
send the file again with `accept_fewer=true`.

**There is no login yet.** The server therefore only listens on your own computer. It also rejects
unknown host names and changes requested by other websites. Do not expose it to a network you do
not trust.

Video previews need [ffmpeg](https://ffmpeg.org) on the `PATH`; without it, videos simply have none.

Thumbnails and recently viewed files are kept in `cache/`, up to 1 GiB. If the project is in a
folder synced by OneDrive or similar, set `cache_dir` to a folder outside it.

Logs are JSON, one line per request, with the ID that is also sent back as `X-Request-ID`.

## Demo without Google accounts

The demo runs the real CLI on four small simulated accounts stored in `data/demo`:

```powershell
python -m tests.demo status
python -m tests.demo upload photo.jpg
python -m tests.demo list
python -m tests.demo download photo.jpg -o copy.jpg
python -m tests.demo delete photo.jpg
python -m tests.demo serve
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

### `striped`

Cuts every file into chunks of `chunk_size` (8 MB by default) and deals them out across the
accounts in turn. Choose it with `--strategy striped` or in `config.yaml`.

| | `best_fit` | `striped` |
| --- | --- | --- |
| Most files are | whole | split |
| Accounts needed to read a file | usually one | usually several |
| Without replicas, a lost account damages | only the files it holds | most large files |
| Space use across accounts | fills small accounts first | evenly spread |

## Known limits

- **Repair does not split parts further.** If a part fits in no other account as it is, repair
  reports the file as still short of copies.

- **Sign-ins expire after 7 days** while the Google app is in "Testing" status. The account then
  shows as unavailable; run `connect-gdrive` with the same name to renew it.
- **Space is shared.** A free account has 15 GB for Drive, Gmail and Google Photos together.
- **Drive limits request rates and daily uploads.** Throttled requests are retried with growing
  delays. If that does not help, the upload moves to another account.
- **Tokens give access to the stored objects.** `tokens/` and `credentials.json` are ignored by
  git, but a folder synced by OneDrive or similar still uploads them.

## Design decisions

- **Uploads reach the server's disk first.** The file must be hashed, and may be sent several
  times, before it is safe in Drive. The server needs that much temporary space.
- **Parts up to 16 MB are checked before any byte is sent.** Larger ones are streamed. If a damaged
  one is found at the end, the connection is cut so the file does not look complete, and the next
  request uses another copy. Ranges of large unencrypted parts cannot be checked at all;
  encrypted ones always are.
- **Thumbnails are stored like file parts**, so replication, repair and backups cover them too.
- **Account metrics come from the last check**, at most about a minute old, so Prometheus never
  causes requests to Google.
- **An empty index is never backed up automatically**, as it would push out the useful backups.

- **Hashes cover the stored bytes.** Copies can be checked and repaired without the encryption key.
- **Encryption works in 64 KB blocks**, each with its own nonce and with a separate key per part.
  Any range can be decrypted on its own, which video seeking needs.
- **Unreachable copies are kept on record until enough others exist**, so a failed repair never
  leaves a file worse off.
- **Orphan cleanup is cautious.** It skips objects younger than 24 hours, never touches index
  backups, and refuses to run on an empty index.

- **Uploads above 5 MB are resumable.** After a dropped connection, Drive reports how much
  arrived and the upload continues from there.
- **Downloads are fetched in 8 MB ranges.** Memory use stays flat and a failure repeats only one
  range.
- **One Google account cannot be connected under two names**, because replicas in "different"
  accounts would then share the same fate.

- **Metadata is written last.** A crash during an upload leaves unused objects in Drive, never a
  listed file with missing data. `cleanup-orphans` removes them.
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
