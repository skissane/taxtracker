from typing import Any, override
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.db.models import ForeignKey
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from lifetracker.core.models import FileType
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


class LinkedObjectAdminTests(TestCase):
    """The admin offers only sensible content types, and shows the linked object."""

    @override
    def setUp(self) -> None:
        self.task_admin = TaskAdmin(Task, admin.site)
        self.request = RequestFactory().get("/")
        self.user = User.objects.create_superuser("root", "", "password")
        self.request.user = self.user
        self.file_type = FileType.objects.create(short_name="PDF", full_name="PDF Document")
        self.file_type_ct = ContentType.objects.get_for_model(FileType)
        self.task_type = TaskType.objects.create(name="File-related", content_type=self.file_type_ct)

    def _choices(self, model_admin: admin.ModelAdmin[Any], model: type[Task | TaskType], name: str) -> list[Any]:
        db_field = model._meta.get_field(name)
        assert isinstance(db_field, ForeignKey)
        field = model_admin.formfield_for_foreignkey(db_field, self.request)
        assert field is not None
        assert field.queryset is not None
        return list(field.queryset)

    def test_task_content_types_limited_to_task_types_models(self) -> None:
        TaskType.objects.create(name="Also files", content_type=self.file_type_ct)
        self.assertEqual(self._choices(self.task_admin, Task, "content_type"), [self.file_type_ct])

    def test_task_type_content_types_exclude_django_models(self) -> None:
        choices = self._choices(TaskTypeAdmin(TaskType, admin.site), TaskType, "content_type")
        self.assertIn(self.file_type_ct, choices)
        self.assertIn(ContentType.objects.get_for_model(Task), choices)
        self.assertNotIn(ContentType.objects.get_for_model(User), choices)
        self.assertNotIn(ContentType.objects.get_for_model(ContentType), choices)

    def test_task_type_content_types_exclude_stale_models(self) -> None:
        stale = ContentType.objects.create(app_label="core", model="removedmodel")
        choices = self._choices(TaskTypeAdmin(TaskType, admin.site), TaskType, "content_type")
        self.assertNotIn(stale, choices)

    def test_task_type_content_types_keep_ones_in_use(self) -> None:
        user_ct = ContentType.objects.get_for_model(User)
        TaskType.objects.create(name="People", content_type=user_ct)
        choices = self._choices(TaskTypeAdmin(TaskType, admin.site), TaskType, "content_type")
        self.assertIn(user_ct, choices)
        self.assertEqual(len(choices), len(set(choices)))

    def test_other_foreign_keys_unchanged(self) -> None:
        choices = self._choices(self.task_admin, Task, "task_type")
        self.assertEqual(set(choices), set(TaskType.objects.all()))

    def test_display_without_link(self) -> None:
        self.assertEqual(self.task_admin.linked_object_display(Task(title="No link")), "-")

    def test_display_links_to_admin_change_page(self) -> None:
        task = Task(
            title="Linked", task_type=self.task_type, content_type=self.file_type_ct, object_id=self.file_type.pk
        )
        url = reverse("admin:core_filetype_change", args=[self.file_type.pk])
        self.assertEqual(self.task_admin.linked_object_display(task), f'<a href="{url}">{self.file_type}</a>')

    def test_display_marks_missing_object(self) -> None:
        task = Task(title="Gone", task_type=self.task_type, content_type=self.file_type_ct, object_id=self.file_type.pk)
        self.file_type.delete()
        self.assertEqual(self.task_admin.linked_object_display(task), f"(missing: File Type {task.object_id})")

    def test_display_without_admin_page_shows_plain_text(self) -> None:
        ct_ct = ContentType.objects.get_for_model(ContentType)
        task_type = TaskType.objects.create(name="Content types", content_type=ct_ct)
        task = Task(title="No admin", task_type=task_type, content_type=ct_ct, object_id=ct_ct.pk)
        self.assertEqual(self.task_admin.linked_object_display(task), str(ct_ct))

    def test_change_page_shows_linked_object(self) -> None:
        task = Task.objects.create(
            title="Linked", task_type=self.task_type, content_type=self.file_type_ct, object_id=self.file_type.pk
        )
        client = Client()
        client.force_login(self.user)
        response = client.get(reverse("admin:tasktracker_task_change", args=[task.pk]))
        self.assertContains(response, reverse("admin:core_filetype_change", args=[self.file_type.pk]))

    def test_add_page_shows_no_linked_object(self) -> None:
        client = Client()
        client.force_login(self.user)
        response = client.get(reverse("admin:tasktracker_task_add"))
        self.assertContains(response, "Linked object")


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
