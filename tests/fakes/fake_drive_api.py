"""Simulates the Google Drive v3 HTTP API at the transport level.

This lets tests run the real GoogleDriveBackend and Google client library offline.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httplib2

type Reply = tuple[httplib2.Response, bytes]

FOLDER_TYPE = "application/vnd.google-apps.folder"


def reply(status: int, body: object = b"", **headers: str) -> Reply:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    named = {key.replace("_", "-"): value for key, value in headers.items()}
    return httplib2.Response({"status": str(status), **named}), content


def api_error(status: int, reason: str = "") -> Reply:
    error = {"code": status, "message": reason, "errors": [{"reason": reason}]}
    return reply(status, {"error": error}, content_type="application/json")


@dataclass
class StoredFile:
    metadata: dict[str, Any]
    content: bytes = b""
    created: str = "2026-01-02T03:04:05.678Z"


@dataclass
class Upload:
    metadata: dict[str, Any]
    size: int
    received: bytearray = field(default_factory=bytearray)


class FakeDriveApi(httplib2.Http):  # type: ignore[misc]
    def __init__(self, email: str = "me@example.com", limit: int | None = 10**9) -> None:
        super().__init__()
        self.email = email
        self.limit = limit
        self.files: dict[str, StoredFile] = {}
        self.uploads: dict[str, Upload] = {}
        self.requests: list[tuple[str, str]] = []
        self.access_token = "good-token"
        self.refresh_works = True
        self.page_size = 1000
        self.partial_chunk: int | None = None
        self._failures: list[tuple[str, Reply | Exception]] = []

    def fail(self, match: str, failure: Reply | Exception, times: int = 1) -> None:
        """Fail the next `times` requests whose "METHOD url" contains `match`."""
        self._failures.extend([(match, failure)] * times)

    def objects(self) -> list[StoredFile]:
        return [f for f in self.files.values() if f.metadata.get("mimeType") != FOLDER_TYPE]

    def folders(self) -> list[StoredFile]:
        return [f for f in self.files.values() if f.metadata.get("mimeType") == FOLDER_TYPE]

    def request(
        self, uri: str, method: str = "GET", body: Any = None, headers: Any = None, **_: Any
    ) -> Reply:
        headers = {key.lower(): value for key, value in (headers or {}).items()}
        body = body.read() if hasattr(body, "read") else (body or b"")
        body = body.encode() if isinstance(body, str) else body
        self.requests.append((method, uri))

        for index, (match, failure) in enumerate(self._failures):
            if match in f"{method} {uri}":
                del self._failures[index]
                if isinstance(failure, Exception):
                    raise failure
                return failure

        url = urlsplit(uri)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path == "/token":
            return self._token()
        if headers.get("authorization") != f"Bearer {self.access_token}":
            return api_error(401, "authError")
        if url.path.endswith("/about"):
            return self._about()
        if "upload_id" in query:
            return self._continue_upload(query["upload_id"], headers, body)
        if url.path.startswith("/upload/"):
            return self._start_upload(query, headers, body)
        if url.path.endswith("/files"):
            return self._list(query) if method == "GET" else self._create(json.loads(body))
        return self._file(method, url.path.rpartition("/")[2], headers)

    def _token(self) -> Reply:
        if not self.refresh_works:
            return reply(400, {"error": "invalid_grant"}, content_type="application/json")
        token = {"access_token": self.access_token, "expires_in": 3600, "token_type": "Bearer"}
        return reply(200, token, content_type="application/json")

    def _used(self) -> int:
        return sum(len(file.content) for file in self.files.values())

    def _about(self) -> Reply:
        quota = {"usage": str(self._used())}
        if self.limit is not None:
            quota["limit"] = str(self.limit)
        return reply(200, {"user": {"emailAddress": self.email}, "storageQuota": quota})

    def _create(self, metadata: dict[str, Any], content: bytes = b"") -> Reply:
        if self.limit is not None and self._used() + len(content) > self.limit:
            return api_error(403, "storageQuotaExceeded")
        if any(parent not in self.files for parent in metadata.get("parents", [])):
            return api_error(404, "notFound")
        file_id = uuid.uuid4().hex
        self.files[file_id] = StoredFile(metadata, content)
        return reply(200, {"id": file_id, "size": str(len(content))})

    def _list(self, query: dict[str, str]) -> Reply:
        parent = re.match(r"'(\w+)' in parents", query["q"])
        if parent:
            start = int(query.get("pageToken", 0))
            children = [
                {
                    "id": file_id,
                    "name": file.metadata["name"],
                    "size": str(len(file.content)),
                    "createdTime": file.created,
                }
                for file_id, file in self.files.items()
                if parent[1] in file.metadata.get("parents", [])
            ]
            page: dict[str, Any] = {"files": children[start : start + self.page_size]}
            if start + self.page_size < len(children):
                page["nextPageToken"] = str(start + self.page_size)
            return reply(200, page)
        quoted = re.search(r"name = '((?:[^'\\]|\\.)*)'", query["q"])
        assert quoted
        name = re.sub(r"\\(.)", r"\1", quoted[1])
        found = [
            {"id": file_id}
            for file_id, file in self.files.items()
            if file in self.folders() and file.metadata["name"] == name
        ]
        return reply(200, {"files": found})

    def _start_upload(self, query: dict[str, str], headers: dict[str, str], body: bytes) -> Reply:
        if query["uploadType"] == "multipart":
            boundary = re.search(r'boundary="?([^";]+)', headers["content-type"])
            assert boundary
            _, metadata, media, _ = body.split(b"--" + boundary[1].encode())
            content = media.partition(b"\n\n")[2].removesuffix(b"\n")
            return self._create(json.loads(metadata.partition(b"\n\n")[2]), content)
        size = int(headers["x-upload-content-length"])
        if self.limit is not None and self._used() + size > self.limit:
            return api_error(403, "storageQuotaExceeded")
        upload_id = uuid.uuid4().hex
        self.uploads[upload_id] = Upload(json.loads(body), size)
        location = f"https://www.googleapis.com/upload/drive/v3/files?upload_id={upload_id}"
        return reply(200, location=location)

    def _continue_upload(self, upload_id: str, headers: dict[str, str], body: bytes) -> Reply:
        upload = self.uploads.get(upload_id)
        if upload is None:
            return api_error(404, "notFound")
        sent = re.fullmatch(r"bytes (\d+)-\d+/\d+", headers["content-range"])
        if sent:
            assert int(sent[1]) == len(upload.received), "client resumed at the wrong position"
            if self.partial_chunk is not None:
                # The connection drops after only part of the chunk has arrived.
                upload.received += body[: self.partial_chunk]
                self.partial_chunk = None
                raise ConnectionResetError("simulated")
            upload.received += body
        if len(upload.received) == upload.size:
            del self.uploads[upload_id]
            return self._create(upload.metadata, bytes(upload.received))
        if upload.received:
            return reply(308, range=f"bytes=0-{len(upload.received) - 1}")
        return reply(308)

    def _file(self, method: str, file_id: str, headers: dict[str, str]) -> Reply:
        file = self.files.get(file_id)
        if file is None:
            return api_error(404, "notFound")
        if method == "DELETE":
            del self.files[file_id]
            return reply(204)
        wanted = re.fullmatch(r"bytes=(\d+)-(\d+)", headers["range"])
        assert wanted
        first, last = int(wanted[1]), int(wanted[2])
        total = len(file.content)
        if first >= total:
            return api_error(416, "requestedRangeNotSatisfiable")
        block = file.content[first : last + 1]
        content_range = f"bytes {first}-{first + len(block) - 1}/{total}"
        return reply(206, block, content_range=content_range)
