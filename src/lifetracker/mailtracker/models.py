"""Mail message metadata, synced from a mail provider (issue #448).

These models hold only provider-neutral fields, so another provider (Microsoft
Graph, JMAP or plain IMAP) can be added without migrating them. Each
provider's connection details are to live in a model of its own, one-to-one
with ``MailAccount``.
"""

from typing import override

from django.db import models


class MailAccount(models.Model):
    class Provider(models.TextChoices):
        GMAIL = "gmail", "Gmail"

    email = models.EmailField(unique=True)
    provider = models.CharField(max_length=20, choices=Provider.choices, default=Provider.GMAIL)
    display_name = models.CharField(max_length=200, blank=True)
    lookback_days = models.PositiveSmallIntegerField(
        default=7, help_text="How many days back a sync looks for messages."
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_error = models.TextField(blank=True, help_text="Why the last sync failed, or blank if it didn't.")

    class Meta:
        ordering = ["email"]
        verbose_name = "Mail Account"
        verbose_name_plural = "Mail Accounts"

    @override
    def __str__(self) -> str:
        return self.email


class MailLabel(models.Model):
    """Whatever the provider groups mail by: Gmail labels, IMAP folders and
    keywords, or Microsoft folders and categories."""

    class Type(models.TextChoices):
        SYSTEM = "system", "System"
        USER = "user", "User"

    account = models.ForeignKey(MailAccount, on_delete=models.CASCADE, related_name="labels")
    label_id = models.CharField(max_length=255, help_text="The provider's id for the label.")
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.USER)

    class Meta:
        ordering = ["account", "name"]
        verbose_name = "Mail Label"
        verbose_name_plural = "Mail Labels"
        constraints = [
            models.UniqueConstraint(fields=["account", "label_id"], name="maillabel_unique_account_label_id"),
        ]

    @override
    def __str__(self) -> str:
        return f"{self.name} ({self.account})"


class MailMessage(models.Model):
    account = models.ForeignKey(MailAccount, on_delete=models.CASCADE, related_name="messages")
    provider_message_id = models.CharField(max_length=255, help_text="The provider's id for the message.")
    thread_id = models.CharField(max_length=255, blank=True, help_text="Blank if the provider has no threads.")
    message_id_header = models.TextField("Message-ID", blank=True, help_text="The RFC 822 Message-ID header.")
    from_name = models.CharField(max_length=255, blank=True)
    from_address = models.CharField(max_length=320, blank=True)
    # Each a list of {"name": ..., "address": ...}.
    to = models.JSONField(default=list, blank=True)
    cc = models.JSONField(default=list, blank=True)
    bcc = models.JSONField(default=list, blank=True, help_text="Usually only on messages you sent.")
    subject = models.TextField(blank=True)
    date_header = models.DateTimeField("Date header", null=True, blank=True)
    received_at = models.DateTimeField(help_text="When the provider received it (e.g. Gmail's internalDate).")
    is_read = models.BooleanField("read", default=False)
    size_estimate = models.PositiveIntegerField(null=True, blank=True, help_text="In bytes, as the provider gives it.")
    labels = models.ManyToManyField(MailLabel, blank=True, related_name="messages")
    first_seen = models.DateTimeField(auto_now_add=True)
    last_synced = models.DateTimeField()
    gone = models.BooleanField(default=False, help_text="No longer seen at the provider inside the sync window.")

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = "Mail Message"
        verbose_name_plural = "Mail Messages"
        constraints = [
            models.UniqueConstraint(
                fields=["account", "provider_message_id"], name="mailmessage_unique_account_provider_message_id"
            ),
        ]
        indexes = [models.Index(fields=["received_at"], name="mailmessage_received_at")]

    @override
    def __str__(self) -> str:
        return self.subject or "(no subject)"


class MailAttachment(models.Model):
    message = models.ForeignKey(MailMessage, on_delete=models.CASCADE, related_name="attachments")
    filename = models.CharField(max_length=255, blank=True)
    mime_type = models.CharField("MIME type", max_length=255, blank=True)
    size = models.PositiveIntegerField(null=True, blank=True, help_text="In bytes.")

    class Meta:
        ordering = ["message", "filename", "pk"]
        verbose_name = "Mail Attachment"
        verbose_name_plural = "Mail Attachments"

    @override
    def __str__(self) -> str:
        return self.filename or "(no filename)"
