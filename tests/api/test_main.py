"""Tests for the REST API's setup (api/main.py)."""

import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from lifetracker.core.api_tokens import API_PATH_PREFIX, create_token
from lifetracker.core.models import APIToken


class APIDocsTests(TestCase):
    def test_under_the_prefix_envoy_knows(self) -> None:
        self.assertTrue(reverse("api:api-root").startswith(API_PATH_PREFIX))

    def test_docs_for_superusers_only(self) -> None:
        for url in (reverse("api:openapi-view"), reverse("api:openapi-json")):
            with self.subTest(url):
                self.client.logout()
                response = self.client.get(url)
                login = f"{reverse('admin:login')}?next={url}"
                self.assertRedirects(response, login, fetch_redirect_response=False)
                staff = User.objects.get_or_create(username="staff", defaults={"is_staff": True})[0]
                self.client.force_login(staff)
                self.assertRedirects(self.client.get(url), login, fetch_redirect_response=False)
        docs = reverse("api:openapi-view")
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.assertContains(self.client.get(docs), "swagger-ui")
        schema = self.client.get(reverse("api:openapi-json")).json()
        self.assertIn("/api/v1/client-ips", schema["paths"])
        self.assertEqual(schema["components"]["securitySchemes"]["APITokenAuth"]["scheme"], "bearer")

    def test_top_bar_links_docs_for_superusers(self) -> None:
        link = f'<a href="{reverse("api:openapi-view")}">API Docs</a>'
        index = reverse("admin:index")
        self.client.force_login(User.objects.create_user("staff", is_staff=True))
        self.assertNotContains(self.client.get(index), link, html=True)
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.assertContains(self.client.get(index), link, html=True)


RESOURCES = (
    "taxtracker/items",
    "taxtracker/received-documents",
    "taxtracker/attachments",
    "taxtracker/financial-year-status-history",
    "tasktracker/task-types",
    "tasktracker/tasks",
    "tasktracker/attachments",
    "file-types",
    "mime-types",
    "file-extensions",
)
# Resources with one row, not a list.
SINGLE_RESOURCES = ("cloud-backup-status",)
# The filters on a foreign key, which SQLite would fail to bind out of range.
ID_FILTERS = (
    ("taxtracker/items", "parent_id"),
    ("taxtracker/attachments", "item_id"),
    ("taxtracker/attachments", "received_document_id"),
    ("taxtracker/attachments", "file_type_id"),
    ("tasktracker/tasks", "task_type_id"),
    ("tasktracker/tasks", "parent_id"),
    ("tasktracker/attachments", "task_id"),
    ("tasktracker/attachments", "file_type_id"),
    ("mime-types", "file_type_id"),
    ("file-extensions", "file_type_id"),
    ("mailtracker/labels", "account_id"),
    ("mailtracker/messages", "account_id"),
    ("mailtracker/attachments", "message_id"),
    ("mailtracker/sync-runs", "account_id"),
)


class ResourceAccessTests(TestCase):
    def test_read_only_routes(self) -> None:
        admin = User.objects.create_superuser("admin")
        _, token = create_token(
            admin, "script", scope=APIToken.SCOPE_READ, expires_at=timezone.now() + datetime.timedelta(days=1)
        )
        self.client.force_login(admin)
        schema = self.client.get(reverse("api:openapi-json")).json()
        self.client.logout()
        for path in (*RESOURCES, *SINGLE_RESOURCES):
            url = f"/api/v1/{path}"
            with self.subTest(path):
                routes = (url,) if path in SINGLE_RESOURCES else (url, url + "/{id}")
                for route in routes:
                    self.assertEqual(set(schema["paths"][route]), {"get"})
                self.assertEqual(self.client.get(url).status_code, 401)
                self.assertEqual(self.client.get(url, headers={"Authorization": f"Bearer {token}"}).status_code, 200)
                self.assertEqual(self.client.post(url).status_code, 405)
        self.client.force_login(User.objects.create_user("staff", is_staff=True))
        for path in (*RESOURCES, *SINGLE_RESOURCES):
            self.assertEqual(self.client.get(f"/api/v1/{path}").status_code, 401)

    def test_invalid_pages(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin"))
        for path in RESOURCES:
            for query in ("limit=0", "limit=-1", "limit=1001", "offset=-1", f"offset={2**63}"):
                with self.subTest(path=path, query=query):
                    self.assertEqual(self.client.get(f"/api/v1/{path}?{query}").status_code, 422)

    def test_out_of_range_ids(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin"))
        for path, name in ID_FILTERS:
            url = f"/api/v1/{path}"
            for value, status in ((2**63, 422), (-(2**63) - 1, 422), (2**63 - 1, 200), (-(2**63), 200)):
                with self.subTest(path=path, name=name, value=value):
                    self.assertEqual(self.client.get(url, {name: value}).status_code, status)
