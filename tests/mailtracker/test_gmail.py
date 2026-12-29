"""Tests for mailtracker/gmail.py, with Google's endpoints mocked."""

import base64
import hashlib
import json
import urllib.parse
from typing import Any, override
from unittest import mock

import requests
from django.test import SimpleTestCase, TestCase

from lifetracker.mailtracker import gmail
from lifetracker.mailtracker.models import GmailConnection, MailAccount

REDIRECT_URI = "https://example.com/admin/mailtracker/mailaccount/gmail/callback/"


def fake_response(status: int, body: Any) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


def granted(refresh_token: str = "refresh-1") -> requests.Response:
    """The token endpoint's answer to a code."""
    return fake_response(
        200, {"access_token": "access-1", "refresh_token": refresh_token, "scope": gmail.SCOPE, "expires_in": 3599}
    )


def profile(email: str) -> requests.Response:
    return fake_response(200, {"emailAddress": email, "messagesTotal": 1})


def make_connection(email: str = "me@example.com") -> GmailConnection:
    connection = GmailConnection(
        account=MailAccount.objects.create(email=email), client_id="client.apps.googleusercontent.com"
    )
    connection.set_client_secret("client-secret")
    connection.save()
    return connection


class ClientSecretFileTests(SimpleTestCase):
    def test_parses_web_client(self) -> None:
        content = json.dumps(
            {"web": {"client_id": "id", "client_secret": "secret", "project_id": "proj", "auth_uri": "x"}}
        ).encode()
        self.assertEqual(gmail.parse_client_secret_file(content), gmail.ClientSecretFile("id", "secret", "proj"))

    def test_rejects_other_files(self) -> None:
        cases = {
            b"\xff": "Not a JSON file",
            b"{": "Not a JSON file",
            b"[]": "Not a client secret file",
            json.dumps({"installed": {"client_id": "id"}}).encode(): r"it has: installed\)",
            b"{}": "it has: nothing",
            json.dumps({"web": {"client_id": 1, "client_secret": "s"}}).encode(): "Not a client secret file",
            json.dumps({"web": {"client_id": "id"}}).encode(): "no client ID or client secret",
        }
        for content, message in cases.items():
            with self.subTest(content), self.assertRaisesRegex(ValueError, message):
                gmail.parse_client_secret_file(content)

    def test_message_url(self) -> None:
        self.assertEqual(
            gmail.message_url("me+x@example.com", "18c2f0a1b2c3d4e5"),
            "https://mail.google.com/mail/?authuser=me%2Bx%40example.com#all/18c2f0a1b2c3d4e5",
        )

    def test_console_url(self) -> None:
        self.assertEqual(
            gmail.console_url("1-a.apps.googleusercontent.com", "my-proj"),
            "https://console.cloud.google.com/auth/clients/1-a.apps.googleusercontent.com?project=my-proj",
        )
        self.assertEqual(gmail.console_url("a/b", ""), "https://console.cloud.google.com/auth/clients/a%2Fb")


class StartFinishTests(TestCase):
    @override
    def setUp(self) -> None:
        self.connection = make_connection()

    def test_start(self) -> None:
        authorization = gmail.start(self.connection, REDIRECT_URI)
        url = urllib.parse.urlsplit(authorization.url)
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", gmail.AUTH_URI)
        query = dict(urllib.parse.parse_qsl(url.query))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(authorization.code_verifier.encode()).digest())
        self.assertEqual(
            query,
            {
                "client_id": "client.apps.googleusercontent.com",
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "scope": gmail.SCOPE,
                "state": authorization.state,
                "code_challenge": challenge.rstrip(b"=").decode(),
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",
                "login_hint": "me@example.com",
            },
        )
        self.assertNotEqual(gmail.start(self.connection, REDIRECT_URI).state, authorization.state)

    def _finish(self, token_response: requests.Response, profile_response: requests.Response | None = None) -> str:
        with (
            mock.patch.object(requests, "post", return_value=token_response) as post,
            mock.patch.object(requests, "get", return_value=profile_response) as get,
        ):
            result = gmail.finish(self.connection, REDIRECT_URI, "verifier", "the-code")
        post.assert_called_once_with(
            gmail.TOKEN_URI,
            data={
                "client_id": "client.apps.googleusercontent.com",
                "client_secret": "client-secret",
                "grant_type": "authorization_code",
                "code": "the-code",
                "redirect_uri": REDIRECT_URI,
                "code_verifier": "verifier",
            },
            timeout=30,
        )
        get.assert_called_once_with(gmail.PROFILE_URL, headers={"Authorization": "Bearer access-1"}, timeout=30)
        return result

    def test_finish_returns_refresh_token(self) -> None:
        self.assertEqual(self._finish(granted(), profile("Me@Example.com")), "refresh-1")

    def test_finish_rejects_other_mailbox(self) -> None:
        with self.assertRaisesRegex(gmail.ConnectError, "granted for else@example.com, not me@example.com"):
            self._finish(granted(), profile("else@example.com"))

    def test_finish_reports_profile_failure(self) -> None:
        with self.assertRaisesRegex(gmail.ConnectError, "Couldn't read the mailbox's address"):
            self._finish(granted(), fake_response(403, {"error": "forbidden"}))

    def test_finish_reports_refusal(self) -> None:
        refused = fake_response(400, {"error": "invalid_grant", "error_description": "Bad code"})
        cases: list[tuple[Any, str]] = [
            (refused, "refused the authorization: invalid_grant: Bad code"),
            (fake_response(400, {"error": "invalid_client"}), "refused the authorization: invalid_client$"),
            (fake_response(502, {}), "refused the authorization: 502$"),
            (fake_response(502, b"<html>"), "answered 502, not with JSON"),
            (requests.ConnectionError("down"), "Couldn't reach Google: down"),
        ]
        for outcome, message in cases:
            with (
                self.subTest(message),
                mock.patch.object(requests, "post", side_effect=[outcome]),
                self.assertRaisesRegex(gmail.ConnectError, message),
            ):
                gmail.finish(self.connection, REDIRECT_URI, "verifier", "the-code")

    def test_finish_needs_refresh_token_and_scope(self) -> None:
        no_refresh = fake_response(200, {"access_token": "a", "scope": gmail.SCOPE})
        other_scope = fake_response(200, {"access_token": "a", "refresh_token": "r", "scope": "openid"})
        for response, message in [(no_refresh, "no refresh token"), (other_scope, "wasn't granted")]:
            with (
                self.subTest(message),
                mock.patch.object(requests, "post", return_value=response),
                self.assertRaisesRegex(gmail.ConnectError, message),
            ):
                gmail.finish(self.connection, REDIRECT_URI, "verifier", "the-code")


