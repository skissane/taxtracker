from typing import override
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from lifetracker.core.tree_admin import TreeParentListFilter
from lifetracker.tasktracker.admin import TaskAdmin, TaskTypeAdmin
from lifetracker.tasktracker.forms import TaskAttachmentForm
from lifetracker.tasktracker.models import Task, TaskAttachment, TaskType
from tests.core.query_count import get_query_count


class TaskTypeAdminGenericProtectionTests(TestCase):
    """The built-in 'Generic' TaskType (pk=1) should be uneditable and
    undeletable through the admin."""

    @override
    def setUp(self) -> None:
        self.admin = TaskTypeAdmin(TaskType, admin.site)
        self.generic = TaskType.objects.get(pk=TaskType.GENERIC_PK)
        self.other = TaskType.objects.create(name="Household")
        superuser = User.objects.create_superuser("root", "", "password")
        self.request = RequestFactory().get("/")
        self.request.user = superuser

    def test_delete_permission_denied_for_generic(self) -> None:
        self.assertFalse(self.admin.has_delete_permission(self.request, self.generic))

    def test_delete_permission_allowed_for_other(self) -> None:
        self.assertTrue(self.admin.has_delete_permission(self.request, self.other))

    def test_delete_permission_allowed_with_no_object(self) -> None:
        self.assertTrue(self.admin.has_delete_permission(self.request, None))

    def test_readonly_fields_locked_for_generic(self) -> None:
        readonly_fields = self.admin.get_readonly_fields(self.request, self.generic)
        self.assertIn("name", readonly_fields)
        self.assertIn("content_type", readonly_fields)

    def test_readonly_fields_unlocked_for_other(self) -> None:
        readonly_fields = self.admin.get_readonly_fields(self.request, self.other)
        self.assertNotIn("name", readonly_fields)
        self.assertNotIn("content_type", readonly_fields)

    def test_readonly_fields_unlocked_for_new_object(self) -> None:
        readonly_fields = self.admin.get_readonly_fields(self.request, None)
        self.assertNotIn("name", readonly_fields)


class TaskAttachmentAdminFormTests(TestCase):
    def test_admin_uses_task_attachment_form(self) -> None:
        self.assertIs(admin.site._registry[TaskAttachment].form, TaskAttachmentForm)
        task_admin = admin.site._registry[Task]
        inline = next(i for i in task_admin.inlines if i.model is TaskAttachment)
        self.assertIs(inline.form, TaskAttachmentForm)


class ChangelistQueryCountTests(TestCase):
    """Changelists showing tasks cost the same queries however many rows they have."""

    @override
    def setUp(self) -> None:
        User.objects.create_superuser("admin", "admin@example.com", "password")
        self.client = Client()
        self.client.login(username="admin", password="password")
        self.root = Task.objects.create(title="Root")

    def _add_leaf(self, title: str) -> Task:
        middle = Task.objects.create(title=f"{title} parent", parent=self.root)
        return Task.objects.create(title=title, parent=middle)

    def _add_attachment(self, title: str) -> None:
        TaskAttachment.objects.create(task=self._add_leaf(title), title=title, file=ContentFile(b"x", name="x.pdf"))

    def test_task_changelist(self) -> None:
        url = reverse("admin:tasktracker_task_changelist")
        self._add_leaf("A")
        before = get_query_count(self.client, url)
        for title in "BCD":
            self._add_leaf(title)
        self.assertEqual(get_query_count(self.client, url), before)

    def test_task_attachment_changelist(self) -> None:
        url = reverse("admin:tasktracker_taskattachment_changelist")
        self._add_attachment("A")
        before = get_query_count(self.client, url)
        for title in "BCD":
            self._add_attachment(title)
        response = self.client.get(url)
        self.assertContains(response, "Root &gt; D parent &gt; D")
        self.assertEqual(get_query_count(self.client, url), before)

    def test_parent_filter_lists_only_parents_in_admin_ordering(self) -> None:
        self._add_leaf("A")
        self._add_leaf("B")
        url = reverse("admin:tasktracker_task_changelist")
        with mock.patch.object(TaskAdmin, "ordering", ("-title",)):
            response = self.client.get(url)
        parent_filter = next(f for f in response.context["cl"].filter_specs if isinstance(f, TreeParentListFilter))
        choices = [str(title) for _, title in parent_filter.lookup_choices]
        # The leaves, A and B, are no row's parent, so filtering on them could match nothing.
        self.assertEqual(choices, ["Root", "Root > B parent", "Root > A parent"])
