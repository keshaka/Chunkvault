"""Google Drive storage. Each connected Google account is one backend."""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from http.client import HTTPException
from typing import Any

import httplib2
from google.auth.exceptions import GoogleAuthError, RefreshError
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp, Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload, build_http

from app.backends.base import (
    AuthError,
    BackendError,
    BackendUnavailableError,
    ByteRange,
    ObjectNotFoundError,
    Quota,
    QuotaExceededError,
    RateLimitError,
    ReadableStream,
    StorageBackend,
    StoredObject,
)
from app.backends.google_auth import TokenStore
from app.backends.retry import retry_transient
from app.core import metrics
from app.core.streams import StreamSlice

MIB = 1024 * 1024
RESUMABLE_THRESHOLD = 5 * MIB
CHUNK_SIZE = 8 * MIB  # Drive requires a multiple of 256 KiB
FOLDER_TYPE = "application/vnd.google-apps.folder"
UNLIMITED = 2**60  # reported for accounts without a storage limit

# The client library logs every failed attempt, including ones that are retried here.
logging.getLogger("googleapiclient.http").setLevel(logging.ERROR)


class GoogleDriveBackend(StorageBackend):
    def __init__(
        self,
        name: str,
        tokens: TokenStore,
        folder_name: str,
        *,
        credentials: Credentials | None = None,
        http_factory: Callable[[], httplib2.Http] = build_http,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = name
        self._tokens = tokens
        self._folder_name = folder_name
        self._credentials = credentials
        self._http_factory = http_factory
        self._sleep = sleep
        self._lock = threading.RLock()
        self._folder_id: str | None = None
        self._local = threading.local()  # httplib2 connections are not thread-safe
        self._drive: Any = build("drive", "v3", http=http_factory(), static_discovery=True)

    # StorageBackend

    def put(self, object_id: str, stream: ReadableStream, size: int) -> str:
        media = MediaIoBaseUpload(
            StreamSlice(stream, stream.tell(), size),
            mimetype="application/octet-stream",
            chunksize=CHUNK_SIZE,
            resumable=size > RESUMABLE_THRESHOLD,
        )
        try:
            request = self._drive.files().create(
                body={"name": object_id, "parents": [self._folder()]},
                media_body=media,
                fields="id,size",
            )
            created = self._upload(request) if media.resumable() else self._execute(request)
        except ObjectNotFoundError as error:
            # The folder was deleted or the upload session expired: start clean next time.
            self._folder_id = None
            raise BackendUnavailableError(f"{self.name}: the upload target is gone") from error
        if int(created["size"]) != size:
            self.delete(created["id"])
            raise BackendError(f"{self.name}: stored {created['size']} of {size} bytes")
        return str(created["id"])

    def get(self, remote_id: str, byte_range: ByteRange | None = None) -> Iterator[bytes]:
        """Fetch chunk by chunk, so a failure only repeats the current chunk."""
        position = byte_range.start if byte_range else 0
        end = byte_range.end + 1 if byte_range else None
        while end is None or position < end:
            last = position + CHUNK_SIZE if end is None else min(end, position + CHUNK_SIZE)
            block, total = self._fetch(remote_id, position, last - 1)
            if block:
                yield block
            position += len(block)
            if not block or position >= total:
                return

    def delete(self, remote_id: str) -> None:
        """Delete permanently; objects in the bin would still use up quota."""
        self._execute(self._drive.files().delete(fileId=remote_id))

    def list_objects(self) -> Iterator[StoredObject]:
        page_token = None
        while True:
            page = self._execute(
                self._drive.files().list(
                    q=f"'{self._folder()}' in parents and trashed = false",
                    pageSize=1000,
                    pageToken=page_token,
                    fields="nextPageToken,files(id,name,size,createdTime)",
                )
            )
            for item in page["files"]:
                yield StoredObject(
                    id=item["id"],
                    name=item["name"],
                    size=int(item.get("size", 0)),
                    created=datetime.fromisoformat(item["createdTime"]),
                )
            page_token = page.get("nextPageToken")
            if not page_token:
                return

    def quota(self) -> Quota:
        quota = self._about()["storageQuota"]
        # "usage" includes Gmail and Google Photos.
        return Quota(limit=int(quota.get("limit", UNLIMITED)), used=int(quota["usage"]))

    def health_check(self) -> bool:
        try:
            self._about()
        except BackendError:
            return False
        return True

    def email(self) -> str:
        return str(self._about()["user"]["emailAddress"])

    # Requests

    def _about(self) -> Any:
        return self._execute(
            self._drive.about().get(fields="user(emailAddress),storageQuota(limit,usage)")
        )

    def _folder(self) -> str:
        with self._lock:
            if self._folder_id is None:
                name = self._folder_name.replace("\\", "\\\\").replace("'", "\\'")
                query = (
                    f"name = '{name}' and mimeType = '{FOLDER_TYPE}' "
                    "and 'root' in parents and trashed = false"
                )
                files = self._drive.files()
                found = self._execute(
                    files.list(q=query, orderBy="createdTime", pageSize=1, fields="files(id)")
                )["files"]
                folder = (
                    found[0]
                    if found
                    else self._execute(
                        files.create(
                            body={"name": self._folder_name, "mimeType": FOLDER_TYPE}, fields="id"
                        )
                    )
                )
                self._folder_id = str(folder["id"])
            return self._folder_id

    def _upload(self, request: Any) -> Any:
        """Send a resumable upload. After an error the client library asks Drive how
        much arrived and continues from there."""
        response = None
        while response is None:
            _, response = self._call(lambda: request.next_chunk(http=self._http()))
        return response

    def _fetch(self, remote_id: str, first: int, last: int) -> tuple[bytes, int]:
        """Return the requested bytes and the object's total size."""
        request = self._drive.files().get_media(fileId=remote_id)
        request.headers["Range"] = f"bytes={first}-{last}"
        headers: dict[str, str] = {}
        request.add_response_callback(headers.update)

        def send() -> bytes:
            try:
                return bytes(request.execute(http=self._http()))
            except HttpError as error:
                if error.resp.status == 416:  # nothing there, such as in an empty file
                    return b""
                raise

        block = self._call(send)
        if headers.get("status") == "200":  # Drive ignored the range and sent everything
            return block[first : last + 1], len(block)
        total = headers.get("content-range", "").rpartition("/")[2]
        return block, int(total) if total.isdigit() else first + len(block)

    def _execute(self, request: Any) -> Any:
        return self._call(lambda: request.execute(http=self._http()))

    def _call[T](self, send: Callable[[], T]) -> T:
        def translated() -> T:
            try:
                return send()
            except RefreshError as error:
                if error.retryable:
                    raise BackendUnavailableError(f"{self.name}: {error}") from error
                # Read the token file again next time; the user may have signed in anew.
                self._credentials = None
                raise AuthError(self.name, "Google no longer accepts its token") from error
            except HttpError as error:
                raise self._translate(error) from error
            except (OSError, httplib2.HttpLib2Error, HTTPException, GoogleAuthError) as error:
                raise BackendUnavailableError(
                    f"{self.name}: cannot reach Google Drive ({error})"
                ) from error

        def counted() -> T:
            try:
                return translated()
            except BackendError as error:
                metrics.DRIVE_ERRORS.labels(self.name, type(error).__name__).inc()
                raise

        def pause(delay: float) -> None:
            metrics.DRIVE_RETRIES.labels(self.name).inc()
            self._sleep(delay)

        return retry_transient(counted, pause)

    def _http(self) -> AuthorizedHttp:
        if not hasattr(self._local, "http"):
            self._local.http = self._http_factory()
        transport = self._local.http
        with self._lock:
            if self._credentials is None:
                self._credentials = self._tokens.load(self.name)
            if not self._credentials.valid:
                self._credentials.refresh(Request(transport))  # type: ignore[no-untyped-call]
                # Do not bring back an account that was disconnected in the meantime.
                if self._tokens.path(self.name).exists():
                    self._tokens.save(self.name, self._credentials)
            return AuthorizedHttp(self._credentials, http=transport)

    def _translate(self, error: HttpError) -> BackendError:
        status = int(error.resp.status)
        reason = _reason(error)
        message = f"{self.name}: Drive answered {status} {reason}".rstrip()
        if status == 401:
            return AuthError(self.name, "Google rejected its token")
        if status == 404:
            return ObjectNotFoundError(message)
        if status == 429 or reason in {"rateLimitExceeded", "userRateLimitExceeded"}:
            return RateLimitError(message)
        # Waiting a few seconds does not help with these, but another account does.
        if reason in {"storageQuotaExceeded", "dailyLimitExceeded", "quotaExceeded"}:
            return QuotaExceededError(message)
        if status >= 500 or status == 408:
            return BackendUnavailableError(message)
        return BackendError(message)


def _reason(error: HttpError) -> str:
    try:
        return str(json.loads(error.content)["error"]["errors"][0]["reason"])
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