class AccessTokenTests(TestCase):
    @override
    def setUp(self) -> None:
        self.connection = make_connection()
        self.connection.set_refresh_token("refresh-1")
        self.connection.save()

    def test_refreshes(self) -> None:
        response = fake_response(200, {"access_token": "access-2", "expires_in": 3599})
        with mock.patch.object(requests, "post", return_value=response) as post:
            self.assertEqual(gmail.access_token(self.connection), "access-2")
        self.assertEqual(post.call_args.kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(post.call_args.kwargs["data"]["refresh_token"], "refresh-1")

    def test_invalid_grant_marks_needs_reconnect(self) -> None:
        response = fake_response(400, {"error": "invalid_grant", "error_description": "Token has been expired"})
        with (
            mock.patch.object(requests, "post", return_value=response),
            self.assertRaisesRegex(gmail.NeedsReconnectError, "Token has been expired"),
        ):
            gmail.access_token(self.connection)
        self.connection.refresh_from_db()
        self.assertTrue(self.connection.needs_reconnect)
        self.assertEqual(self.connection.status(), "Needs reconnecting")
        # Then without asking Google again.
        with (
            mock.patch.object(requests, "post", side_effect=AssertionError("asked")),
            self.assertRaisesRegex(gmail.NeedsReconnectError, "Needs reconnecting"),
        ):
            gmail.access_token(self.connection)

    def test_other_failures_raise_token_error(self) -> None:
        for response in [fake_response(500, {"error": "internal"}), fake_response(200, {})]:
            with (
                self.subTest(response.content),
                mock.patch.object(requests, "post", return_value=response),
                self.assertRaises(gmail.TokenError),
            ):
                gmail.access_token(self.connection)
        self.connection.refresh_from_db()
        self.assertFalse(self.connection.needs_reconnect)

    def test_not_connected(self) -> None:
        self.connection.set_refresh_token("")
        with self.assertRaisesRegex(gmail.NeedsReconnectError, "Not connected"):
            gmail.access_token(self.connection)


class CheckClientTests(SimpleTestCase):
    def _check(self, outcome: requests.Response | Exception) -> None:
        with mock.patch.object(requests, "post", side_effect=[outcome]) as post:
            gmail.check_client("client-1", "secret-1")
        self.assertEqual(
            post.call_args.kwargs["data"],
            {
                "client_id": "client-1",
                "client_secret": "secret-1",
                "grant_type": "refresh_token",
                "refresh_token": "lifetracker-client-check",
            },
        )

    def test_accepted_client(self) -> None:
        self._check(fake_response(400, {"error": "invalid_grant", "error_description": "Bad Request"}))

    def test_rejected_client(self) -> None:
        # What Google answers for a client ID it doesn't know.
        unknown = fake_response(
            401, {"error": "invalid_client", "error_description": "The OAuth client was not found."}
        )
        for response in [unknown, fake_response(401, {"error": "unauthorized_client"})]:
            with self.subTest(response.content), self.assertRaises(gmail.ClientRejectedError):
                self._check(response)

    def test_other_answers_are_not_a_check(self) -> None:
        outcomes: list[requests.Response | Exception] = [
            fake_response(500, {"error": "internal_failure"}),
            requests.ConnectionError("down"),
            fake_response(200, {"access_token": "?"}),
        ]
        for outcome in outcomes:
            with self.subTest(repr(outcome)), self.assertRaises(gmail.TokenError):
                self._check(outcome)
