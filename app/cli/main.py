"""Command-line interface."""

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, NoReturn

import typer
import uvicorn
from pydantic import ByteSize, ValidationError
from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.table import Table

from app.api.main import create_app
from app.backends.base import BackendError
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import TokenStore, sign_in
from app.bootstrap import build_vault
from app.bootstrap import load_backends as load_backends
from app.config import Settings
from app.core.backup import backup_metadata, restore_metadata
from app.core.crypto import generate_key
from app.core.database import connect
from app.core.models import Account, File
from app.core.placement import InsufficientSpaceError, Strategy
from app.core.repair import RepairReport, delete_orphans, find_orphans, repair
from app.core.thumbnails import add_thumbnail
from app.core.vault import Progress as ProgressCallback
from app.core.vault import Vault, VaultError
from app.observability import log_as_json

app = typer.Typer(
    no_args_is_help=True,
    help="One virtual drive over many Google accounts.",
    pretty_exceptions_show_locals=False,  # they could contain the encryption key
)
console = Console()

FileRef = Annotated[str, typer.Argument(help="File name, ID, or the start of an ID.")]


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        ]
        fail("invalid configuration. " + "; ".join(problems))


@app.callback()
def setup() -> None:
    logging.basicConfig(level=logging.WARNING, format="Warning: %(message)s")


def is_interactive() -> bool:
    return sys.stdin.isatty()


@contextmanager
def open_vault(settings: Settings | None = None) -> Iterator[Vault]:
    settings = settings or load_settings()
    engine = connect(settings.database_url)
    try:
        yield build_vault(settings, engine, load_backends(settings))
    except VaultError as error:
        fail(str(error))
    finally:
        engine.dispose()


def fail(message: str) -> NoReturn:
    typer.secho(f"Error: {message}", fg="red", err=True)
    raise typer.Exit(1)


@contextmanager
def progress_bar(label: str) -> Iterator[ProgressCallback]:
    columns = (TextColumn("{task.description}"), BarColumn(), DownloadColumn())
    with Progress(*columns, TransferSpeedColumn(), transient=True) as bar:
        task = bar.add_task(escape(label), total=None)
        yield lambda done, total: bar.update(task, completed=done, total=total)


def human(size: int) -> str:
    return ByteSize(size).human_readable()


@app.command()
def upload(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    replicas: Annotated[
        int | None,
        typer.Option(min=1, help="Copies to keep, each in a different account. Asks if omitted."),
    ] = None,
    accept_fewer: Annotated[
        bool, typer.Option("--accept-fewer", help="Store fewer copies without asking.")
    ] = False,
    encrypt: Annotated[
        bool | None,
        typer.Option("--encrypt/--no-encrypt", help="Encrypt before uploading. Asks if omitted."),
    ] = None,
    strategy: Annotated[
        Strategy | None, typer.Option(help="Overrides the configured placement strategy.")
    ] = None,
) -> None:
    """Store a file."""
    settings = load_settings()
    wanted = replicas or _ask_replicas(settings.replication_factor)
    if encrypt is None:
        encrypt = settings.encrypt_by_default
        if is_interactive():
            encrypt = typer.confirm("Encrypt this file?", default=encrypt)

    with open_vault(settings) as vault, path.open("rb") as source:
        before = path.stat()

        def store(copies: int) -> File:
            with progress_bar("Uploading") as progress:
                return vault.upload(
                    source,
                    path.name,
                    copies,
                    desired_replicas=wanted,
                    encrypt=encrypt,
                    strategy=strategy or settings.placement_strategy,
                    progress=progress,
                )

        try:
            file = store(wanted)
        except InsufficientSpaceError as error:
            possible = error.possible_replicas
            if not possible:
                fail(f"{path.name} ({human(error.size)}) does not fit in the free space.")
            typer.echo(
                f"There is not enough space for {wanted} copies of {path.name} in different "
                f"accounts, only for {possible}."
            )
            if not accept_fewer and not is_interactive():
                fail(f"nothing was stored. Use --accept-fewer or --replicas {possible}.")
            if not accept_fewer:
                typer.confirm(f"Store {possible} instead?", abort=True)
            file = store(possible)
        after = path.stat()
        if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
            vault.delete(file)
            fail(f"{path.name} changed while it was being uploaded. Please try again.")
        add_thumbnail(vault, file, path)
    parts = len(file.segments)
    typer.echo(
        f"Stored {file.name} as {file.id[:8]}: "
        f"{'whole' if parts == 1 else f'split into {parts} parts'}, "
        f"{'encrypted, ' if file.encrypted else ''}"
        f"{file.copies} of {file.replication_factor} copies."
    )


def _ask_replicas(default: int) -> int:
    if default == 1 or not is_interactive():
        return default
    question = f"Replicate this file ({default} copies in different accounts)?"
    return default if typer.confirm(question, default=True) else 1


