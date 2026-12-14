"""Tests for REST API tokens (core/api_tokens.py), their api_token command and
their admin."""

import datetime
import io
from typing import TYPE_CHECKING, override

import jwt
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from lifetracker.core import api_tokens, jwt_auth
from lifetracker.core.models import APIToken

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse


def _in(days: float) -> datetime.datetime:
    return timezone.now() + datetime.timedelta(days=days)


class TokenTests(TestCase):
    @override
    def setUp(self) -> None:
        self.user = User.objects.create_superuser("admin", "admin@example.com", "password")

    def _create(
        self, scope: str = APIToken.SCOPE_READ, expires_at: datetime.datetime | None = None
    ) -> tuple[APIToken, str]:
        return api_tokens.create_token(self.user, "test", scope=scope, expires_at=expires_at or _in(30))

    def test_claims(self) -> None:
        row, token = self._create()
        claims = jwt.decode(token, options={"verify_signature": False})
        self.assertEqual(claims["aud"], "lifetracker-api")
        self.assertEqual(claims["iss"], jwt_auth.JWT_ISSUER)
        self.assertEqual(claims["sub"], str(self.user.pk))
        self.assertEqual(claims["jti"], row.jti)
        self.assertEqual(claims["scope"], "read")
        self.assertEqual(claims["exp"], int(row.expires_at.timestamp()))
        self.assertEqual(jwt.get_unverified_header(token)["kid"], jwt_auth.signing_key()[1])

    def test_unknown_scope(self) -> None:
        with self.assertRaisesMessage(ValueError, "Unknown scope: admin"):
            self._create(scope="admin")
        self.assertFalse(APIToken.objects.exists())

    def test_valid(self) -> None:
        row, token = self._create()
        self.assertEqual(api_tokens.token_problem(token, "GET"), (row, None))
        self.assertEqual(api_tokens.token_problem(token, "HEAD"), (row, None))

    def test_scope(self) -> None:
        _, token = self._create()
        self.assertEqual(api_tokens.token_problem(token, "POST"), (None, "its scope (read) doesn't allow POST"))
        row, token = self._create(scope=APIToken.SCOPE_READ_WRITE)
        self.assertEqual(api_tokens.token_problem(token, "DELETE"), (row, None))

    def test_scope_is_the_rows(self) -> None:
        row, token = self._create(scope=APIToken.SCOPE_READ_WRITE)
        APIToken.objects.filter(pk=row.pk).update(scope=APIToken.SCOPE_READ)
        self.assertEqual(api_tokens.token_problem(token, "POST")[1], "its scope (read) doesn't allow POST")

    def test_invalid_jwt(self) -> None:
        self.assertEqual(api_tokens.token_problem("not-a-jwt", "GET")[0], None)
        _, token = self._create(expires_at=_in(-1))
        self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "Signature has expired"))

    def test_sessions_jwt_isnt_an_api_token(self) -> None:
        token = jwt_auth.issue_token(self.user, "session-key", _in(1))
        self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "Audience doesn't match"))

    def test_unknown_jti(self) -> None:
        row, token = self._create()
        row.delete()
        self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "it isn't a known token"))

    def test_revoked(self) -> None:
        row, token = self._create()
        self.assertTrue(api_tokens.revoke(row))
        self.assertIsNotNone(row.revoked_at)
        self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "it's been revoked"))
        self.assertFalse(api_tokens.revoke(row))

    def test_other_user(self) -> None:
        row, token = self._create()
        other = User.objects.create_superuser("other", "other@example.com", "password")
        APIToken.objects.filter(pk=row.pk).update(user=other)
        self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "it's for another user"))

    def test_user_no_longer_an_active_superuser(self) -> None:
        _, token = self._create()
        for changes in ({"is_active": False}, {"is_superuser": False}):
            with self.subTest(changes):
                User.objects.filter(pk=self.user.pk).update(**{"is_active": True, "is_superuser": True, **changes})
                self.assertEqual(api_tokens.token_problem(token, "GET"), (None, "its user isn't an active superuser"))


