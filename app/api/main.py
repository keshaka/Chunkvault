"""The web API."""

import errno
import tempfile
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from app.api.jobs import Maintenance, RepairJob, Uploads
from app.api.schemas import (
    AccountInfo,
    FileDetails,
    FilePage,
    Health,
    RepairStatus,
    SignIn,
    UploadDefaults,
    UploadPlan,
    UploadStatus,
    account_info,
    file_details,
    file_summary,
)
from app.api.sign_in import SignInError, SignIns, result_page
from app.api.streaming import CACHE_CONTROL, file_response, start_reading
from app.backends.base import StorageBackend
from app.bootstrap import build_vault
from app.config import Settings
from app.core.cache import DiskCache
from app.core.database import connect
from app.core.metrics import VaultCollector
from app.core.models import File
from app.core.placement import InsufficientSpaceError, Strategy
from app.core.thumbnails import add_missing_thumbnail, add_thumbnail
from app.core.vault import FileNotInVaultError, UnreadableFileError, Vault, VaultError
from app.observability import RequestObserver

WRITE_SIZE = 1024 * 1024
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

UploadId = Annotated[str, Query(pattern=r"^[A-Za-z0-9-]{8,64}$")]


class Services:
    """Everything the endpoints share."""

    def __init__(self, settings: Settings, backends: Mapping[str, StorageBackend]) -> None:
        self.settings = settings
        self.engine = connect(settings.database_url)
        cache = DiskCache(settings.cache_dir, settings.cache_size)
        self.vault = build_vault(settings, self.engine, backends, cache)
        self.uploads = Uploads()
        self.repair = RepairJob(self.vault)
        self.sign_ins = SignIns(settings, self.vault)
        self.maintenance = Maintenance(self.vault, settings)
        self.metrics = CollectorRegistry()
        self.metrics.register(VaultCollector(self.vault.sessions))
        self.thumbnail_lock = threading.Lock()
        self.without_thumbnail: set[str] = set()


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


def get_vault(request: Request) -> Vault:
    return get_services(request).vault


ServicesDep = Annotated[Services, Depends(get_services)]
VaultDep = Annotated[Vault, Depends(get_vault)]


def authorize(request: Request) -> None:
    """Runs before every endpoint that touches files. User login would be checked here.

    There is no login yet, so at least stop other websites from using the visitor's
    browser to change anything. Browsers set this header; scripts cannot forge it.
    """
    site = request.headers.get("sec-fetch-site", "same-origin")
    if request.method not in SAFE_METHODS and site not in ("same-origin", "none"):
        raise HTTPException(403, "requests from other websites are not allowed")


router = APIRouter(dependencies=[Depends(authorize)])
open_router = APIRouter()


@router.post(
    "/files",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"format": "binary"}}},
        }
    },
)
async def upload_file(
    request: Request,
    response: Response,
    services: ServicesDep,
    name: Annotated[str, Query(min_length=1, max_length=255)],
    replicas: Annotated[int | None, Query(ge=1)] = None,
    accept_fewer: bool = False,
    encrypt: bool | None = None,
    strategy: Strategy | None = None,
    upload_id: UploadId | None = None,
    background: bool = False,
) -> FileDetails | UploadStatus:
    """Store the request body as a file.

    It is first received into a temporary file, because it has to be hashed and may have to
    be sent to Drive several times. With an `upload_id`, `GET /uploads/{upload_id}` reports
    how much has reached Drive. With `background`, the answer comes as soon as the server has
    the whole file, and that address then also tells how the upload ended.
    """
    if background and not upload_id:
        raise HTTPException(422, "background uploads need an upload_id")
    # Clients may send a path; only the last part is the name.
    name = name.replace("\\", "/").rstrip("/").rpartition("/")[2]
    if not name or not name.isprintable():
        raise HTTPException(422, "invalid file name")
    settings = services.settings
    wanted = replicas or settings.replication_factor

    def store(path: Path) -> File:
        def send(copies: int) -> File:
            with path.open("rb") as source:
                return services.vault.upload(
                    source,
                    name,
                    copies,
                    desired_replicas=wanted,
                    encrypt=settings.encrypt_by_default if encrypt is None else encrypt,
                    strategy=strategy or settings.placement_strategy,
                    progress=lambda done, total: services.uploads.update(upload_id, done, total),
                )

        try:
            file = send(wanted)
        except InsufficientSpaceError as error:
            if not (accept_fewer and error.possible_replicas):
                raise
            file = send(error.possible_replicas)
        add_thumbnail(services.vault, file, path)
        return services.vault.get(file.id)

    folder = tempfile.TemporaryDirectory(prefix="chunkvault-")
    path = Path(folder.name) / "upload"
    try:
        await _receive(request, path)
    except BaseException as error:
        folder.cleanup()
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            raise HTTPException(507, "the server's own disk is full") from error
        raise

    def process() -> File:
        with folder:
            return services.uploads.track(upload_id, lambda: store(path))

    if background and upload_id:
        response.status_code = 202
        return services.uploads.start(upload_id, process)
    return file_details(await run_in_threadpool(process))


