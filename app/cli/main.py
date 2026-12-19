"""Command-line interface."""

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ByteSize
from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.table import Table

from app.backends.base import BackendError, StorageBackend
from app.backends.gdrive import GoogleDriveBackend
from app.backends.google_auth import TokenStore, sign_in
from app.config import Settings
from app.core.database import connect
from app.core.models import Account
from app.core.placement import InsufficientSpaceError
from app.core.vault import Progress as ProgressCallback
from app.core.vault import Vault, VaultError

app = typer.Typer(no_args_is_help=True, help="One virtual drive over many Google accounts.")
console = Console()

FileRef = Annotated[str, typer.Argument(help="File name, ID, or the start of an ID.")]


def load_backends(settings: Settings) -> dict[str, StorageBackend]:
    """Every account with a saved token."""
    tokens = TokenStore(settings.token_dir)
    return {
        name: GoogleDriveBackend(name, tokens, settings.drive_folder) for name in tokens.names()
    }


@app.callback()
def setup() -> None:
    logging.basicConfig(level=logging.WARNING, format="Warning: %(message)s")


def is_interactive() -> bool:
    return sys.stdin.isatty()


@contextmanager
def open_vault(settings: Settings | None = None) -> Iterator[Vault]:
    settings = settings or Settings()
    engine = connect(settings.database_url)
    try:
        yield Vault(engine, load_backends(settings), settings.safety_margin)
    except VaultError as error:
        fail(str(error))
    finally:
        engine.dispose()


def fail(message: str) -> None:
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
) -> None:
    """Store a file."""
    settings = Settings()
    wanted = replicas or _ask_replicas(settings.replication_factor)
    with open_vault(settings) as vault, path.open("rb") as source:
        try:
            with progress_bar("Uploading") as progress:
                file = vault.upload(source, path.name, wanted, progress=progress)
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
            with progress_bar("Uploading") as progress:
                file = vault.upload(
                    source, path.name, possible, desired_replicas=wanted, progress=progress
                )
    parts = len(file.segments)
    typer.echo(
        f"Stored {file.name} as {file.id[:8]}: "
        f"{'whole' if parts == 1 else f'split into {parts} parts'}, "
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
    table = Table("ID", "Name", "Size", "Copies", "Parts", "Accounts")
    with open_vault() as vault:
        for file in vault.list_files():
            accounts = {loc.account_name for seg in file.segments for loc in seg.locations}
            table.add_row(
                file.id[:8],
                escape(file.name),
                human(file.size),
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
    settings = Settings()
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
        bool, typer.Option("--force", help="Disconnect even if files become unreadable.")
    ] = False,
) -> None:
    """Disconnect a Google account. Its objects stay in Drive."""
    settings = Settings()
    with open_vault(settings) as vault:
        if not vault.is_connected(name):
            fail(f"{name} is not connected.")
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


if __name__ == "__main__":
    app()
