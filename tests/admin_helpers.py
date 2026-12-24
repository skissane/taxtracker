"""Helpers shared by more than one module's admin tests."""

from typing import TYPE_CHECKING

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse

if TYPE_CHECKING:
    _TestCase = TestCase
else:
    # Not a TestCase at runtime, so that its tests run only in the classes that mix it in.
    _TestCase = object


def staff_client(username: str, *permission_codenames: str) -> Client:
    """A client logged in as a new staff user who has only the given permissions."""
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    user.is_staff = True
    user.save()
    for codename in permission_codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    client = Client()
    client.force_login(user)
    return client


class SuperuserPageTestsMixin(_TestCase):
    """Tests for a custom admin page that only superusers can open, linked from the admin's top bar.

    Mix it in before ``TestCase``, with ``self.client`` logged in as a superuser.
    """

    URL: str
    URL_NAME: str
    LINK_TEXT: str

    def test_url(self) -> None:
        self.assertEqual(reverse(self.URL_NAME), self.URL)

    def test_top_bar_links_to_page_for_superusers_only(self) -> None:
        link = f'<a href="{self.URL}">{self.LINK_TEXT}</a>'
        self.assertContains(self.client.get(reverse("admin:index")), link, html=True)

        client = staff_client("staff")
        self.assertNotContains(client.get(reverse("admin:index")), self.URL)
        self.assertEqual(client.get(self.URL).status_code, 403)

    def test_page_requires_login(self) -> None:
        response = Client().get(self.URL)
        self.assertRedirects(
            response,
            f"{reverse('admin:login')}?next={self.URL}",
            fetch_redirect_response=False,
        )
