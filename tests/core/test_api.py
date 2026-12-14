"""Tests for the REST API's core endpoints (core/api.py), and for the API's
authentication through them."""

import datetime
import os
from typing import TYPE_CHECKING, Any, override
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from lifetracker.core import api_tokens, client_ips, ip_location
from lifetracker.core.api import ClientIP
from lifetracker.core.models import APIToken
from tests.core.client_ip_helpers import TempDirMixin
from tests.core.test_client_ips import request

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse


class ClientIPsAPITests(TempDirMixin, TestCase):
    URL = reverse("api:list_client_ips")

    @override
    def setUp(self) -> None:
        super().setUp()
        self.user = User.objects.create_superuser("admin", "admin@example.com", "password")
        _, self.token = api_tokens.create_token(
            self.user, "test", scope=APIToken.SCOPE_READ, expires_at=timezone.now() + datetime.timedelta(days=1)
        )
        self.db_path = self.temp / "client_ips.sqlite3"
        patcher = mock.patch.dict(os.environ, {"LIFETRACKER_CLIENT_IP_DB": str(self.db_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _record(self, *requests: client_ips.Request) -> None:
        connection = client_ips.connect(self.db_path)
        geoip = ip_location.GeoIP(self.temp / "geoip")
        try:
            client_ips.record(connection, requests, geoip)
        finally:
            geoip.close()
            connection.close()

    def _get(self, token: str | None = None, **params: Any) -> TestResponse:
        headers = {"Authorization": f"Bearer {token or self.token}"}
        return self.client.get(self.URL, params, headers=headers)

    def test_needs_authentication(self) -> None:
        response: TestResponse = self.client.get(self.URL)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self._get(token="not-a-jwt").status_code, 401)

    def test_superusers_session(self) -> None:
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.URL).status_code, 200)

    def test_other_users_session(self) -> None:
        staff = User.objects.create_user("staff", "staff@example.com", "password", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_token_doesnt_log_in(self) -> None:
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("sessionid", response.cookies)
        self.assertNotIn("lifetracker_jwt", response.cookies)

    def test_read_only_token_cant_post(self) -> None:
        response = self.client.post(self.URL, headers={"Authorization": f"Bearer {self.token}"})
        # No POST endpoint, so 405 if it got past authentication.
        self.assertEqual(response.status_code, 405)

    def test_lists_ips_first_seen_first(self) -> None:
        self._record(
            request(ip="198.51.100.1", time=1761200001.5, logged_in=True),
            request(time=1761200000.25),
        )
        body = self._get().json()
        self.assertEqual(body["count"], 2)
        first, second = body["items"]
        self.assertEqual(first["ip"], "203.0.113.7")
        self.assertEqual(first["first_seen"], "2025-10-23T06:13:20.250Z")
        self.assertIsNone(first["first_logged_in"])
        self.assertIsNone(first["private_relay"])
        self.assertEqual(second["ip"], "198.51.100.1")
        self.assertEqual(second["logged_in"], 1)
        self.assertEqual(second["last_logged_in"], "2025-10-23T06:13:21.500Z")

    def test_filters_and_pages(self) -> None:
        self._record(
            request(ip="198.51.100.1", time=1000, logged_in=True),
            request(ip="198.51.100.2", time=2000, logged_in=True),
            request(ip="198.51.100.3", time=3000),
            request(ip="198.51.100.4", time=4000, logged_in=True),
        )

        def ips(**params: Any) -> tuple[int, list[str]]:
            response = self._get(**params)
            self.assertEqual(response.status_code, 200, response.content)
            body = response.json()
            return body["count"], [item["ip"] for item in body["items"]]

        self.assertEqual(ips(logged_in="true"), (3, ["198.51.100.1", "198.51.100.2", "198.51.100.4"]))
        since = datetime.datetime.fromtimestamp(2000, datetime.UTC).isoformat()
        self.assertEqual(ips(seen_since=since), (3, ["198.51.100.2", "198.51.100.3", "198.51.100.4"]))
        self.assertEqual(ips(seen_since=since, logged_in="true"), (2, ["198.51.100.2", "198.51.100.4"]))
        self.assertEqual(ips(limit=2, offset=1), (4, ["198.51.100.2", "198.51.100.3"]))

    def test_bad_parameters(self) -> None:
        for params in (
            {"seen_since": "2026-12-01T00:00:00"},
            {"limit": 0},
            {"limit": 1001},
            {"offset": -1},
            {"offset": 2**63},
        ):
            with self.subTest(params):
                self.assertEqual(self._get(**params).status_code, 422)

    def test_nothing_recorded_yet(self) -> None:
        self.assertEqual(self._get().json(), {"count": 0, "items": []})
        self.assertFalse(self.db_path.exists())

    def test_not_recorded(self) -> None:
        with mock.patch.dict(os.environ, {"LIFETRACKER_CLIENT_IP_DB": "off"}):
            response = self._get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Client IPs aren't recorded here."})

    def test_unreadable(self) -> None:
        self.db_path.write_text("not a database")
        with self.assertLogs("lifetracker.core.api", "ERROR"):
            response = self._get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "The client IP record can't be read."})

    def test_schema_has_every_column(self) -> None:
        connection = client_ips.connect(self.db_path)
        self.addCleanup(connection.close)
        columns = [description[0] for description in connection.execute("SELECT * FROM client_ip").description]
        self.assertEqual(list(ClientIP.model_fields), columns)
