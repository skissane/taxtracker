"""Tests for Envoy's config (core/envoy_config.py and envoy/envoy.yaml).

``EnvoyAuthTests`` runs the real Envoy, with the config the entrypoint would
write, in front of a fake upstream that echoes each request it gets. It runs
the ``envoy`` binary at ``$LIFETRACKER_ENVOY`` if that's set, else the Envoy
image the Dockerfile names, with ``docker run --network host`` (on macOS, this
needs Docker Desktop's host networking turned on). It's skipped if Docker isn't
available, unless ``LIFETRACKER_REQUIRE_ENVOY`` is set, as it is in CI.
"""

import datetime
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any, override
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from lifetracker.core import api_tokens, client_ips, envoy_config, jwt_auth
from lifetracker.core.auth_whitelist import auth_whitelist

REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "manage.py").exists())
TEMPLATE = (REPO_ROOT / "envoy" / "envoy.yaml").read_text(encoding="utf-8")


def _render(**kwargs: Any) -> str:
    return envoy_config.render(
        TEMPLATE,
        **{
            "listen_host": "0.0.0.0",
            "listen_port": 8000,
            "upstream_port": 8001,
            "request_log": "/dev/null",
            **kwargs,
        },
    )


class EnvoyConfigRenderTests(SimpleTestCase):
    def test_fills_in_every_placeholder(self) -> None:
        config = _render()
        self.assertNotRegex(config, r"@[A-Z_]+@")
        self.assertIn('address: "0.0.0.0"\n          port_value: 8000\n', config)
        self.assertIn("address: 127.0.0.1\n                      port_value: 8001\n", config)
        self.assertIn(f'issuer: "{jwt_auth.JWT_ISSUER}"', config)
        self.assertIn(f'audiences: ["{jwt_auth.JWT_AUDIENCE}"]', config)
        self.assertIn(f'from_cookies: ["{jwt_auth.JWT_COOKIE_NAME}"]', config)

    def test_request_log(self) -> None:
        config = _render(request_log=Path("/tmp/requests.jsonl"))
        self.assertIn('path: "/tmp/requests.jsonl"', config)

    def test_jwks_file_comes_from_settings(self) -> None:
        with override_settings(LIFETRACKER_JWT_JWKS_FILE=Path('/keys/"odd".json')):
            config = _render()
        self.assertIn(r'filename: "/keys/\"odd\".json"', config)

    def test_rules_whitelist_each_path_and_method_then_the_api_then_require_the_jwt(self) -> None:
        rules = envoy_config.jwt_rules()
        expected = [(entry.path, entry.prefix, method) for entry in auth_whitelist() for method in entry.methods]
        self.assertEqual(
            [
                (
                    rule["match"].get("path", rule["match"].get("prefix")),
                    "prefix" in rule["match"],
                    rule["match"]["headers"][0]["string_match"]["exact"],
                )
                for rule in rules[:-2]
            ],
            expected,
        )
        self.assertTrue(all("requires" not in rule for rule in rules[:-2]))
        self.assertEqual(
            rules[-2],
            {
                "match": {"prefix": "/api/"},
                "requires": {
                    "provider_and_audiences": {
                        "provider_name": envoy_config.JWT_PROVIDER,
                        "audiences": ["lifetracker-web", "lifetracker-api"],
                    }
                },
            },
        )
        self.assertEqual(
            rules[-1],
            {
                "match": {"prefix": "/"},
                "requires": {"provider_name": envoy_config.JWT_PROVIDER},
            },
        )
        self.assertIn(f"rules: {json.dumps(rules)}\n", _render())

    def test_login_redirect(self) -> None:
        self.assertEqual(
            envoy_config.login_redirect(),
            reverse("admin:login") + "?next=%DYNAMIC_METADATA(lifetracker:next)%",
        )

    def test_login_redirect_rejects_percent_in_login_path(self) -> None:
        # It would start a formatter command operator in Envoy's Location.
        with (
            mock.patch.object(envoy_config, "reverse", return_value="/log%20in/"),
            self.assertRaisesMessage(ValueError, "/log%20in/"),
        ):
            envoy_config.login_redirect()

    def test_rejects_bad_settings(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"listen_host": "localhost"}, "The listen host must be an IP address"),
            ({"listen_host": "0.0.0.0/"}, "The listen host must be an IP address"),
            ({"listen_port": 0}, "The listen port must be from 1 to 65535: 0"),
            ({"upstream_port": 65536}, "The upstream port must be from 1 to 65535"),
            (
                {"listen_port": 8001, "upstream_port": 8001},
                "The listen and upstream ports must differ: 8001",
            ),
        ]
        for kwargs, message in cases:
            with self.subTest(**kwargs), self.assertRaisesMessage(ValueError, message):
                _render(**kwargs)

    def test_rejects_unknown_placeholder(self) -> None:
        with self.assertRaisesMessage(ValueError, "@NOPE@"):
            envoy_config.render(
                "x: @NOPE@\n",
                listen_host="::",
                listen_port=1,
                upstream_port=2,
                request_log="/dev/null",
            )