@app.command()
def download(
    file: FileRef,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Target file or folder.")
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite an existing file.")] = False,
) -> None:
    """Fetch a file and verify it."""
    with open_vault() as vault:
        found = vault.find(file)
        target = output or Path(found.name)
        if target.is_dir():
            target = target / found.name
        if target.exists() and not force:
            fail(f"{target} already exists; use --force to overwrite it.")
        if not target.parent.is_dir():
            fail(f"folder {target.parent} does not exist.")
        # Only a fully verified download ever appears under the real name.
        partial = target.with_name(f"{target.name}.{found.id[:8]}.part")
        try:
            with partial.open("w+b") as destination, progress_bar("Downloading") as progress:
                vault.download(found, destination, progress)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    typer.echo(f"Downloaded and verified {target}.")


@app.command("list")
def list_files() -> None:
    """Show stored files, newest first."""
    table = Table("ID", "Name", "Size", "Encrypted", "Copies", "Parts", "Accounts")
    with open_vault() as vault:
        for file in vault.list_files():
            accounts = {loc.account_name for seg in file.segments for loc in seg.locations}
            table.add_row(
                file.id[:8],
                escape(file.name),
                human(file.size),
                "yes" if file.encrypted else "no",
                f"{file.copies}/{file.replication_factor}",
                str(len(file.segments)),
                escape(", ".join(sorted(accounts))),
            )
    console.print(table)