async def _receive(request: Request, path: Path) -> None:
    buffer = bytearray()
    with path.open("wb") as target:
        async for chunk in request.stream():
            buffer += chunk
            if len(buffer) >= WRITE_SIZE:
                await run_in_threadpool(target.write, bytes(buffer))
                buffer.clear()
        target.write(buffer)


@router.get("/uploads/{upload_id}")
def upload_status(upload_id: str, services: ServicesDep) -> UploadStatus:
    """Progress and, for an hour afterwards, the outcome."""
    status = services.uploads.get(upload_id)
    if status is None:
        raise HTTPException(404, "no upload is known under this ID")
    return status


@router.get("/upload-plan")
def plan_upload(
    services: ServicesDep,
    size: Annotated[int, Query(ge=0)],
    replicas: Annotated[int | None, Query(ge=1)] = None,
    encrypt: bool = False,
    strategy: Strategy | None = None,
) -> UploadPlan:
    """Check whether a file would fit, without storing anything."""
    wanted = replicas or services.settings.replication_factor
    try:
        plan = services.vault.plan_upload(
            size, wanted, encrypt, strategy or services.settings.placement_strategy
        )
    except InsufficientSpaceError as error:
        return UploadPlan(fits=False, possible_replicas=error.possible_replicas, parts=0)
    return UploadPlan(fits=True, possible_replicas=wanted, parts=len(plan))


@router.get("/upload-defaults")
def upload_defaults(services: ServicesDep) -> UploadDefaults:
    settings = services.settings
    return UploadDefaults(
        replication_factor=settings.replication_factor,
        encrypt=settings.encrypt_by_default,
        can_encrypt=services.vault.can_encrypt,
        strategy=settings.placement_strategy,
    )


