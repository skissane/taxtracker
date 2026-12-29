"""Gmail's OAuth: connecting an account, and access tokens for a sync (issue #450).

Each mailbox has its own Google Cloud project, in Personal mode, with a Web
application OAuth client whose ID and secret are on its ``GmailConnection``.
``start`` builds the authorization URL, with PKCE, and ``finish`` swaps the
code the callback gets for a refresh token, after checking that the address
that granted access is the account's. ``access_token`` gives a sync a fresh
access token from the refresh token; access tokens are never stored.

It calls Google's OAuth endpoints with ``requests``, which is all the flow
needs, rather than ``google-auth-oauthlib``, which has no type hints.
"""

import base64
import dataclasses
import hashlib
import json
import secrets
import urllib.parse
from typing import Any

import requests

from lifetracker.mailtracker.models import GmailConnection

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
# Bigger than any client_secret_<client id>.json the console downloads.
MAX_CLIENT_SECRET_FILE_SIZE = 64 * 1024
_TIMEOUT_SECONDS = 30


class ConnectError(Exception):
    """Connecting failed; the message says why, for the admin to show."""


class NeedsReconnectError(Exception):
    """There's no usable refresh token, so the owner has to reconnect."""


class ClientRejectedError(Exception):
    """Google says the OAuth client ID or secret is wrong."""


class TokenError(Exception):
    """Google's token endpoint refused a request, or couldn't be reached."""

    def __init__(self, message: str, error: str = "") -> None:
        super().__init__(message)
        # The OAuth error code, such as "invalid_grant", if Google gave one.
        self.error = error


@dataclasses.dataclass(frozen=True)
class Authorization:
    """Where to send the owner, and what the callback needs to finish."""

    url: str
    state: str
    code_verifier: str


@dataclasses.dataclass(frozen=True)
class ClientSecretFile:
    """The fields of a downloaded ``client_secret_<client id>.json``."""

    client_id: str
    client_secret: str
    project_id: str


def console_url(client_id: str, project_id: str) -> str:
    """The OAuth client's page in the Google Cloud Console."""
    url = f"https://console.cloud.google.com/auth/clients/{urllib.parse.quote(client_id, safe='')}"
    # Without ?project= the console picks a project itself.
    if project_id:
        url += "?" + urllib.parse.urlencode({"project": project_id})
    return url


def message_url(email: str, message_id: str) -> str:
    """The message's page in Gmail's web UI, in the mailbox of ``email``.

    Gmail's web UI still accepts the API's hex message id, its old URL id,
    though that isn't documented.
    ``/u/<email>/`` gives a 404, and ``/u/<n>/`` depends on the order the
    browser signed in to its accounts.
    So ``?authuser=`` picks the account, and Gmail redirects to its ``/u/<n>/``.
    """
    query = urllib.parse.urlencode({"authuser": email})
    return f"https://mail.google.com/mail/?{query}#all/{urllib.parse.quote(message_id, safe='')}"


def parse_client_secret_file(content: bytes) -> ClientSecretFile:
    """A Web application client's fields from its downloaded JSON.

    Raises ``ValueError``, saying why, for anything else.
    """
    try:
        data = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError("Not a JSON file.") from e
    if not isinstance(data, dict):
        raise ValueError("Not a client secret file.")
    web = data.get("web")
    if not isinstance(web, dict):
        kinds = ", ".join(sorted(str(key) for key in data)) or "nothing"
        raise ValueError(f"Not a Web application client's file (it has: {kinds}).")
    fields = {name: web.get(name, "") for name in ("client_id", "client_secret", "project_id")}
    if not all(isinstance(value, str) for value in fields.values()):
        raise ValueError("Not a client secret file.")
    if not fields["client_id"] or not fields["client_secret"]:
        raise ValueError("The file has no client ID or client secret.")
    return ClientSecretFile(**fields)


