"""Long-lived tokens for the REST API (issue #46), and its authentication.

An API token is a JWT signed with the same key as the browser sessions' tokens
(``jwt_auth``), but with its own audience, ``API_AUDIENCE``, so neither kind
can stand in for the other: Envoy's ``api`` provider accepts these only under
``API_PATH_PREFIX`` (see ``envoy_config``), and Django's ``token_problem``
checks the audience again.

Unlike a session's token, an API token isn't tied to anything that ends on its
own, so each has an ``APIToken`` row, keyed by its ``jti``, which records its
scope and can be revoked. Envoy can't see that row, so it's Django that turns
away a revoked token, or one whose scope doesn't allow the request.

The token is shown once, when ``create_token`` makes it (the ``api_token``
management command, or the admin's API token page), and never stored.
"""

import datetime
import logging
import secrets
from typing import Any, override

import jwt
from django.contrib.auth.models import User
from django.http import HttpRequest
from django.utils import timezone
from ninja.security import HttpBearer, SessionAuthSuperUser

from lifetracker.core import jwt_auth
from lifetracker.core.models import APIToken

logger = logging.getLogger(__name__)

API_AUDIENCE = "lifetracker-api"
# Envoy accepts API tokens only under this prefix (see envoy_config).
API_PATH_PREFIX = "/api/"
# How long a new token lasts unless asked otherwise.
DEFAULT_DAYS = 365
# Methods a read-only token may use.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_token(user: User, name: str, *, scope: str, expires_at: datetime.datetime) -> tuple[APIToken, str]:
    """A new ``APIToken`` row for ``user``, and its signed JWT."""
    if scope not in dict(APIToken.SCOPE_CHOICES):
        raise ValueError(f"Unknown scope: {scope}")
    row = APIToken.objects.create(
        user=user, name=name, jti=secrets.token_urlsafe(16), scope=scope, expires_at=expires_at
    )
    key, kid = jwt_auth.signing_key()
    claims = {
        "iss": jwt_auth.JWT_ISSUER,
        "aud": API_AUDIENCE,
        "sub": str(user.pk),
        "jti": row.jti,
        "scope": scope,
        "iat": row.created_at,
        "exp": expires_at,
    }
    return row, jwt.encode(claims, key, algorithm=jwt_auth.JWT_ALGORITHM, headers={"kid": kid})


def token_problem(token: str, method: str) -> tuple[APIToken | None, str | None]:
    """``token``'s ``APIToken`` and ``None`` if it allows a ``method`` request,
    else ``None`` and why it doesn't."""
    key, _ = jwt_auth.signing_key()
    try:
        claims = jwt.decode(
            token,
            key.public_key(),
            algorithms=[jwt_auth.JWT_ALGORITHM],
            audience=API_AUDIENCE,
            issuer=jwt_auth.JWT_ISSUER,
            options={"require": ["exp", "sub", "jti"]},
        )
    except jwt.InvalidTokenError as e:
        return None, str(e)
    row = APIToken.objects.select_related("user").filter(jti=claims["jti"]).first()
    if row is None:
        return None, "it isn't a known token"
    if row.revoked_at is not None:
        return None, "it's been revoked"
    if str(row.user_id) != claims["sub"]:
        return None, "it's for another user"
    if not (row.user.is_active and row.user.is_superuser):
        return None, "its user isn't an active superuser"
    if row.scope != APIToken.SCOPE_READ_WRITE and method not in SAFE_METHODS:
        return None, f"its scope ({row.scope}) doesn't allow {method}"
    return row, None


def revoke(row: APIToken) -> bool:
    """Revoke ``row``'s token; ``False`` if it already was."""
    if row.revoked_at is not None:
        return False
    row.revoked_at = timezone.now()
    row.save(update_fields=["revoked_at"])
    return True


class APITokenAuth(HttpBearer):
    """Ninja auth: an ``Authorization: Bearer`` API token.

    On success, ``request.auth`` is the ``APIToken``. ``request.user`` is left
    as it was (anonymous, for a client with no session): were it the token's
    user, ``JWTCookieMiddleware`` would give the client a session's JWT
    cookie. A token that fails is logged, and the request gets a 401.
    """

    @override
    def authenticate(self, request: HttpRequest, token: str) -> Any:
        row, problem = token_problem(token, request.method or "")
        if row is None:
            logger.warning("Rejected API token: %s", problem)
            return None
        return row


# Every API endpoint accepts an API token or a logged-in superuser's session
# (so the API can be tried from the browser; Ninja checks CSRF for unsafe
# methods with a session). The API's data is what the admin shows superusers.
API_AUTH = [APITokenAuth(), SessionAuthSuperUser()]
