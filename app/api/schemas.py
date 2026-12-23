"""What the API sends to clients."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel

from app.core.models import Account, File
from app.core.placement import Strategy

# SQLite forgets the time zone; everything is stored in UTC.
UtcTime = Annotated[
    datetime, AfterValidator(lambda t: t.replace(tzinfo=UTC) if t.tzinfo is None else t)
]


class FileSummary(BaseModel):
    id: str
    name: str
    size: int
    mime_type: str
    sha256: str
    encrypted: bool
    created_at: UtcTime
    placement_strategy: str
    copies: int
    wanted_copies: int
    parts: int
    accounts: list[str]
    has_thumbnail: bool


class Part(BaseModel):
    offset: int
    size: int
    accounts: list[str]


class FileDetails(FileSummary):
    layout: list[Part]


class FilePage(BaseModel):
    items: list[FileSummary]
    total: int


class AccountInfo(BaseModel):
    name: str
    email: str | None
    connected: bool
    healthy: bool
    last_checked: UtcTime | None
    total_bytes: int
    used_bytes: int
    free_bytes: int


class SignIn(BaseModel):
    """Where to sign in to Google."""

    url: str


class UploadPlan(BaseModel):
    """Whether an upload would fit, to ask the user before sending any data."""

    fits: bool
    possible_replicas: int
    parts: int


class TransferProgress(BaseModel):
    done: int
    total: int


class UploadStatus(BaseModel):
    """How far an upload has come on its way from the server to Drive."""

    state: Literal["storing", "done", "failed"]
    done: int = 0
    total: int = 0
    file_id: str | None = None
    error: str | None = None
    possible_replicas: int | None = None  # set if fewer copies would have fitted


class RepairStatus(BaseModel):
    state: Literal["idle", "running", "done", "failed"]
    progress: TransferProgress | None = None
    copies_created: int = 0
    incomplete: list[str] = []
    unreadable: list[str] = []


class UploadDefaults(BaseModel):
    replication_factor: int
    encrypt: bool
    can_encrypt: bool
    strategy: Strategy


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    healthy_accounts: int


def file_summary(file: File) -> FileSummary:
    return FileSummary(**_summary_fields(file))


def file_details(file: File) -> FileDetails:
    layout = [
        Part(
            offset=segment.byte_offset,
            size=segment.size,
            accounts=sorted(location.account_name for location in segment.locations),
        )
        for segment in file.segments
    ]
    return FileDetails(**_summary_fields(file), layout=layout)


def _summary_fields(file: File) -> dict[str, object]:
    held = {loc.account_name for segment in file.segments for loc in segment.locations}
    return {
        "id": file.id,
        "name": file.name,
        "size": file.size,
        "mime_type": file.mime_type,
        "sha256": file.sha256,
        "encrypted": file.encrypted,
        "created_at": file.created_at,
        "placement_strategy": file.placement_strategy,
        "copies": file.copies,
        "wanted_copies": file.replication_factor,
        "parts": len(file.segments),
        "accounts": sorted(held),
        "has_thumbnail": file.thumbnail is not None,
    }


def account_info(account: Account, connected: bool) -> AccountInfo:
    return AccountInfo(
        name=account.name,
        email=account.email,
        connected=connected,
        healthy=account.healthy,
        last_checked=account.last_checked,
        total_bytes=account.quota_limit,
        used_bytes=account.quota_used,
        free_bytes=max(0, account.quota_limit - account.quota_used),
    )
