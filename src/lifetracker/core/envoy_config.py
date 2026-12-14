"""Envoy's config, filled in from Django's settings and URLconf.

Envoy, the authenticating front proxy (issue #176), can't read environment
variables, and what it checks has to agree with Django: the requests that need
no login (``auth_whitelist``), the JWT's issuer, audience and cookie name, and
where the public key is (``jwt_auth``). So its config, ``envoy/envoy.yaml``, is
a template, and ``render()`` fills it in. ``docker-entrypoint.sh`` does that at
startup via the ``envoy_config`` management command, then starts Envoy.

Each ``@NAME@`` placeholder is replaced with a JSON value, which is valid YAML,
so nothing needs escaping.
"""

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from django.conf import settings
from django.urls import reverse

from lifetracker.core import api_tokens, jwt_auth
from lifetracker.core.auth_whitelist import auth_whitelist

# The name of jwt_authn's provider in the template.
JWT_PROVIDER = "django"

_PLACEHOLDER = re.compile(r"@([A-Z_]+)@")


def _method_header(method: str) -> dict[str, Any]:
    return {"name": ":method", "string_match": {"exact": method}}


def jwt_rules() -> list[dict[str, Any]]:
    """jwt_authn's rules: the whitelist, needing no JWT, then the REST API,
    needing a JWT for a session or an API token (``api_tokens``), then
    everything else, needing a session's JWT (the provider's own audience).

    One whitelist rule per path and method, each matched exactly, so it's plain
    from the config what each lets through. The last rule's ``prefix`` is the
    same as the route's, so every request that reaches gunicorn matched some
    rule. An API token anywhere else is a JWT for the wrong audience, so gets a
    403.
    """
    rules: list[dict[str, Any]] = []
    for entry in auth_whitelist():
        match = {"prefix" if entry.prefix else "path": entry.path}
        for method in entry.methods:
            rules.append({"match": {**match, "headers": [_method_header(method)]}})
    api_audiences = [jwt_auth.JWT_AUDIENCE, api_tokens.API_AUDIENCE]
    rules.append(
        {
            "match": {"prefix": api_tokens.API_PATH_PREFIX},
            "requires": {"provider_and_audiences": {"provider_name": JWT_PROVIDER, "audiences": api_audiences}},
        }
    )
    rules.append({"match": {"prefix": "/"}, "requires": {"provider_name": JWT_PROVIDER}})
    return rules


def login_redirect() -> str:
    """The Location for a request without a valid JWT.

    The Lua filter in the template puts the percent-encoded path and query
    string in the ``lifetracker`` dynamic metadata's ``next``.
    """
    login_path = reverse("admin:login")
    # A literal "%" would start a formatter command operator.
    if "%" in login_path:
        raise ValueError(f"The login path can't contain %: {login_path}")
    return f"{login_path}?next=%DYNAMIC_METADATA(lifetracker:next)%"


def _port(name: str, value: int) -> int:
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be from 1 to 65535: {value}")
    return value


def render(template: str, *, listen_host: str, listen_port: int, upstream_port: int, request_log: str | Path) -> str:
    """``template`` with every placeholder filled in. ``request_log`` is the
    file Envoy logs every request to, for ``client_ips``.

    Raises ``ValueError`` if ``listen_host`` isn't an IP address, either port
    isn't from 1 to 65535, the two ports are the same, or the template has a
    placeholder this doesn't know.
    """
    try:
        ipaddress.ip_address(listen_host)
    except ValueError:
        raise ValueError(f"The listen host must be an IP address: {listen_host}")
    _port("The listen port", listen_port)
    _port("The upstream port", upstream_port)
    if listen_port == upstream_port:
        raise ValueError(f"The listen and upstream ports must differ: {listen_port}")
    values = {
        "LISTEN_HOST": listen_host,
        "LISTEN_PORT": listen_port,
        "UPSTREAM_PORT": upstream_port,
        "JWT_ISSUER": jwt_auth.JWT_ISSUER,
        "JWT_AUDIENCE": jwt_auth.JWT_AUDIENCE,
        "JWT_COOKIE": jwt_auth.JWT_COOKIE_NAME,
        "JWKS_FILE": str(settings.LIFETRACKER_JWT_JWKS_FILE),
        "JWT_RULES": jwt_rules(),
        "LOGIN_REDIRECT": login_redirect(),
        "REQUEST_LOG": str(request_log),
    }

    def replace(match: re.Match[str]) -> str:
        try:
            return json.dumps(values[match[1]])
        except KeyError:
            raise ValueError(f"Unknown placeholder in the template: {match[0]}")

    return _PLACEHOLDER.sub(replace, template)
