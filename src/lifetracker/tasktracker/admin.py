from typing import Any, override

from django.apps import apps
from django.contrib import admin
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q
from django.forms import ModelChoiceField
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html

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
        "linked_object_display",
    )
    readonly_fields = ("linked_object_display",)

    @override
    def formfield_for_foreignkey(
        self, db_field: models.ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> ModelChoiceField[Any] | None:
        if db_field.name == "content_type":
            kwargs["queryset"] = ContentType.objects.filter(task_types__isnull=False).distinct()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Linked object")
    def linked_object_display(self, obj: Task) -> str:
        content_type = obj.content_type
        if content_type is None or obj.object_id is None:
            return "-"
        if not obj.linked_object_exists():
            return f"(missing: {content_type.name} {obj.object_id})"
        linked = obj.linked_object
        try:
            url = reverse(f"admin:{content_type.app_label}_{content_type.model}_change", args=[obj.object_id])
        except NoReverseMatch:
            return str(linked)
        return format_html('<a href="{}">{}</a>', url, linked)


def _task_type_content_types() -> models.QuerySet[ContentType]:
    """This project's own models, leaving out Django's (sessions, permissions, log entries, …).

    Content types some task type already uses stay too, so an existing task type still validates when saved.
    """
    own_models = [
        model
        for config in apps.get_app_configs()
        if config.name.startswith("lifetracker.")
        for model in config.get_models()
    ]
    own_ids = [content_type.pk for content_type in ContentType.objects.get_for_models(*own_models).values()]
    return ContentType.objects.filter(Q(pk__in=own_ids) | Q(task_types__isnull=False)).distinct()


@admin.register(TaskType)
class TaskTypeAdmin(admin.ModelAdmin[TaskType]):
    list_display = ("name", "content_type")
    list_filter = ("content_type",)
    search_fields = ("name",)

    @override
    def formfield_for_foreignkey(
        self, db_field: models.ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> ModelChoiceField[Any] | None:
        if db_field.name == "content_type":
            kwargs["queryset"] = _task_type_content_types()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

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