@app.command()
def delete(
    file: FileRef,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete a file and all its copies."""
    with open_vault() as vault:
        found = vault.find(file)
        if not yes:
            typer.confirm(f"Delete {found.name} ({found.id[:8]})?", abort=True)
        leftovers = vault.delete(found)
    typer.echo(f"Deleted {found.name}.")
    if leftovers:
        typer.echo(f"Copies could not be removed from: {', '.join(leftovers)}.")


@app.command()
def status() -> None:
    """Show the pool, each account, and how files are stored."""
    with open_vault() as vault:
        result = vault.status()
        _print_accounts(vault, result.accounts)
    healthy = [account for account in result.accounts if account.healthy]
    total = sum(account.quota_limit for account in healthy)
    free = sum(max(0, account.quota_limit - account.quota_used) for account in healthy)
    typer.echo(f"Pool: {human(free)} free of {human(total)}")
    typer.echo(f"Files: {result.whole_files} whole, {result.split_files} split")
    if result.files_needing_repair:
        typer.echo(
            f"{result.files_needing_repair} file(s) have too few reachable copies. "
            "Run: chunkvault repair"
        )


@app.command()
def accounts() -> None:
    """Show every account with its email, health and space."""
    with open_vault() as vault:
        _print_accounts(vault, vault.refresh_accounts())


def _print_accounts(vault: Vault, accounts: list[Account]) -> None:
    table = Table("Account", "Email", "Health", "Used", "Free", "Total")
    for account in accounts:
        if not vault.is_connected(account.name):
            health = "not connected"
        else:
            health = "ok" if account.healthy else "unavailable"
        table.add_row(
            escape(account.name),
            escape(account.email or "-"),
            health,
            human(account.quota_used),
            human(max(0, account.quota_limit - account.quota_used)),
            human(account.quota_limit),
        )
    console.print(table)


@app.command("connect-gdrive")
def connect_gdrive(
    name: Annotated[str, typer.Argument(help="A short name of your choice, such as 'personal'.")],
    browser: Annotated[
        bool, typer.Option(help="Open a browser here, or only print the link.")
    ] = True,
    port: Annotated[
        int, typer.Option(help="Local port Google redirects to. 0 picks a free one.")
    ] = 0,
    bind: Annotated[
        str, typer.Option(help="Address to listen on. Use 0.0.0.0 inside a container.")
    ] = "localhost",
) -> None:
    """Connect a Google account, or sign in to it again."""
    settings = load_settings()
    tokens = TokenStore(settings.token_dir)
    try:
        token_path = tokens.path(name)
    except ValueError as error:
        fail(str(error))
    if not settings.credentials_file.is_file():
        fail(f"{settings.credentials_file} not found. See 'Google Cloud setup' in README.md.")
    try:
        credentials = sign_in(settings.credentials_file, open_browser=browser, bind=bind, port=port)
        email = GoogleDriveBackend(
            name, tokens, settings.drive_folder, credentials=credentials
        ).email()
    except BackendError as error:
        fail(str(error))
    except Exception as error:  # the OAuth libraries raise many unrelated types
        fail(f"sign-in failed: {error}")

    # Two names for one account would put "separate" replicas in the same place.
    duplicate = next((n for n in tokens.names() if n != name and tokens.email(n) == email), None)
    if duplicate:
        fail(f"{email} is already connected as {duplicate}.")
    with open_vault(settings) as vault:
        vault.register_account(name, email, str(token_path))
        tokens.save(name, credentials.with_account(email))  # type: ignore[no-untyped-call]
    typer.echo(f"Connected {email} as {name}.")


@app.command("disconnect-gdrive")
def disconnect_gdrive(
    name: str,
    force: Annotated[
        bool, typer.Option("--force", help="Disconnect at once, even if files become unreadable.")
    ] = False,
) -> None:
    """Copy files elsewhere, then disconnect a Google account. Its objects stay in Drive."""
    settings = load_settings()
    with open_vault(settings) as vault:
        if not vault.is_connected(name):
            fail(f"{name} is not connected.")
        if not force:
            with progress_bar("Copying files to other accounts") as progress:
                _print_repair(repair(vault, without=name, progress=progress))
        lost = vault.files_lost_without(name)
        if lost and not force:
            names = ", ".join(file.name for file in lost[:5]) + (", ..." if lost[5:] else "")
            fail(
                f"{len(lost)} file(s) have data with no other reachable copy: {names}. "
                "Use --force to disconnect anyway."
            )
        TokenStore(settings.token_dir).remove(name)
        vault.forget_account(name)
    typer.echo(f"Disconnected {name}. You can connect the same Google account again later.")


@app.command("repair")
def repair_files(
    verify: Annotated[
        bool, typer.Option("--verify", help="Also download every copy and check it. Slow.")
    ] = False,
) -> None:
    """Replace missing or damaged copies."""
    with open_vault() as vault:
        with progress_bar("Repairing") as progress:
            report = repair(vault, verify=verify, progress=progress)
        _print_repair(report)
    if report.incomplete or report.unreadable:
        raise typer.Exit(1)


def _print_repair(report: RepairReport) -> None:
    typer.echo(f"Copies created: {report.copies_created}")
    if report.incomplete:
        typer.echo(
            f"Still short of copies (not enough accounts or space): {', '.join(report.incomplete)}"
        )
    if report.unreadable:
        typer.echo(f"No good copy reachable: {', '.join(report.unreadable)}")


@app.command("cleanup-orphans")
def cleanup_orphans(
    min_age_hours: Annotated[
        int, typer.Option(min=0, help="Skip newer objects; an upload may still be using them.")
    ] = 24,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete stored objects that belong to no file, such as failed uploads."""
    with open_vault() as vault:
        orphans = find_orphans(vault, timedelta(hours=min_age_hours))
        if not orphans:
            typer.echo("No orphans found.")
            return
        table = Table("Account", "Object", "Size", "Created")
        for orphan in orphans:
            item = orphan.object
            created = f"{item.created:%Y-%m-%d %H:%M}"
            table.add_row(escape(orphan.account), escape(item.name), human(item.size), created)
        console.print(table)
        if not yes:
            typer.confirm(f"Permanently delete these {len(orphans)} objects?", abort=True)
        typer.echo(f"Deleted {delete_orphans(vault, orphans)} of {len(orphans)} objects.")


@app.command("generate-key")
def generate_encryption_key(
    show: Annotated[
        bool, typer.Option("--print", help="Print the line for .env instead of saving it.")
    ] = False,
) -> None:
    """Create the encryption key and save it in .env."""
    if show:
        typer.echo(f"CHUNKVAULT_ENCRYPTION_KEY={generate_key()}")
        return
    if load_settings().encryption_key:
        fail("a key is already set. Replacing it would make existing encrypted files unreadable.")
    env_file = Path(".env")
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    env_file.write_text(f"{existing}CHUNKVAULT_ENCRYPTION_KEY={generate_key()}\n", encoding="utf-8")
    typer.echo(f"Saved a new key in {env_file.resolve()}.")
    typer.echo("Keep a copy somewhere safe, such as a password manager. Without it, encrypted")
    typer.echo("files and metadata backups are lost for good.")


@app.command("backup-metadata")
def backup_index() -> None:
    """Store an encrypted copy of the file index in Drive."""
    settings = load_settings()
    with open_vault(settings) as vault:
        stored = backup_metadata(
            vault, settings.replication_factor, settings.metadata_backups_to_keep
        )
    typer.echo(f"Backed up the file index to: {', '.join(stored)}.")


@app.command("restore-metadata")
def restore_index(
    force: Annotated[
        bool, typer.Option("--force", help="Replace an index that already lists files.")
    ] = False,
) -> None:
    """Rebuild the file index from the newest backup in Drive."""
    with open_vault() as vault:
        created, count = restore_metadata(vault, overwrite=force)
    typer.echo(f"Restored {count} file(s) from the backup of {created:%Y-%m-%d %H:%M} UTC.")
    typer.echo(
        "Files uploaded after that are not listed. Do not run cleanup-orphans if you still "
        "need them: it would delete their data."
    )


@app.command()
def serve(
    host: Annotated[
        str, typer.Option(help="Address to listen on. There is no login, so take care.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port to listen on.")] = 8000,
) -> None:
    """Run the web API."""
    settings = load_settings()
    api = create_app(settings, load_backends(settings))
    log_as_json()
    typer.echo(f"API documentation: http://localhost:{port}/docs")
    # Requests are logged by the app itself, with their IDs.
    uvicorn.run(
        api, host=host, port=port, log_config=None, access_log=False, timeout_graceful_shutdown=20
    )


if __name__ == "__main__":
    app()