class APITokenCommandTests(TestCase):
    @override
    def setUp(self) -> None:
        self.user = User.objects.create_superuser("admin", "admin@example.com", "password")

    def _call(self, *args: str) -> tuple[str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        call_command("api_token", *args, stdout=stdout, stderr=stderr)
        return stdout.getvalue(), stderr.getvalue()

    def test_create(self) -> None:
        stdout, stderr = self._call("create", "--user", "admin", "--name", "laptop")
        row = APIToken.objects.get()
        self.assertEqual((row.name, row.user, row.scope), ("laptop", self.user, "read"))
        self.assertAlmostEqual(row.expires_at, _in(365), delta=datetime.timedelta(minutes=1))
        self.assertIn(f"Created token {row.pk} (read)", stderr)
        self.assertEqual(api_tokens.token_problem(stdout.strip(), "GET"), (row, None))

    def test_create_options(self) -> None:
        self._call("create", "--user", "admin", "--name", "sync", "--scope", "read-write", "--days", "7")
        row = APIToken.objects.get()
        self.assertEqual(row.scope, "read-write")
        self.assertAlmostEqual(row.expires_at, _in(7), delta=datetime.timedelta(minutes=1))

    def test_create_errors(self) -> None:
        User.objects.create_user("plain", "plain@example.com", "password")
        for args, message in (
            (["--user", "nobody"], "No user 'nobody'."),
            (["--user", "plain"], "'plain' isn't an active superuser"),
            (["--user", "admin", "--days", "0"], "--days must be at least 1."),
        ):
            with self.subTest(args), self.assertRaisesMessage(CommandError, message):
                self._call("create", "--name", "x", *args)
        self.assertFalse(APIToken.objects.exists())

    def test_list_and_revoke(self) -> None:
        live, _ = api_tokens.create_token(self.user, "live", scope="read", expires_at=_in(30))
        expired, _ = api_tokens.create_token(self.user, "old", scope="read", expires_at=_in(-1))
        stdout, _ = self._call("revoke", str(live.pk))
        self.assertEqual(stdout, f"Revoked token {live.pk}.\n")
        lines = self._call("list")[0].splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], rf"^{expired.pk}\tadmin\tread\texpired\told$")
        self.assertRegex(lines[1], rf"^{live.pk}\tadmin\tread\trevoked \d{{4}}-\d\d-\d\d\tlive$")
        with self.assertRaisesMessage(CommandError, f"Token {live.pk} was already revoked."):
            self._call("revoke", str(live.pk))
        with self.assertRaisesMessage(CommandError, "No token 999."):
            self._call("revoke", "999")

    def test_list_live(self) -> None:
        row, _ = api_tokens.create_token(self.user, "live", scope="read-write", expires_at=_in(30))
        self.assertRegex(self._call("list")[0], rf"^{row.pk}\tadmin\tread-write\texpires \d{{4}}-\d\d-\d\d\tlive\n$")


class APITokenAdminTests(TestCase):
    URL = reverse("admin:core_apitoken_changelist")
    CREATE_URL = reverse("admin:core_apitoken_create")

    @override
    def setUp(self) -> None:
        self.user = User.objects.create_superuser("admin", "admin@example.com", "password")
        self.row, _ = api_tokens.create_token(self.user, "laptop", scope="read", expires_at=_in(30))

    def test_superuser_sees_and_revokes(self) -> None:
        self.client.force_login(self.user)
        response: TestResponse = self.client.get(self.URL)
        self.assertContains(response, "laptop")
        self.assertNotContains(response, self.row.jti)
        self.assertNotContains(response, reverse("admin:core_apitoken_add"))
        response = self.client.post(
            self.URL, {"action": "revoke_selected", "_selected_action": [self.row.pk]}, follow=True
        )
        self.assertContains(response, "Revoked 1 token(s).")
        self.row.refresh_from_db()
        self.assertIsNotNone(self.row.revoked_at)

    def test_staff_cant(self) -> None:
        staff = User.objects.create_user("staff", "staff@example.com", "password", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.URL).status_code, 403)
        self.assertEqual(self.client.get(self.CREATE_URL).status_code, 403)
        self.assertEqual(self.client.post(self.CREATE_URL, {"name": "x", "scope": "read", "days": 1}).status_code, 403)
        self.assertEqual(APIToken.objects.count(), 1)

    def test_create(self) -> None:
        self.client.force_login(self.user)
        self.assertContains(self.client.get(self.URL), self.CREATE_URL)
        response: TestResponse = self.client.get(self.CREATE_URL)
        self.assertContains(response, 'value="365"')
        response = self.client.post(self.CREATE_URL, {"name": "phone", "scope": "read-write", "days": 7})
        self.assertIn("no-store", response["Cache-Control"])
        row = APIToken.objects.get(name="phone")
        self.assertEqual((row.user, row.scope), (self.user, "read-write"))
        self.assertAlmostEqual(row.expires_at, _in(7), delta=datetime.timedelta(minutes=1))
        token = response.context["token"]
        self.assertContains(response, token)
        self.assertContains(response, "it can't be shown again")
        self.assertEqual(api_tokens.token_problem(token, "POST"), (row, None))

    def test_create_invalid(self) -> None:
        self.client.force_login(self.user)
        response = self.client.post(self.CREATE_URL, {"name": "", "scope": "admin", "days": 0})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["token"])
        self.assertEqual(set(response.context["form"].errors), {"name", "scope", "days"})
        self.assertEqual(APIToken.objects.count(), 1)
