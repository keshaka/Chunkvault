# chunkvault

Pools several Google Drive accounts into one virtual drive. Files are stored whole in one
account whenever possible and split only when no single account has room.

A web interface, a CLI and a web API store files in real Google Drive accounts, with replicas, repair,
encryption, thumbnails and video seeking. Docker Compose runs everything on your own computer, with
PostgreSQL, Prometheus and Grafana. To keep it running while that computer is off, Terraform creates
a server on AWS and a Helm chart runs chunkvault there on Kubernetes. GitHub Actions tests every
change and publishes the images.

![The gallery with eight photos](docs/gallery.jpg)

To look around without any Google account, start the
[demo stack](#demo-without-google-accounts).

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

In the [web interface](#web-interface), choose **Add account** on the Accounts page. Give the
account a name and sign in to Google in the tab that opens. This needs `credentials.json` on
the server, and only works if you open chunkvault at `http://localhost`, because Google returns to no
other address.

Or use the command line:

```powershell
chunkvault connect-gdrive personal
chunkvault connect-gdrive backup
chunkvault accounts
```

The names are your own labels. Each command opens a browser to sign in.

Either way, Google warns that the app is not verified, because it is your own private app; choose
**Continue**. Connect at least two accounts to keep two copies of each file.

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

## Web interface

Start it with [Docker Compose](#run-with-docker-compose) and open <http://localhost:8088>.

- **Dashboard:** free space in the pool, the latest file, and the files by type.
- **Files:** search, filter, download and delete. Drop files anywhere on the page to upload them.
- **Gallery:** photos and videos as thumbnails. Click one for the full picture or the video player.
  The arrow keys go to the next one.
- **Accounts:** space and health of each account, adding accounts, and repair.

Before an upload, it asks whether to replicate and encrypt. If the copies do not fit, it says how
many do and asks before storing fewer. An upload has two steps: your browser sends the file to the
server, then the server stores it in Google Drive. Keep the page open until both are done.

![The dashboard with the free space, the latest file and the upload button](docs/dashboard.jpg)

## Web API

```powershell
chunkvault serve
```

Interactive documentation is at <http://localhost:8000/docs>.

| Request | What it does |
| --- | --- |
| `POST /files?name=...` | Stores the request body. Optional: `replicas`, `encrypt`, `strategy`, `accept_fewer`, `upload_id`, `background`. |
| `GET /uploads/{upload_id}` | How much of an upload has reached Drive, and whether it succeeded. |
| `GET /upload-plan?size=...` | Whether a file would fit, and with how many copies. |
| `GET /upload-defaults` | Default answers for the upload questions. |
| `GET /files` | Lists files. Optional: `search`, `type` (such as `image` or `video`, can be repeated), `offset`, `limit`. |
| `GET /files/{id}` | Details, including which accounts hold each part. |
| `GET /files/{id}/view`, `/download` | The content, with `Range` support for video seeking. |
| `GET /files/{id}/thumb` | A WebP preview, at most 300 pixels wide or high. |
| `DELETE /files/{id}` | Deletes a file. |
| `POST /accounts/{name}/sign-in` | Start connecting a Google account. Returns the address to open. |
| `GET /accounts` | Space and health of each account. Add `?refresh=true` to check now. |
| `POST /repair`, `GET /repair` | Starts a repair in the background, and shows its progress. |
| `GET /health`, `GET /metrics` | Health check and Prometheus metrics. |

Files are sent as the plain request body, not as a form:

```powershell
curl.exe -X POST -T photo.jpg "http://localhost:8000/files?name=photo.jpg&replicas=2"
```

If the copies do not fit, the answer is status 507 with `possible_replicas`. Ask the user, then
send the file again with `accept_fewer=true`.

With `background=true` and an `upload_id` of your choice, the answer (status 202) comes as soon as
the server has the whole file. Ask `GET /uploads/{upload_id}` for the result, which is kept for an
hour. If the server stops before then, the file is not stored and must be sent again.

**There is no login yet.** The server therefore only listens on your own computer. It also rejects
unknown host names and changes requested by other websites. Do not expose it to a network you do
not trust.

Video previews need [ffmpeg](https://ffmpeg.org) on the `PATH`; without it, videos simply have none.

Thumbnails and recently viewed files are kept in `cache/`, up to 1 GiB. If the project is in a
folder synced by OneDrive or similar, set `cache_dir` to a folder outside it.

Logs are JSON, one line per request, with the ID that is also sent back as `X-Request-ID`.

## Run with Docker Compose

This runs the web interface, the API, PostgreSQL, Prometheus and Grafana. It needs `credentials.json` from the
[Google Cloud setup](#google-cloud-setup), but no Python on your computer.

1. Create the settings file and the folder for tokens. Skip a line if you already have the file or
   folder.

   ```powershell
   Copy-Item .env.example .env
   mkdir tokens
   ```

2. In `.env`, choose values for `POSTGRES_PASSWORD` and `GRAFANA_PASSWORD`. If it has no
   encryption key yet, create one, paste the printed line into `.env`, and keep a copy in a
   password manager:

   ```powershell
   docker compose run --rm --no-deps api generate-key --print
   ```

3. Start everything:

   ```powershell
   docker compose up -d --build
   ```

4. Open <http://localhost:8088> and add each Google account there.

   The command line works too. Open the printed link in your browser. It returns to port 8765 on
   this computer, which the command passes on to the container:

   ```powershell
   docker compose run --rm -p 127.0.0.1:8765:8765 api connect-gdrive personal --no-browser --port 8765 --bind 0.0.0.0
   ```

   The running API notices new accounts within a minute. Accounts already in `tokens/` are used
   right away.

| Service | Address |
| --- | --- |
| Web interface | <http://localhost:8088> |
| API | <http://localhost:8001/docs> |
| Grafana, user `admin` | <http://localhost:3000> |
| Prometheus | <http://localhost:9090> |

If a port is taken, set `WEB_PORT`, `API_PORT`, `GRAFANA_PORT` or `PROMETHEUS_PORT` in
`.env`. All of them are
only reachable from this computer. Other settings from `config.example.yaml` also go in `.env`, as
`CHUNKVAULT_<NAME>`; `docker-compose.yml` lists the ones that are passed on.

Every CLI command works in the container, for example `docker compose exec api chunkvault status`.

**Files you uploaded without Docker** are listed in a different database. To move the list, run
`chunkvault backup-metadata` on your computer, then
`docker compose exec api chunkvault restore-metadata`. Both need the same encryption key. Use only
one of the two from then on, as each would treat the other's newer files as orphans.

`docker compose down` stops everything and keeps your data. **Adding `-v` deletes the database**
with the list of your files, as well as metrics and Grafana settings.

On Linux, the container must be able to write to `tokens/`. If your user ID is not 1000, set
`CHUNKVAULT_UID` and `CHUNKVAULT_GID` in `.env` to the output of `id -u` and `id -g`. The same user
must be able to read `credentials.json`.

## Run on AWS with Kubernetes

With Docker Compose, chunkvault only works while your computer is on. This moves it to a server:
Terraform creates the server, and Kubernetes runs the app on it. **For everyday use on one computer,
Docker Compose is simpler and free.**

```mermaid
flowchart LR
  subgraph pc [Your computer]
    browser[Browser]
    kubectl[kubectl and Helm]
  end
  subgraph aws [AWS, created by Terraform]
    ssm[Session Manager]
    subgraph k3s [EC2 server with k3s]
      frontend[frontend, 2 pods]
      api[api, 1 pod]
      postgres[(PostgreSQL)]
      tokens[(Google sign-ins)]
    end
  end
  drive[Google Drive accounts]
  ghcr[GitHub image registry]
  browser --> kubectl -- tunnel --> ssm --> frontend --> api
  api --> postgres
  api --> tokens
  api --> drive
  ghcr -- images --> k3s
```

The server accepts no connections from the internet, because chunkvault has no login. You reach it
through AWS Session Manager, which checks your AWS sign-in.

> **This costs money** unless you have AWS credits: about 3 US cents an hour for each server, even
> when nobody uses it. Run `terraform destroy` when you are done.

You need [Terraform](https://developer.hashicorp.com/terraform/install),
[Helm](https://helm.sh/docs/intro/install/), kubectl, and the
[AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) with its
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).
Sign in with `aws login`, and run everything from the project folder.

1. Create the server. For a cluster of three servers, add `-var workers=2` here and to every later
   `apply`.

   ```powershell
   terraform -chdir=infra/terraform init
   terraform -chdir=infra/terraform apply
   ```

2. After about two minutes, open a session on the server and print the cluster's access file:

   ```powershell
   aws ssm start-session --region us-east-1 --target (terraform -chdir=infra/terraform output -raw instance_id)
   ```

   ```bash
   sudo cat /etc/rancher/k3s/k3s.yaml
   ```

   Copy the text, type `exit`, and save it. **It gives full control of the cluster**, so keep it
   private.

   ```powershell
   Get-Clipboard | Set-Content $HOME\.kube\chunkvault
   ```

3. In a second terminal, open the tunnel and leave it running. It closes after 20 minutes without
   use; then start it again.

   ```powershell
   aws ssm start-session --region us-east-1 --target (terraform -chdir=infra/terraform output -raw instance_id) --document-name AWS-StartPortForwardingSession --parameters "portNumber=6443,localPortNumber=6443"
   ```

4. In the first terminal, store the secrets. Create the encryption key with
   `chunkvault generate-key --print` and **keep a copy in a password manager**: destroying the server
   deletes this one.

   ```powershell
   $env:KUBECONFIG = "$HOME\.kube\chunkvault"
   kubectl create namespace chunkvault
   kubectl config set-context --current --namespace chunkvault
   kubectl create secret generic chunkvault --from-literal=postgres-password=$([guid]::NewGuid().ToString('N')) --from-literal=encryption-key=YOUR_KEY --from-file=credentials.json
   ```

5. Install chunkvault and open a way in:

   ```powershell
   helm install chunkvault deploy/helm/chunkvault --wait
   kubectl port-forward service/chunkvault-frontend 8089:80
   ```

6. Open <http://localhost:8089> and add your Google accounts on the Accounts page.

**To update**, take the full SHA of a commit on `main` and run
`helm upgrade chunkvault deploy/helm/chunkvault --set tag=SHA --wait`. If something is wrong,
`helm rollback chunkvault` returns to the version before.

**Before `terraform destroy`**, save the file index to Drive, as the database is deleted with the
server:

```powershell
kubectl exec deploy/chunkvault-api -- chunkvault backup-metadata
terraform -chdir=infra/terraform destroy
```

On the next server, use the same encryption key, add the same Google accounts, and run
`kubectl exec deploy/chunkvault-api -- chunkvault restore-metadata`.

This installation uses its own Drive folder, `chunkvault-k8s`, so it does not see the files of a copy
on your computer. Other settings are in
[`values.yaml`](deploy/helm/chunkvault/values.yaml).

### Why these tools

- **Terraform** writes the network, permissions and servers down as code. They can be deleted after
  each use and come back exactly the same.
- **Kubernetes** restarts what fails, replaces the web pods one at a time during an update so the
  page stays up, and spreads them over several servers. One small app does not need it; Docker Compose
  on the server would work too. It is here to learn and show how such a setup is run.
- **k3s** is a complete Kubernetes that fits on a small server. Amazon's managed one costs about 70
  dollars a month before the first server.
- **Helm** turns the Kubernetes files into one package that is installed, updated and rolled back as a
  whole.

### What this setup does not do

- **Three servers do not make it highly available.** The API runs once, and its data and the database
  sit on one server's disk. If that server fails, chunkvault stops until it is back. Fixing that
  needs shared storage or a managed database, and several control servers.
- **The API is briefly unavailable during an update**, as only one may run at a time.
- **Prometheus and Grafana are only in the Docker Compose version.**
- **Terraform's state file contains the cluster's join token.** It stays on your computer and is
  ignored by git. A team would keep it in encrypted shared storage.

## Demo without Google accounts

The whole stack, with four small simulated accounts and its own data:

```powershell
docker compose --env-file tests/demo.env up --build
```

Then open <http://localhost:8088>.
The Grafana password is `demo`. Remove everything with
`docker compose --env-file tests/demo.env down -v`.

Or just the CLI and the API, without Docker. This keeps its data in `data/demo`:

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

- **The database password cannot be changed in `.env` alone.** PostgreSQL only reads `POSTGRES_PASSWORD` when its
  volume is first created. Changing it in `.env` later locks the API out.

- **Repair does not split parts further.** If a part fits in no other account as it is, repair
  reports the file as still short of copies.

- **Sign-ins expire after 7 days** while the Google app is in "Testing" status. The account then
  shows as unavailable; choose **Sign in again** on the Accounts page to renew it.
- **Space is shared.** A free account has 15 GB for Drive, Gmail and Google Photos together.
- **Drive limits request rates and daily uploads.** Throttled requests are retried with growing
  delays. If that does not help, the upload moves to another account.
- **Tokens give access to the stored objects.** `tokens/` and `credentials.json` are ignored by
  git, but a folder synced by OneDrive or similar still uploads them.

## Design decisions

- **CI publishes the images it tested**, instead of building them a second time.
- **CI pins actions and scanners to exact content.** A tag can be moved to other code; a hash cannot.
  Only the image job may publish packages, and the token is only given to its last step.
- **Signing in from the web page keeps the secrets on the server.** The browser only carries
  Google's one-time code. A sign-in must have been started here within the last 15 minutes and works
  once, so another website cannot connect an account of its own.
- **The browser only talks to nginx**, which passes `/api` on to the API. Both share one address, so
  no cross-origin access has to be opened, and a login can later be added in one place.
- **nginx streams uploads and downloads** instead of collecting them on its disk first.
- **The web interface polls for the Drive step of an upload**, so a long upload does not depend on
  one connection staying open.
- **Uploads run one after the other**, so each check for free space sees what is really left.
- **Uploaded web pages and SVG files cannot run scripts.** They are served in a browser sandbox.

- **One Alpine image holds the API and the CLI.** It includes ffmpeg, which is three times smaller
  there than on Debian, and only the Drive part of Google's 100 MB of API descriptions. It is a
  download of about 115 MB.
- **Every container runs as a normal user** without extra Linux capabilities.
- **Only listed files enter the image.** `.dockerignore` blocks everything else, so secrets cannot
  slip in. Python packages are pinned by hash in `requirements.txt`.
- **Migrations take a database lock**, so the server and a CLI command can start at once.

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

## Automatic checks

GitHub Actions runs [`ci.yml`](.github/workflows/ci.yml) on every push and pull request. It needs no
secrets and no Google account.

| Check | What it does |
| --- | --- |
| Python lint and types | ruff, black and mypy |
| Unit, integration, failure injection | The Python tests on SQLite |
| All tests on PostgreSQL | The same tests on the database that Docker uses |
| Frontend | eslint, prettier, types, tests and build |
| Search for secrets | gitleaks, on all commits |
| Terraform and Helm | Checks the files, and plans the servers against a simulated AWS |
| Images | Builds both images, tries the whole demo stack in Docker Compose and in Kubernetes, and scans the images with Trivy |

On `main`, once everything has passed, the images that were just tested are published as
`ghcr.io/<owner>/chunkvault-api` and `chunkvault-frontend`. Their tags are the commit's full SHA and
`latest`.

**If the Trivy scan fails**, a package in an image has a serious vulnerability with an available
fix. Building again is often enough, as every build installs Alpine's updates. Otherwise raise the
version in `frontend/Dockerfile`, `Dockerfile` or `requirements.txt`. This can happen without any
change to the code.

## Development

```powershell
pytest
ruff check .
black --check .
mypy
```

The web interface needs Node.js 22 or 24 (newest update). `npm run dev` serves it on <http://localhost:5173> and
uses the API of `chunkvault serve`. For the API in Docker, set `$env:API_URL = "http://localhost:8001"`.

```powershell
cd frontend
npm ci
npm run dev
```

Its checks are `npm test`, `npm run lint` and `npm run build`.

The Python tests use SQLite. To run them on PostgreSQL as well:

```powershell
docker run -d --rm --name test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine
$env:CHUNKVAULT_TEST_POSTGRES = "postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres"
pytest
```

To test the running demo stack like CI does, use `bash tests/smoke_stack.sh`.

For the server and the chart, run `terraform -chdir=infra/terraform test` and
`helm lint --strict deploy/helm/chunkvault`. Neither needs AWS or a cluster.

After changing the dependencies in `pyproject.toml`, update both lock files. The second one adds the
development tools that CI uses.

```powershell
uv pip compile pyproject.toml --extra postgres --universal --python-version 3.12 --generate-hashes --no-header -o requirements.txt
uv pip compile pyproject.toml --extra postgres --extra dev -c requirements.txt --universal --python-version 3.12 --generate-hashes --no-header -o requirements-dev.txt
```

After changing `app/core/models.py`, create a migration with
`alembic revision --autogenerate -m "message"`. The app upgrades its database on start.
