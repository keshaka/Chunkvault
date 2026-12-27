"""The set of connected accounts, which can change while the server runs."""

from collections.abc import Callable, Iterator, Mapping

from app.backends.base import StorageBackend
from app.backends.google_auth import TokenStore


class ConnectedAccounts(Mapping[str, StorageBackend]):
    """One backend per saved token. Call `refresh` to notice added or removed accounts."""

    def __init__(self, tokens: TokenStore, create: Callable[[str], StorageBackend]) -> None:
        self._tokens = tokens
        self._create = create
        self._backends: dict[str, StorageBackend] = {}
        self.refresh()

    def refresh(self, renewed: str | None = None) -> None:
        """`renewed` is an account that signed in again, so its old token must not be used."""
        # Replaced rather than changed, so other threads can keep iterating.
        kept = {name: backend for name, backend in self._backends.items() if name != renewed}
        self._backends = {
            name: kept.get(name) or self._create(name) for name in self._tokens.names()
        }

    def __getitem__(self, name: str) -> StorageBackend:
        return self._backends[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._backends)

    def __len__(self) -> int:
        return len(self._backends)
