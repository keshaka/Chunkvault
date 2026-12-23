"""Signing in to Google accounts and keeping their tokens on disk."""

import json
import os
import re
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow, InstalledAppFlow

from app.backends.base import AuthError

# The app can only see files it created itself.
SCOPES = ["https://www.googleapis.com/auth/drive.file"]

# Without these Google may omit the refresh token when reconnecting.
_OPTIONS = {"access_type": "offline", "prompt": "select_account consent"}


class TokenStore:
    """One <account name>.json file per connected account."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def path(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", name):
            raise ValueError("account names may only contain letters, digits, '-' and '_'")
        return self._directory / f"{name}.json"

    def names(self) -> list[str]:
        return sorted(path.stem for path in self._directory.glob("*.json"))

    def load(self, name: str) -> Credentials:
        try:
            info = json.loads(self.path(name).read_text(encoding="utf-8"))
            return Credentials.from_authorized_user_info(info)  # type: ignore[no-any-return,no-untyped-call]
        except (OSError, ValueError, AttributeError, GoogleAuthError) as error:
            raise AuthError(name, "its saved token is missing or damaged") from error

    def email(self, name: str) -> str | None:
        try:
            return self.load(name).account or None
        except AuthError:
            return None

    def save(self, name: str, credentials: Credentials) -> None:
        path = self.path(name)
        self._directory.mkdir(parents=True, exist_ok=True)
        # Replace the file in one step so a crash cannot leave half a token behind.
        temporary = path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(credentials.to_json())  # type: ignore[no-untyped-call]
        temporary.replace(path)

    def remove(self, name: str) -> None:
        self.path(name).unlink(missing_ok=True)


def sign_in(client_file: Path, *, open_browser: bool, bind: str, port: int) -> Credentials:
    """Run the browser sign-in. Google redirects back to http://localhost:<port>."""
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    credentials: Credentials = flow.run_local_server(
        bind_addr=bind, port=port, open_browser=open_browser, **_OPTIONS
    )
    return credentials


def start_sign_in(client_file: Path, redirect_uri: str) -> tuple[Flow, str, str]:
    """Return the sign-in, Google's address for it, and the `state` its answer will carry."""
    flow = Flow.from_client_secrets_file(str(client_file), SCOPES, redirect_uri=redirect_uri)
    url, state = flow.authorization_url(**_OPTIONS)
    return flow, url, state


def finish_sign_in(flow: Flow, code: str) -> Credentials:
    flow.fetch_token(code=code)
    credentials: Credentials = flow.credentials
    return credentials
