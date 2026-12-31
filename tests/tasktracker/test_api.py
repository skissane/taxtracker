"""Tests for the task tracker REST endpoints."""

from django.contrib.contenttypes.models import ContentType

from lifetracker.core.models import FileType
from lifetracker.tasktracker.models import Task, TaskAttachment, TaskType
from tests.api.resources import ResourceTestCase


class TaskResourceTests(ResourceTestCase):
    def test_tasks(self) -> None:
        ct = ContentType.objects.get_for_model(Task)
        kind = TaskType.objects.create(name="Review", content_type=ct)
        generic = TaskType.GENERIC_PK
        self.check_page(
            "tasktracker/task-types",
            dict(id=generic, name="Generic", content_type_id=None),
            dict(id=kind.pk, name="Review", content_type_id=ct.pk),
        )
        root = Task.objects.create(title="Read")
        child = Task.objects.create(
            parent=root, title="Read", task_type=kind, content_type=ct, object_id=999999, status="done"
        )
        first = dict(
            id=root.pk,
            title="Read",
            parent_id=None,
            task_type_id=generic,
            status="pending",
            notes="",
            order=0,
            content_type_id=None,
            object_id=None,
        )
        second = dict(
            id=child.pk,
            title="Read",
            parent_id=root.pk,
            task_type_id=kind.pk,
            status="done",
            notes="",
            order=0,
            content_type_id=ct.pk,
            object_id=999999,
        )
        self.check_page("tasktracker/tasks", first, second)
        self.check_page("tasktracker/tasks", first, task_type_id=generic)
        self.check_page("tasktracker/tasks", second, task_type_id=kind.pk, parent_id=root.pk, status="done")
        self.check_page("tasktracker/tasks", parent_id=root.pk, status="pending")
        # Session, user, page and count. A stale link needs no extra lookup.
        with self.assertNumQueries(4):
            self.client.get("/api/v1/tasktracker/tasks")

    def test_attachments(self) -> None:
        task = Task.objects.create(title="Read")
        ft = FileType.objects.create(short_name="Test", full_name="Test file")
        a = TaskAttachment.objects.create(task=task, title="Scan", file="secret")
        b = TaskAttachment.objects.create(task=task, title="Scan", file="private", file_type=ft)
        first = dict(id=a.pk, task_id=task.pk, title="Scan", date=None, notes="", file_type_id=None)
        second = dict(id=b.pk, task_id=task.pk, title="Scan", date=None, notes="", file_type_id=ft.pk)
        path = "tasktracker/attachments"
        self.check_page(path, first, second, task_id=task.pk)
        self.check_page(path, second, task_id=task.pk, file_type_id=ft.pk)
        self.check_page(path, task_id=999999)