class EnvoyConfigCommandTests(SimpleTestCase):
    def test_writes_config_and_creates_key(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            temp = Path(tempdir)
            jwks = temp / "jwks.json"
            output = temp / "envoy.yaml"
            with override_settings(
                LIFETRACKER_JWT_PRIVATE_KEY_FILE=temp / "key.pem",
                LIFETRACKER_JWT_JWKS_FILE=jwks,
            ):
                call_command(
                    "envoy_config",
                    str(REPO_ROOT / "envoy" / "envoy.yaml"),
                    str(output),
                    "--listen-host=127.0.0.1",
                    "--listen-port=9000",
                    "--upstream-port=9001",
                )
                expected = _render(listen_host="127.0.0.1", listen_port=9000, upstream_port=9001)
            self.assertEqual(output.read_text(), expected)
            self.assertTrue(jwks.exists())

    def test_request_log_when_recording_client_ips(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            temp = Path(tempdir)
            request_log = temp / "requests.jsonl"
            request_log.write_text("last run's\n")
            output = temp / "envoy.yaml"
            environ = {
                "LIFETRACKER_CLIENT_IP_DB": str(temp / "client_ips.sqlite3"),
                "LIFETRACKER_CLIENT_IP_REQUEST_LOG": str(request_log),
            }
            with mock.patch.dict(os.environ, environ):
                call_command(
                    "envoy_config",
                    str(REPO_ROOT / "envoy" / "envoy.yaml"),
                    str(output),
                    "--listen-host=127.0.0.1",
                    "--listen-port=9000",
                    "--upstream-port=9001",
                )
            self.assertIn(f'path: "{request_log}"', output.read_text())
            # Deleted, so the collector doesn't count last run's lines again.
            self.assertFalse(request_log.exists())

    def test_reports_bad_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            output = Path(tempdir) / "envoy.yaml"
            with self.assertRaisesMessage(CommandError, "The listen and upstream ports must differ: 9000"):
                call_command(
                    "envoy_config",
                    str(REPO_ROOT / "envoy" / "envoy.yaml"),
                    str(output),
                    "--listen-host=127.0.0.1",
                    "--listen-port=9000",
                    "--upstream-port=9000",
                )
            self.assertFalse(output.exists())


def _envoy_image() -> str:
    """The Envoy image the Dockerfile copies Envoy from, so the tests run the
    same version as the container."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^FROM (envoyproxy/envoy:\S+) AS envoy$", dockerfile, re.M)
    if match is None:
        raise RuntimeError("No Envoy image in the Dockerfile")
    return match.group(1)


def _docker() -> str | None:
    """The docker command, if there is one and its daemon answers."""
    docker = shutil.which("docker")
    if docker is None:
        return None
    info = subprocess.run([docker, "info"], capture_output=True)
    return docker if info.returncode == 0 else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


class _EchoHandler(http.server.BaseHTTPRequestHandler):
    """Answers every request with a JSON description of it."""

    def _echo(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.dumps(
            {
                "method": self.command,
                "path": self.path,
                "cookie": self.headers.get("Cookie"),
                "authorization": self.headers.get("Authorization"),
                "body": self.rfile.read(length).decode(),
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_OPTIONS = _echo

    @override
    def log_message(self, format: str, *args: Any) -> None:
        pass


class EnvoyAuthTests(SimpleTestCase):
    """Requests through the real Envoy, to a fake upstream."""

    request_log: Path
    key_settings: override_settings
    upstream: http.server.ThreadingHTTPServer
    port: int

    @classmethod
    @override
    def setUpClass(cls) -> None:
        super().setUpClass()
        envoy = os.environ.get("LIFETRACKER_ENVOY")
        docker = None if envoy else _docker()
        if not envoy and docker is None:
            if os.environ.get("LIFETRACKER_REQUIRE_ENVOY"):
                raise RuntimeError("Docker isn't available to run Envoy, and LIFETRACKER_REQUIRE_ENVOY is set")
            raise unittest.SkipTest("Docker isn't available to run Envoy")

        tempdir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tempdir.cleanup)
        temp = Path(tempdir.name)
        # Separate from the read-only directory, as Envoy writes it.
        log_tempdir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(log_tempdir.cleanup)
        log_dir = Path(log_tempdir.name)
        cls.request_log = log_dir / "requests.jsonl"
        cls.key_settings = override_settings(
            LIFETRACKER_JWT_PRIVATE_KEY_FILE=temp / "jwt_private_key.pem",
            LIFETRACKER_JWT_JWKS_FILE=temp / "jwt_jwks.json",
        )

        cls.upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
        cls.addClassCleanup(cls.upstream.server_close)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.upstream.shutdown)

        cls.port = _free_port()
        config_path = temp / "envoy.yaml"
        with cls.key_settings:
            jwt_auth.signing_key()
            config_path.write_text(
                envoy_config.render(
                    TEMPLATE,
                    listen_host="127.0.0.1",
                    listen_port=cls.port,
                    upstream_port=cls.upstream.server_address[1],
                    request_log=cls.request_log,
                )
            )
        args = [
            "--config-path",
            str(config_path),
            "--concurrency",
            "1",
            "--disable-hot-restart",
            "--log-level",
            "warn",
        ]
        if docker is None:
            assert envoy is not None
            command = [envoy, *args]
        else:
            image = _envoy_image()
            # Pulled here, so the wait for Envoy below doesn't include it.
            inspect = subprocess.run([docker, "image", "inspect", image], capture_output=True)
            if inspect.returncode != 0:
                subprocess.run([docker, "pull", image], check=True, stdout=subprocess.DEVNULL)
            # Host networking, so 127.0.0.1 is the same inside and out; the
            # temporary directory (config and JWKS) is mounted at the same
            # path, and Envoy runs as us so it can read it.
            container = f"lifetracker-test-envoy-{uuid.uuid4().hex[:12]}"
            command = [
                docker,
                "run",
                "--rm",
                "--name",
                container,
                "--network",
                "host",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--volume",
                f"{temp}:{temp}:ro",
                "--volume",
                f"{log_dir}:{log_dir}",
                "--entrypoint",
                "/usr/local/bin/envoy",
                image,
                *args,
            ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

        def stop() -> None:
            if docker is not None:
                subprocess.run([docker, "rm", "-f", container], capture_output=True)
            process.terminate()
            process.communicate(timeout=30)

        cls.addClassCleanup(stop)
        # Waits for a request to get through to the upstream, not just for the
        # port to open, since Docker Desktop may accept connections before
        # Envoy is listening.
        deadline = time.monotonic() + 30
        while True:
            if process.poll() is not None:
                assert process.stderr is not None
                raise RuntimeError(f"Envoy exited: {process.stderr.read()}")
            connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=1)
            try:
                connection.request("GET", reverse("healthz"))
                if connection.getresponse().status == 200:
                    break
            except OSError, http.client.HTTPException:
                pass
            finally:
                connection.close()
            if time.monotonic() > deadline:
                hint = (
                    " (is Docker Desktop's host networking turned on?)"
                    if docker is not None and sys.platform == "darwin"
                    else ""
                )
                raise RuntimeError(f"Envoy didn't answer within 30 seconds{hint}")
            time.sleep(0.1)

    def _token(self, expires_in: int = 3600, key: Ed25519PrivateKey | None = None, **claims: Any) -> str:
        """A token as Django issues it, re-signed with ``key`` and ``claims``
        changed if given."""
        expires_at = timezone.now() + datetime.timedelta(seconds=expires_in)
        with self.key_settings:
            token = jwt_auth.issue_token(User(pk=1), "session-key", expires_at)
            own_key, kid = jwt_auth.signing_key()
        if key is None and not claims:
            return token
        payload = jwt.decode(token, options={"verify_signature": False})
        return jwt.encode(
            {**payload, **claims},
            key or own_key,
            algorithm=jwt_auth.JWT_ALGORITHM,
            headers={"kid": kid},
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        body: str | None = None,
    ) -> tuple[int, http.client.HTTPMessage, dict[str, Any] | None]:
        """The response's status, headers and, if it got there, the upstream's
        echo (else None)."""
        headers = dict(headers or {})
        if token is not None:
            headers["Cookie"] = f"other=1; {jwt_auth.JWT_COOKIE_NAME}={token}"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
        finally:
            connection.close()
        echoed = None
        if response.headers.get("Content-Type") == "application/json":
            echoed = json.loads(data) if data else {}
        return response.status, response.headers, echoed

    def assertRedirectsToLogin(self, method: str, path: str, next_value: str, **kwargs: Any) -> None:
        status, headers, echoed = self._request(method, path, **kwargs)
        self.assertEqual(status, 302, (method, path))
        self.assertEqual(headers["Location"], f"{reverse('admin:login')}?next={next_value}")
        self.assertIsNone(echoed)

    def assertPassedThrough(
        self, method: str, path: str, upstream_path: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        status, _, echoed = self._request(method, path, **kwargs)
        self.assertEqual(status, 200, (method, path))
        # The upstream's JSON content type, but no body for a HEAD.
        assert echoed is not None
        if method != "HEAD":
            self.assertEqual(echoed["path"], upstream_path or path)
        return echoed

    def test_no_jwt_redirects_to_login(self) -> None:
        self.assertRedirectsToLogin("GET", "/admin/", "/admin/")
        self.assertRedirectsToLogin(
            "POST",
            "/admin/taxtracker/item/add/",
            "/admin/taxtracker/item/add/",
            body="x=1",
        )
        self.assertRedirectsToLogin("GET", "/", "/")

    def test_next_is_percent_encoded_with_query_string(self) -> None:
        self.assertRedirectsToLogin(
            "GET",
            "/admin/x/?a=1&b=two%20words&c=%2F+",
            "/admin/x/%3Fa%3D1%26b%3Dtwo%2520words%26c%3D%252F%2B",
        )

    def test_valid_jwt_passes_cookie_on(self) -> None:
        token = self._token()
        echoed = self.assertPassedThrough("GET", "/admin/", token=token)
        self.assertEqual(echoed["cookie"], f"other=1; {jwt_auth.JWT_COOKIE_NAME}={token}")
        self.assertPassedThrough("POST", "/admin/taxtracker/item/add/", token=token, body="x=1")

    def test_invalid_jwts_redirect_to_login(self) -> None:
        other_key = Ed25519PrivateKey.generate()
        cases = {
            "garbage": "not-a-jwt",
            "expired": self._token(expires_in=-120),
            "wrong audience": self._token(aud="lifetracker-api"),
            "wrong issuer": self._token(iss="someone-else"),
            "wrong key": self._token(key=other_key),
            "unsigned": jwt.encode(
                jwt.decode(self._token(), options={"verify_signature": False}),
                "",
                algorithm="none",
            ),
        }
        for name, token in cases.items():
            with self.subTest(name):
                self.assertRedirectsToLogin("GET", "/admin/", "/admin/", token=token)

    def test_bearer_header(self) -> None:
        self.assertPassedThrough("GET", "/admin/", headers={"Authorization": f"Bearer {self._token()}"})
        # Not from a browser, so a 401 rather than a redirect.
        status, headers, echoed = self._request("GET", "/admin/", headers={"Authorization": "Bearer not-a-jwt"})
        self.assertEqual(status, 401)
        self.assertNotIn("Location", headers)
        self.assertIsNone(echoed)

    def test_any_invalid_jwt_is_rejected(self) -> None:
        token = self._token()
        self.assertEqual(
            self._request("GET", "/admin/", token=token, headers={"Authorization": "Bearer x"})[0],
            401,
        )
        self.assertEqual(
            self._request(
                "GET",
                "/admin/",
                token="x",
                headers={"Authorization": f"Bearer {token}"},
            )[0],
            401,
        )

    def test_whitelist_needs_no_jwt(self) -> None:
        for entry in auth_whitelist():
            path = entry.path + ("admin/css/base.css" if entry.prefix else "")
            for method in entry.methods:
                with self.subTest(method=method, path=path):
                    self.assertPassedThrough(method, path)
                    # Nor is a bad one checked.
                    self.assertPassedThrough(method, path, token="not-a-jwt")

    def test_whitelist_ignores_query_string(self) -> None:
        self.assertPassedThrough("GET", "/admin/login/?next=/admin/")

    def test_whitelisted_paths_need_jwt_for_other_methods(self) -> None:
        self.assertRedirectsToLogin("GET", "/admin/logout/", "/admin/logout/")
        self.assertRedirectsToLogin("POST", "/healthz/", "/healthz/")
        self.assertRedirectsToLogin("DELETE", "/admin/login/", "/admin/login/")
        self.assertRedirectsToLogin("POST", "/static/x.css", "/static/x.css")

    def test_whitelist_matches_exactly(self) -> None:
        for path in (
            "/admin/login",
            "/admin/login/x",
            "/ADMIN/LOGIN/",
            "/admin/login/;x",
            "/healthz/x",
            "/static",
        ):
            with self.subTest(path):
                self.assertEqual(self._request("GET", path)[0], 302)

    def test_path_normalisation_cant_reach_another_view_via_the_whitelist(self) -> None:
        # Each normalises to a path that needs a JWT.
        for path, normalised in (
            ("/static/../admin/", "/admin/"),
            ("/static/%2e%2e/admin/", "/admin/"),
            ("/static/./../admin/", "/admin/"),
            ("/admin/login/../", "/admin/"),
            ("/healthz/../../admin/", "/admin/"),
            ("//admin/", "/admin/"),
            ("/static/..\\admin/", "/admin/"),
        ):
            with self.subTest(path):
                self.assertRedirectsToLogin("GET", path, normalised)

    def test_path_normalisation_is_what_upstream_gets(self) -> None:
        for path, normalised in (
            ("//admin//login/", "/admin/login/"),
            ("/admin/x/../login/", "/admin/login/"),
            ("/admin/logi%6E/", "/admin/login/"),
            ("/static//admin/../admin/css/base.css", "/static/admin/css/base.css"),
        ):
            with self.subTest(path):
                self.assertPassedThrough("GET", path, upstream_path=normalised)

    def test_escaped_slashes_are_rejected(self) -> None:
        for path in (
            "/static/..%2Fadmin/",
            "/static/..%2fadmin/",
            "/static/..%5Cadmin/",
        ):
            with self.subTest(path):
                status, _, echoed = self._request("GET", path)
                self.assertEqual(status, 400)
                self.assertIsNone(echoed)

    def _logged_requests(self, user_agent: str) -> list[client_ips.Request]:
        """The request log's entries for requests with ``user_agent``, once
        Envoy has written them (it flushes every 10 seconds)."""
        deadline = time.monotonic() + 20
        while True:
            try:
                lines = self.request_log.read_text().splitlines()
            except FileNotFoundError:
                lines = []
            parsed = [client_ips.parse_line(line) for line in lines]
            found = [r for r in parsed if r and r.user_agent == user_agent]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(0.2)

    def test_request_log(self) -> None:
        user_agent = f"test-{uuid.uuid4().hex}"
        headers = {"User-Agent": user_agent, "Fly-Client-IP": "203.0.113.7"}
        self.assertRedirectsToLogin("GET", "/admin/?a=1", "/admin/%3Fa%3D1", headers=headers)
        self.assertPassedThrough("GET", "/admin/", token=self._token(), headers=headers)
        self.assertPassedThrough("GET", reverse("admin:login"), headers={"User-Agent": user_agent})
        deadline = time.monotonic() + 20
        while len(found := self._logged_requests(user_agent)) < 3:
            self.assertLess(time.monotonic(), deadline, found)
            time.sleep(0.2)
        found.sort(key=lambda request: request.time)
        rejected, logged_in, whitelisted = found
        self.assertEqual(
            rejected,
            client_ips.Request(
                ip="203.0.113.7",
                time=rejected.time,
                request_line="GET /admin/?a=1",
                status=302,
                user_agent=user_agent,
                rejected=True,
                logged_in=False,
            ),
        )
        self.assertAlmostEqual(rejected.time, time.time(), delta=60)
        self.assertEqual(
            (logged_in.ip, logged_in.request_line, logged_in.status),
            ("203.0.113.7", "GET /admin/", 200),
        )
        self.assertEqual((logged_in.rejected, logged_in.logged_in), (False, True))
        # Without Fly-Client-IP, the peer's address.
        self.assertEqual(whitelisted.ip, "127.0.0.1")
        self.assertEqual((whitelisted.rejected, whitelisted.logged_in), (False, False))

    def _api_token(self, **claims: Any) -> str:
        """An API token's JWT, as ``api_tokens.create_token`` signs it, with
        ``claims`` changed if given. Envoy doesn't see the token's row."""
        with self.key_settings:
            key, kid = jwt_auth.signing_key()
        payload = {
            "iss": jwt_auth.JWT_ISSUER,
            "aud": api_tokens.API_AUDIENCE,
            "sub": "1",
            "jti": "jti",
            "scope": "read",
            "iat": timezone.now(),
            "exp": timezone.now() + datetime.timedelta(hours=1),
            **claims,
        }
        return jwt.encode(payload, key, algorithm=jwt_auth.JWT_ALGORITHM, headers={"kid": kid})

    def test_api_takes_an_api_token_or_a_sessions_jwt(self) -> None:
        path = api_tokens.API_PATH_PREFIX + "v1/client-ips"
        self.assertPassedThrough("GET", path, headers={"Authorization": f"Bearer {self._api_token()}"})
        self.assertPassedThrough("POST", path, headers={"Authorization": f"Bearer {self._api_token()}"}, body="")
        self.assertPassedThrough("GET", path, token=self._token())
        self.assertPassedThrough("GET", path, headers={"Authorization": f"Bearer {self._token()}"})
        # With both, as from a logged-in browser trying a token.
        self.assertPassedThrough(
            "GET", path, token=self._token(), headers={"Authorization": f"Bearer {self._api_token()}"}
        )
        self.assertRedirectsToLogin("GET", path, path)

    def test_api_rejects_invalid_api_tokens(self) -> None:
        path = api_tokens.API_PATH_PREFIX + "v1/client-ips"
        cases = {
            "garbage": "not-a-jwt",
            "expired": self._api_token(exp=timezone.now() - datetime.timedelta(minutes=2)),
            "wrong issuer": self._api_token(iss="someone-else"),
            "wrong key": jwt.encode(
                jwt.decode(self._api_token(), options={"verify_signature": False}),
                Ed25519PrivateKey.generate(),
                algorithm=jwt_auth.JWT_ALGORITHM,
            ),
        }
        for name, token in cases.items():
            with self.subTest(name):
                status, _, echoed = self._request("GET", path, headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(status, 401)
                self.assertIsNone(echoed)
        status, _, echoed = self._request(
            "GET", path, headers={"Authorization": f"Bearer {self._api_token(aud='someone-else')}"}
        )
        self.assertEqual(status, 403)
        self.assertIsNone(echoed)

    def test_api_token_is_only_for_the_api(self) -> None:
        for path in ("/admin/", "/", "/apix/", "/api"):
            with self.subTest(path):
                status, _, echoed = self._request("GET", path, headers={"Authorization": f"Bearer {self._api_token()}"})
                self.assertEqual(status, 403)
                self.assertIsNone(echoed)

    def test_request_log_api_token(self) -> None:
        user_agent = f"test-{uuid.uuid4().hex}"
        path = api_tokens.API_PATH_PREFIX + "v1/client-ips"
        headers = {"User-Agent": user_agent, "Authorization": f"Bearer {self._api_token(sub='7')}"}
        self.assertPassedThrough("GET", path, headers=headers)
        deadline = time.monotonic() + 20
        while not (found := self._logged_requests(user_agent)):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.2)
        [request] = found
        self.assertEqual((request.rejected, request.logged_in), (False, True))
