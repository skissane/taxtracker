from typing import override

from django.contrib import admin
from django.http import HttpRequest

from lifetracker.core.tree_admin import TreeAncestorsAdmin, TreeParentListFilter
from lifetracker.tasktracker.forms import TaskAttachmentForm
from lifetracker.tasktracker.models import Task, TaskAttachment, TaskType


class ChildTaskInline(admin.TabularInline[Task, Task]):
    model = Task
    fk_name = "parent"
    extra = 1
    fields = ("order", "title", "status", "task_type", "notes")
    show_change_link = True


class TaskAttachmentInline(admin.TabularInline[TaskAttachment, Task]):
    model = TaskAttachment
    form = TaskAttachmentForm
    extra = 1
    fields = ("title", "date", "file_type", "file", "notes")
    autocomplete_fields = ("file_type",)


@admin.register(Task)
class TaskAdmin(TreeAncestorsAdmin[Task]):
    list_display = ("title", "parent", "status", "task_type", "order")
    list_filter = ("status", "task_type", ("parent", TreeParentListFilter))
    search_fields = ("title", "notes")
    list_select_related = ("parent", "task_type")
    tree_node_attr = "parent"
    inlines = [ChildTaskInline, TaskAttachmentInline]
    fields = (
        "parent",
        "order",
        "title",
        "status",
        "notes",
        "task_type",
        "content_type",
        "object_id",
    )


@admin.register(TaskType)
class TaskTypeAdmin(admin.ModelAdmin[TaskType]):
    list_display = ("name", "content_type")
    list_filter = ("content_type",)
    search_fields = ("name",)

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: TaskType | None = None) -> list[str] | tuple[str, ...]:
        readonly_fields = super().get_readonly_fields(request, obj)
        if obj is not None and obj.pk == TaskType.GENERIC_PK:
            readonly_fields = tuple(readonly_fields) + ("name", "content_type")
        return readonly_fields

    @override
    def has_delete_permission(self, request: HttpRequest, obj: TaskType | None = None) -> bool:
        if obj is not None and obj.pk == TaskType.GENERIC_PK:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(TaskAttachment)
class TaskAttachmentAdmin(TreeAncestorsAdmin[TaskAttachment]):
    form = TaskAttachmentForm
    list_display = ("title", "date", "task", "file_type", "file")
    list_filter = ("file_type",)
    list_select_related = ("task", "file_type")
    tree_node_attr = "task"
    search_fields = ("title", "notes", "task__title")
    autocomplete_fields = ("file_type",)
    fields = ("task", "title", "date", "notes", "file_type", "file")
