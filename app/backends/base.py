"""The contract every storage backend implements. One backend is one account."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class BackendError(Exception):
    """A storage account could not complete an operation."""


class BackendUnavailableError(BackendError):
    """The account cannot be reached."""


class RateLimitError(BackendError):
    """The account is throttling requests."""


class QuotaExceededError(BackendError):
    """The account has no room left."""


class ObjectNotFoundError(BackendError):
    """The object does not exist in the account."""


class AuthError(BackendError):
    """The account's sign-in is no longer valid and the user has to renew it."""

    def __init__(self, account: str, problem: str) -> None:
        super().__init__(
            f"cannot sign in to {account}: {problem}. Run: chunkvault connect-gdrive {account}"
        )


class ReadableStream(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...

    def seek(self, offset: int, whence: int = 0, /) -> int: ...

    def tell(self) -> int: ...


@dataclass(frozen=True)
class ByteRange:
    """An inclusive byte range, like an HTTP Range header."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if not 0 <= self.start <= self.end:
            raise ValueError(f"invalid byte range {self.start}-{self.end}")


@dataclass(frozen=True)
class Quota:
    limit: int
    used: int

    @property
    def free(self) -> int:
        return max(0, self.limit - self.used)


@dataclass(frozen=True)
class StoredObject:
    id: str
    name: str
    size: int
    created: datetime


class StorageBackend(ABC):
    @abstractmethod
    def put(self, object_id: str, stream: ReadableStream, size: int) -> str:
        """Store exactly `size` bytes from `stream` and return the remote ID."""

    @abstractmethod
    def get(self, remote_id: str, byte_range: ByteRange | None = None) -> Iterator[bytes]:
        """Yield the object, or part of it, in small blocks."""

    @abstractmethod
    def delete(self, remote_id: str) -> None: ...

    @abstractmethod
    def list_objects(self) -> Iterator[StoredObject]:
        """Yield everything the app has stored in this account."""

    @abstractmethod
    def quota(self) -> Quota: ...

    @abstractmethod
    def health_check(self) -> bool: ...

    def free_space(self) -> int:
        return self.quota().free
