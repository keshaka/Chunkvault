"""Connecting Google accounts from the web interface."""

import html
import logging
import re
import threading
import time
from dataclasses import dataclass

from fastapi.responses import HTMLResponse
from google_auth_oauthlib.flow import Flow

from app.backends.accounts import ConnectedAccounts
from app.backends.base import BackendError
from app.backends.google_auth import TokenStore, finish_sign_in, start_sign_in
from app.bootstrap import connect_account
from app.config import Settings
from app.core.vault import Vault, VaultError

logger = logging.getLogger(__name__)

SIGN_IN_SECONDS = 15 * 60
MAX_PENDING = 20

# Google sends users of a "Desktop app" client back to their own computer only.
_LOCAL_ORIGIN = re.compile(r"http://(localhost|127\.0\.0\.1)(:\d{1,5})?")


class SignInError(Exception):
    """The message is meant for the user."""


@dataclass(frozen=True)
class _Pending:
    account: str
    flow: Flow
    started: float


class SignIns:
    """Sign-ins that were started here and that Google has not answered yet.

    Google's answer has to name one of them by its secret `state`. Otherwise another website
    could make the visitor's browser connect an account of the attacker's choice.
    """

    def __init__(self, settings: Settings, vault: Vault) -> None:
        self._settings = settings
        self._vault = vault
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()
        self._connecting = threading.Lock()

    def start(self, account: str, origin: str) -> str:
        """Return the address of Google's sign-in page."""
        if not isinstance(self._vault.backends, ConnectedAccounts):
            raise SignInError("this server uses simulated accounts, so none can be added")
        try:
            TokenStore(self._settings.token_dir).path(account)
        except ValueError as error:
            raise SignInError(str(error)) from error
        if not _LOCAL_ORIGIN.fullmatch(origin):
            raise SignInError(
                "Google only allows this sign-in if you open chunkvault at http://localhost, "
                "for example through a tunnel"
            )
        client_file = self._settings.credentials_file
        if not client_file.is_file():
            raise SignInError(
                f"{client_file.name} is missing on the server. "
                "See 'Google Cloud setup' in README.md."
            )
        try:
            flow, url, state = start_sign_in(client_file, f"{origin}/api/sign-in")
        except ValueError as error:
            raise SignInError(f"{client_file.name} is not a Google client file") from error
        now = time.monotonic()
        with self._lock:
            recent = [
                (key, pending)
                for key, pending in self._pending.items()
                if now - pending.started < SIGN_IN_SECONDS
            ]
            self._pending = dict(recent[-(MAX_PENDING - 1) :])
            self._pending[state] = _Pending(account, flow, now)
        return url

    def finish(self, state: str, code: str | None, refusal: str | None) -> tuple[str, str]:
        """Connect the account. Returns its name and email address."""
        with self._lock:
            pending = self._pending.pop(state, None)
        if pending is None or time.monotonic() - pending.started >= SIGN_IN_SECONDS:
            raise SignInError("this sign-in has expired or was already used; start a new one")
        if refusal or not code:
            raise SignInError(f"Google did not allow it ({refusal or 'no reason given'})")
        name = pending.account
        try:
            credentials = finish_sign_in(pending.flow, code)
            # One at a time, so one account cannot be connected under two names at once.
            with self._connecting:
                email = connect_account(self._settings, self._vault, name, credentials)
                backends = self._vault.backends
                if isinstance(backends, ConnectedAccounts):
                    backends.refresh(renewed=name)
        except (BackendError, VaultError) as error:
            raise SignInError(str(error)) from error
        except Exception as error:  # the OAuth libraries raise many unrelated types
            logger.exception("sign-in failed")
            raise SignInError("the sign-in failed; the server log has the details") from error
        self._vault.refresh_accounts()
        return name, email


def result_page(title: str, text: str, status: int = 200) -> HTMLResponse:
    """What the Google tab shows at the end."""
    title, text = html.escape(title), html.escape(text)
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; font: 16px/1.5 system-ui, sans-serif; }}
  main {{ max-width: 30rem; margin: 20vh auto; padding: 0 1rem; text-align: center; }}
</style>
<main><h1>{title}</h1><p>{text}</p></main>
""",
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "Referrer-Policy": "no-referrer",
        },
    )
