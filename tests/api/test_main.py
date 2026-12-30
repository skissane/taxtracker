"""Tests for the REST API's setup (api/main.py)."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.core.api_tokens import API_PATH_PREFIX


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
