"""Tests for the REST API's setup (api/main.py)."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.core.api_tokens import API_PATH_PREFIX


class APIDocsTests(TestCase):
    def test_under_the_prefix_envoy_knows(self) -> None:
        self.assertTrue(reverse("api:api-root").startswith(API_PATH_PREFIX))

    def test_docs_for_superusers_only(self) -> None:
        docs = reverse("api:openapi-view")
        response = self.client.get(docs)
        self.assertRedirects(response, f"{reverse('admin:login')}?next={docs}", fetch_redirect_response=False)
        self.client.force_login(User.objects.create_user("staff", "staff@example.com", "password", is_staff=True))
        self.assertEqual(self.client.get(docs).status_code, 302)
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.assertContains(self.client.get(docs), "swagger-ui")
        schema = self.client.get(reverse("api:openapi-json")).json()
        self.assertIn("/api/v1/client-ips", schema["paths"])
        self.assertEqual(schema["components"]["securitySchemes"]["APITokenAuth"]["scheme"], "bearer")
