"""Shared checks for paginated resources with integer detail IDs."""

from collections.abc import Mapping
from typing import override

from django.contrib.auth.models import User
from django.test import TestCase


class ResourceTestCase(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin"))

    def check_page(self, path: str, *rows: Mapping[str, object], **filters: str | int) -> None:
        url = f"/api/v1/{path}"
        self.assertEqual(self.client.get(url, filters).json(), {"count": len(rows), "items": list(rows)})
        for offset, row in enumerate(rows):
            params = dict(filters, limit=1, offset=offset)
            self.assertEqual(self.client.get(url, params).json(), {"count": len(rows), "items": [row]})
            self.assertEqual(self.client.get(f"{url}/{row['id']}").json(), row)
        self.assertEqual(
            self.client.get(url, dict(filters, offset=len(rows) + 1)).json(), {"count": len(rows), "items": []}
        )
        self.assertEqual(self.client.get(f"{url}/999999").status_code, 404)
