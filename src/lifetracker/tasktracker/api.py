"""Read-only task tracker endpoints."""

import datetime

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema

from lifetracker.api.pagination import Page, PageParams
from lifetracker.tasktracker.models import Task, TaskAttachment, TaskType

router = Router(tags=["tasktracker"])


class TaskTypeOut(Schema):
    id: int
    name: str
    content_type_id: int | None


def _task_type_out(row: TaskType) -> TaskTypeOut:
    return TaskTypeOut(
        id=row.pk,
        name=row.name,
        content_type_id=row.content_type_id,
    )


@router.get("/task-types", response=Page[TaskTypeOut])
def list_task_types(request: HttpRequest, page: Query[PageParams]) -> Page[TaskTypeOut]:
    queryset = TaskType.objects.order_by("name", "pk")
    items = [_task_type_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[TaskTypeOut](count=queryset.count(), items=items)


@router.get("/task-types/{id}", response=TaskTypeOut)
def get_task_type(request: HttpRequest, id: int) -> TaskTypeOut:
    return _task_type_out(get_object_or_404(TaskType, pk=id))


class TaskOut(Schema):
    id: int
    parent_id: int | None
    task_type_id: int
    title: str
    status: str
    notes: str
    order: int
    content_type_id: int | None
    object_id: int | None


def _task_out(row: Task) -> TaskOut:
    assert row.task_type_id is not None
    return TaskOut(
        id=row.pk,
        parent_id=row.parent_id,
        task_type_id=row.task_type_id,
        title=row.title,
        status=row.status,
        notes=row.notes,
        order=row.order,
        content_type_id=row.content_type_id,
        object_id=row.object_id,
    )


@router.get("/tasks", response=Page[TaskOut])
def list_tasks(
    request: HttpRequest,
    page: Query[PageParams],
    task_type_id: int | None = None,
    parent_id: int | None = None,
    status: str | None = None,
) -> Page[TaskOut]:
    queryset = Task.objects.order_by("order", "title", "pk")
    if task_type_id is not None:
        queryset = queryset.filter(task_type_id=task_type_id)
    if parent_id is not None:
        queryset = queryset.filter(parent_id=parent_id)
    if status is not None:
        queryset = queryset.filter(status=status)
    items = [_task_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[TaskOut](count=queryset.count(), items=items)


@router.get("/tasks/{id}", response=TaskOut)
def get_task(request: HttpRequest, id: int) -> TaskOut:
    return _task_out(get_object_or_404(Task, pk=id))


class TaskAttachmentOut(Schema):
    id: int
    task_id: int
    file_type_id: int | None
    title: str
    date: datetime.date | None
    notes: str


def _task_attachment_out(row: TaskAttachment) -> TaskAttachmentOut:
    return TaskAttachmentOut(
        id=row.pk,
        task_id=row.task_id,
        file_type_id=row.file_type_id,
        title=row.title,
        date=row.date,
        notes=row.notes,
    )


@router.get("/attachments", response=Page[TaskAttachmentOut])
def list_task_attachments(
    request: HttpRequest, page: Query[PageParams], task_id: int | None = None, file_type_id: int | None = None
) -> Page[TaskAttachmentOut]:
    queryset = TaskAttachment.objects.order_by("title", "pk")
    if task_id is not None:
        queryset = queryset.filter(task_id=task_id)
    if file_type_id is not None:
        queryset = queryset.filter(file_type_id=file_type_id)
    items = [_task_attachment_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[TaskAttachmentOut](count=queryset.count(), items=items)


@router.get("/attachments/{id}", response=TaskAttachmentOut)
def get_task_attachment(request: HttpRequest, id: int) -> TaskAttachmentOut:
    return _task_attachment_out(get_object_or_404(TaskAttachment, pk=id))
