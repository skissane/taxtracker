from typing import override

from django.contrib import admin
from django.db.models import Exists, OuterRef, QuerySet
from django.http import HttpRequest

from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel, MailMessage


@admin.register(MailAccount)
class MailAccountAdmin(admin.ModelAdmin[MailAccount]):
    list_display = ("email", "display_name", "provider", "lookback_days", "last_synced_at")
    list_filter = ("provider",)
    search_fields = ("email", "display_name")
    fields = ("email", "display_name", "provider", "lookback_days", "last_synced_at", "last_sync_error")
    # Sync sets these.
    readonly_fields = ("last_synced_at", "last_sync_error")


class _ReadOnlyMixin:
    """No adding, changing or deleting: sync is what writes these rows."""

    def has_add_permission(self, request: HttpRequest, obj: MailMessage | None = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: MailMessage | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: MailMessage | None = None) -> bool:
        return False


class MailAttachmentInline(_ReadOnlyMixin, admin.TabularInline[MailAttachment, MailMessage]):
    model = MailAttachment
    fields = ("filename", "mime_type", "size")


class LabelListFilter(admin.SimpleListFilter):
    """The labels some message has, each named with its account in one query."""

    title = "label"
    parameter_name = "label"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[MailMessage]) -> list[tuple[str, str]]:
        labels = MailLabel.objects.select_related("account").filter(messages__isnull=False).distinct()
        return [(str(label.pk), str(label)) for label in labels]

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[MailMessage]) -> QuerySet[MailMessage]:
        value = self.value()
        # Ignore a hand-edited value that isn't a pk rather than fail with a 500.
        if value is None or not value.isdecimal():
            return queryset
        return queryset.filter(labels__pk=value)


class HasAttachmentsListFilter(admin.SimpleListFilter):
    title = "has attachments"
    parameter_name = "has_attachments"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[MailMessage]) -> list[tuple[str, str]]:
        return [("yes", "Yes"), ("no", "No")]

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[MailMessage]) -> QuerySet[MailMessage]:
        has_attachments = Exists(MailAttachment.objects.filter(message=OuterRef("pk")))
        match self.value():
            case "yes":
                return queryset.filter(has_attachments)
            case "no":
                return queryset.filter(~has_attachments)
            case _:
                return queryset


@admin.register(MailMessage)
class MailMessageAdmin(_ReadOnlyMixin, admin.ModelAdmin[MailMessage]):
    list_display = ("received_at", "sender", "subject", "account", "is_read", "gone")
    list_display_links = ("received_at", "subject")
    list_filter = ("account", LabelListFilter, "is_read", HasAttachmentsListFilter, "gone", "received_at")
    list_select_related = ("account",)
    search_fields = ("from_name", "from_address", "subject")
    date_hierarchy = "received_at"
    inlines = [MailAttachmentInline]
    fields = (
        "account",
        "subject",
        "sender",
        "to",
        "cc",
        "bcc",
        "date_header",
        "received_at",
        "is_read",
        "label_names",
        "size_estimate",
        "provider_message_id",
        "thread_id",
        "message_id_header",
        "first_seen",
        "last_synced",
        "gone",
    )
    readonly_fields = ("sender", "label_names")

    @admin.display(description="From", ordering="from_address")
    def sender(self, obj: MailMessage) -> str:
        if obj.from_name and obj.from_address:
            return f"{obj.from_name} <{obj.from_address}>"
        return obj.from_name or obj.from_address

    @admin.display(description="Labels")
    def label_names(self, obj: MailMessage) -> str:
        return ", ".join(label.name for label in obj.labels.order_by("name")) or "-"