def _code_challenge(code_verifier: str) -> str:
    """PKCE's S256 challenge for ``code_verifier`` (RFC 7636)."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start(connection: GmailConnection, redirect_uri: str) -> Authorization:
    """The authorization URL to send the owner to, for a refresh token."""
    state = secrets.token_urlsafe(32)
    # 64 bytes make 86 characters, inside RFC 7636's 43 to 128.
    code_verifier = secrets.token_urlsafe(64)
    query = {
        "client_id": connection.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "state": state,
        "code_challenge": _code_challenge(code_verifier),
        "code_challenge_method": "S256",
        "access_type": "offline",
        # So Google returns a refresh token even if access was granted before.
        "prompt": "consent",
        "login_hint": connection.account.email,
    }
    return Authorization(f"{AUTH_URI}?{urllib.parse.urlencode(query)}", state, code_verifier)


def _post_token(client_id: str, client_secret: str, **fields: str) -> dict[str, Any]:
    """POST ``fields`` to the token endpoint, with the client's credentials."""
    body = {"client_id": client_id, "client_secret": client_secret, **fields}
    try:
        response = requests.post(TOKEN_URI, data=body, timeout=_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        raise TokenError(f"Couldn't reach Google: {e}") from e
    try:
        data = response.json()
    except requests.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise TokenError(f"Google's token endpoint answered {response.status_code}, not with JSON.")
    if not response.ok or "error" in data:
        error = str(data.get("error", ""))
        description = data.get("error_description")
        raise TokenError(f"{error}: {description}" if description else error or str(response.status_code), error)
    return data


def _token_request(connection: GmailConnection, **fields: str) -> dict[str, Any]:
    """``_post_token`` with the connection's client.

    Raises ``DecryptionError`` if the client secret was stored with another key.
    """
    return _post_token(connection.client_id, connection.client_secret(), **fields)


def check_client(client_id: str, client_secret: str) -> None:
    """Check with Google that the client ID and secret are right, with no user.

    Google's OAuth clients have no client credentials grant, so this asks for
    a made-up refresh token: Google checks the client first, and answers
    ``invalid_client`` if it's wrong, else ``invalid_grant`` for the token.
    That isn't documented, but is widely relied on. Raises
    ``ClientRejectedError`` if Google rejects the client, and ``TokenError``
    if its answer is anything else, as then the client wasn't checked.
    """
    try:
        _post_token(client_id, client_secret, grant_type="refresh_token", refresh_token="lifetracker-client-check")
    except TokenError as e:
        if e.error == "invalid_grant":
            return
        if e.error in {"invalid_client", "unauthorized_client"}:
            raise ClientRejectedError(str(e)) from e
        raise
    raise TokenError("Google accepted a made-up refresh token.")


def _profile_email(access_token: str) -> str:
    """The address of the mailbox that ``access_token`` is for."""
    response = requests.get(PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=_TIMEOUT_SECONDS)
    response.raise_for_status()
    return str(response.json()["emailAddress"])


def finish(connection: GmailConnection, redirect_uri: str, code_verifier: str, code: str) -> str:
    """Swap the callback's ``code`` for the refresh token, and return it.

    ``code_verifier`` is ``start``'s. Raises ``ConnectError`` if Google
    refuses, or if access was granted for another mailbox than the account's.
    """
    try:
        tokens = _token_request(
            connection,
            grant_type="authorization_code",
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
        )
    except TokenError as e:
        raise ConnectError(f"Google refused the authorization: {e}") from e
    refresh_token = tokens.get("refresh_token")
    access_token = tokens.get("access_token")
    if not isinstance(refresh_token, str) or not refresh_token or not isinstance(access_token, str):
        raise ConnectError("Google returned no refresh token.")
    if SCOPE not in str(tokens.get("scope", "")).split():
        raise ConnectError("Access to read Gmail wasn't granted.")
    try:
        email = _profile_email(access_token)
    except (requests.RequestException, KeyError, ValueError) as e:
        raise ConnectError(f"Couldn't read the mailbox's address: {e}") from e
    if email.casefold() != connection.account.email.casefold():
        raise ConnectError(f"Access was granted for {email}, not {connection.account.email}.")
    return refresh_token


def access_token(connection: GmailConnection) -> str:
    """A fresh access token from the stored refresh token, for a sync.

    Raises ``NeedsReconnectError`` if there's no refresh token, or Google
    refuses it (``invalid_grant``: revoked, or expired), marking the connection
    ``needs_reconnect`` in that case. Raises ``TokenError`` for other failures,
    and ``DecryptionError`` if a secret was stored with another key.
    """
    refresh_token = connection.refresh_token()
    if not refresh_token or connection.needs_reconnect:
        raise NeedsReconnectError(connection.status())
    try:
        tokens = _token_request(connection, grant_type="refresh_token", refresh_token=refresh_token)
    except TokenError as e:
        if e.error != "invalid_grant":
            raise
        connection.needs_reconnect = True
        connection.save(update_fields=["needs_reconnect"])
        raise NeedsReconnectError(f"Google refused the refresh token ({e}): reconnect the account.") from e
    token = tokens.get("access_token")
    if not isinstance(token, str) or not token:
        raise TokenError("Google returned no access token.")
    return token