@router.get("/files")
def list_files(
    vault: VaultDep,
    search: str = "",
    type: Annotated[
        list[Literal["image", "video", "audio", "text", "application"]], Query()
    ] = [],  # noqa: B006
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> FilePage:
    files, total = vault.search(search, tuple(type), offset, limit)
    return FilePage(items=[file_summary(file) for file in files], total=total)


@router.get("/files/{file_id}")
def get_file(file_id: str, vault: VaultDep) -> FileDetails:
    return file_details(vault.get(file_id))


@router.get("/files/{file_id}/view")
def view_file(file_id: str, request: Request, vault: VaultDep) -> Response:
    """Stream a file for display in the browser. Supports Range requests."""
    return file_response(vault, vault.get(file_id), request, "inline")


@router.get("/files/{file_id}/download")
def download_file(file_id: str, request: Request, vault: VaultDep) -> Response:
    """Stream a file to be saved. Supports Range requests."""
    return file_response(vault, vault.get(file_id), request, "attachment")


@router.get("/files/{file_id}/thumb")
def get_thumbnail(file_id: str, services: ServicesDep) -> Response:
    """A small WebP preview. Images stored without one get it on the first request."""
    vault = services.vault
    file = vault.get(file_id)
    if file.thumbnail is None and file.id not in services.without_thumbnail:
        with services.thumbnail_lock:
            file = vault.get(file_id)  # another request may have just created it
            if file.thumbnail is None:
                if add_missing_thumbnail(vault, file):
                    file = vault.get(file_id)
                else:
                    services.without_thumbnail.add(file.id)
    if file.thumbnail is None:
        raise HTTPException(404, "this file has no thumbnail")
    return StreamingResponse(
        start_reading(vault.read_thumbnail(file)),
        media_type="image/webp",
        headers={"Cache-Control": CACHE_CONTROL, "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/files/{file_id}", status_code=204)
def delete_file(file_id: str, vault: VaultDep) -> None:
    vault.delete(vault.get(file_id))


@router.get("/accounts")
def list_accounts(vault: VaultDep, refresh: bool = False) -> list[AccountInfo]:
    """Accounts as of the last check, at most about a minute ago, or now with `refresh`."""
    accounts = vault.refresh_accounts() if refresh else vault.known_accounts()
    return [account_info(account, vault.is_connected(account.name)) for account in accounts]


@router.post("/accounts/{name}/sign-in")
def start_sign_in(name: str, origin: str, services: ServicesDep) -> SignIn:
    """Connect a Google account under this name, or sign in to it again.

    Open the returned address in the browser. Google then goes to `/api/sign-in` at `origin`,
    the address of the web interface.
    """
    try:
        return SignIn(url=services.sign_ins.start(name, origin))
    except SignInError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/sign-in", include_in_schema=False)
def finish_sign_in(
    services: ServicesDep, state: str = "", code: str | None = None, error: str | None = None
) -> Response:
    """Google sends the browser here after the sign-in."""
    try:
        name, email = services.sign_ins.finish(state, code, error)
    except SignInError as problem:
        return result_page(
            "Not connected", f"{str(problem).rstrip('.')}. You can close this tab.", 400
        )
    return result_page("Connected", f"{email} is now connected as {name}. You can close this tab.")


@router.post("/repair", status_code=202)
def start_repair(services: ServicesDep, verify: bool = False) -> RepairStatus:
    """Start replacing missing copies. Follow the progress with `GET /repair`."""
    if not services.repair.start(verify):
        raise HTTPException(409, "a repair is already running")
    return services.repair.status


@router.get("/repair")
def repair_status(services: ServicesDep) -> RepairStatus:
    return services.repair.status


@open_router.get("/health")
def health(vault: VaultDep) -> Health:
    """Succeeds when the server and its database work, even if Google does not."""
    return Health(healthy_accounts=sum(account.healthy for account in vault.known_accounts()))


@open_router.get("/metrics", include_in_schema=False)
def prometheus_metrics(services: ServicesDep) -> Response:
    body = generate_latest(REGISTRY) + generate_latest(services.metrics)
    return Response(body, media_type=CONTENT_TYPE_LATEST)


def create_app(settings: Settings, backends: Mapping[str, StorageBackend]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = await run_in_threadpool(Services, settings, backends)
        app.state.services = services
        services.maintenance.start()
        try:
            yield
        finally:
            services.uploads.stop()
            await run_in_threadpool(services.maintenance.stop)
            services.engine.dispose()

    app = FastAPI(title="chunkvault", lifespan=lifespan)
    app.include_router(open_router)
    app.include_router(router)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestObserver)  # added last, so it also sees rejected requests

    @app.exception_handler(InsufficientSpaceError)
    async def no_space(_: Request, error: InsufficientSpaceError) -> JSONResponse:
        content = {"detail": str(error), "possible_replicas": error.possible_replicas}
        return JSONResponse(content, status_code=507)

    @app.exception_handler(VaultError)
    async def vault_error(_: Request, error: VaultError) -> JSONResponse:
        status = 400
        if isinstance(error, FileNotInVaultError):
            status = 404
        elif isinstance(error, UnreadableFileError):
            status = 502
        return JSONResponse({"detail": str(error)}, status_code=status)

    @app.exception_handler(ClientDisconnect)
    async def cancelled(_: Request, _error: ClientDisconnect) -> Response:
        return Response(status_code=499)  # nobody is listening; this is for the log

    return app
