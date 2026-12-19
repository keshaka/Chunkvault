"""Command-line interface."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ByteSize
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from app.backends.base import StorageBackend
from app.config import Settings
from app.core.database import connect
from app.core.placement import InsufficientSpaceError
from app.core.vault import Vault, VaultError

app = typer.Typer(no_args_is_help=True, help="One virtual drive over many Google accounts.")
console = Console()

FileRef = Annotated[str, typer.Argument(help="File name, ID, or the start of an ID.")]


def load_backends(settings: Settings) -> dict[str, StorageBackend]:
    """Connected accounts. Google Drive accounts are added in phase 2."""
    return {}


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
            file = vault.upload(source, path.name, wanted)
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
            file = vault.upload(source, path.name, possible, desired_replicas=wanted)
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
            with partial.open("w+b") as destination:
                vault.download(found, destination)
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
    table = Table("Account", "Health", "Used", "Free", "Total")
    for account in result.accounts:
        table.add_row(
            escape(account.name),
            "ok" if account.healthy else "unavailable",
            human(account.quota_used),
            human(max(0, account.quota_limit - account.quota_used)),
            human(account.quota_limit),
        )
    console.print(table)
    healthy = [account for account in result.accounts if account.healthy]
    total = sum(account.quota_limit for account in healthy)
    free = sum(max(0, account.quota_limit - account.quota_used) for account in healthy)
    typer.echo(f"Pool: {human(free)} free of {human(total)}")
    typer.echo(f"Files: {result.whole_files} whole, {result.split_files} split")


if __name__ == "__main__":
    app()
